"""Consumer-owned repository contracts.

The concrete SQLite facade remains the compatibility implementation.  These
protocols intentionally contain no business logic and are structural seams for
the later store/service extraction.
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    ContextManager,
    Dict,
    Iterable,
    Iterator,
    List,
    Literal,
    Mapping,
    NamedTuple,
    Optional,
    Protocol,
    Sequence,
    TypedDict,
    runtime_checkable,
)

from app.repositories.feature_group_ports import FeatureGroupStorePort
from app.repositories.public_share_ports import AnswerLinkStorePort as AnswerLinkStorePort
from app.repositories.relink_work_ports import RelinkWorkStorePort

if TYPE_CHECKING:
    import numpy as np

    from app.domain.concept_ranking_contracts import ConceptRankWrite
    from app.domain.share_disclosure import ShareMemoryGuard

from app.core.config import Settings
from app.domain.ask import AskMode
from app.domain.cancellation import CancelEvent
from app.domain.graph import FollowChainResult
from app.domain.knowledge_contracts import CONCEPT_DETAIL_PAGE_MAX
from app.domain.notebook_scale import NotebookScaleFacts
from app.domain.report_followup import CitedReportReference, RestoredReportEvidence
from app.domain.retrieval import (
    W_KEYWORD,
    W_SEMANTIC,
    ChunkRetrievalPlan,
    GapRelationRow,
    KnowledgeContextOutcome,
    NeighborExpansion,
    RetrievedChunk,
    RetrievedElement,
    RetrievedKnowledge,
    RetrievedRelation,
)
from app.domain.retrieval_experience import (
    SITUATION_ASK_MODES,
    clip_trace_text,
    closed_value,
)
from app.domain.scale import ScaleIndexView
from app.models.admin import ADMIN_QUESTIONS_DEFAULT_LIMIT
from app.models.ask import (
    AnswerAnchor,
    AskEvidence,
    AskOutput,
    AskRequest,
    AskResponse,
    Citation,
    ConversationBulkDeleteResult,
    ConversationDetail,
    ConversationSummary,
    FeedbackRequest,
    FeedbackResponse,
    NotebookSearchResponse,
    QueryIntentContract,
    RuleCard,
    StoredAskOutput,
    StoredSubmittedVia,
)
from app.models.identity import (
    AgentPrincipal,
    AgentProfile,
    AgentTokenAccess,
    AgentTokenIssued,
    AgentTokenSummary,
    UserProfile,
)
from app.models.knowledge import (
    DuplicateGroup,
    KnowledgeGraph,
    KnowledgeTypeCount,
    KnowledgeUpdate,
    MergeRequest,
    ObjectSchemaCreate,
    ObjectSchemaModel,
    ObjectSchemaUpdate,
    PaginatedKnowledge,
)
from app.models.memory import MemoryHit, MemoryRecord, MemoryUpdate, PaginatedMemories
from app.models.notebooks import (
    NotebookAnalytics,
    NotebookCreate,
    NotebookSummary,
    NotebookUpdate,
)
from app.models.sources import (
    AddUrlSourcesResult,
    PaginatedSourceElements,
    PaginatedSources,
    SourceDetail,
    SourceElement,
    SourceImportRequest,
    SourceSummary,
    UploadedSourceSummary,
)
from app.models.wishes import WISH_PAGE_DEFAULT
from app.repositories.access_level import NotebookAccess
from app.repositories.auth_ports import AuthStorePort

KNOWHOW_COLUMN_KINDS = frozenset({"anchor", "procedure", "entity", "attribute"})


class ChunkLexicalSearchTimeout(RuntimeError):
    """One bounded generic chunk-lexical probe exhausted its own budget."""


@dataclass
class UploadedSourceFile:
    file_name: str
    content_type: str
    content: bytes
    doc_type: str = ""
    # 用户是否在 UI 里**显式**设过这一项的文档类型下拉框（改成某类型、或选回「自动检测」）。
    # 只有显式时，reuse 路径才允许改/重置既有源的类型；auto-detect 的建议值、以及不发此
    # 信号的调用方（老前端、batch_ingest）都视为「没表态」、绝不动既有源的类型。缺省 False。
    doc_type_explicit: bool = False
    # 这份来源的**显示标题**，与 file_name 分开。
    #
    # 浏览器上传里两者天然同源（用户给的就是文件名），所以 upload_sources 一直拿
    # file_name 当 title 用。但合成来源的调用方（MCP 的 add_source (Markdown)：用户给的是
    # 一个**标题**，文件名是它派生出来的）两者并不同——file_name 会被 safe_filename
    # 净化、按文件系统字节预算截断、再缀上 `.md`，把它写进 title 就是拿一条派生的
    # 路径串冒充用户提交的标题。
    #
    # 空串＝没表态，落回 file_name，故全部既有调用方（浏览器/batch_ingest/eval/
    # smoke）逐位不变。只作用于**新建**行：复用既有行不改它的标题（与 doc_type 的
    # 复用语义一致——复用不是重命名）。追加在字段表末尾而不是插在 file_name 之后，
    # 以免推移任何按位置传参的构造点。
    title: str = ""


@dataclass(frozen=True)
class PreparedAskTurn:
    """The durable conversation id and history prepared for one Ask turn."""

    conversation_id: str
    history: str
    # Original user questions only; never reconstructed from assistant prose.
    user_history: str = ""


class ConversationBusyError(RuntimeError):
    """Explicit deletion cannot remove a conversation used by a running Ask."""

    def __init__(self) -> None:
        super().__init__("conversation has a running Ask job")


class AskRequestKeyConflict(RuntimeError):
    """An Ask ``client_request_id`` this user already spent on a job in ANOTHER
    notebook. The key identifies one submission, so a repeat under a different
    notebook is a client defect (or a forged key), never something to attach
    to: attaching would stream one notebook's job through another notebook's
    endpoint."""

    def __init__(self, client_request_id: str) -> None:
        super().__init__(
            f"client_request_id {client_request_id!r} belongs to a job in another notebook"
        )
        self.client_request_id = client_request_id


class AskRequestKeyReused(RuntimeError):
    """An Ask ``client_request_id`` this user already spent on a job that is
    NOT this request's: another question/mode/conversation (``reason ==
    "question"``), a job started on another submission surface (``reason ==
    "surface"``, e.g. a browser job reached from MCP), or a job that ran with
    the private-Memory channel open reached by a caller whose channel is closed
    (``reason == "memory"``: its stored answer may hold Memory). Never attached
    to."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"client_request_id reused ({reason})")
        self.reason = reason


class ConversationShareWatermarkStale(RuntimeError):
    """``share_conversation`` was handed an ``expected_through_id`` that is no
    longer a resolvable answer of this conversation (codex #522 R2 P1).

    The client passes the newest answer id it saw in the SAME turns it computed
    its disclosure from, and the store pins the watermark to exactly that answer
    so the published snapshot equals the disclosed one. If that answer has since
    been deleted, the client's disclosure describes a snapshot that can no longer
    be reproduced — publishing "current latest" instead would silently expose
    turns the user never reviewed. The safe direction is to reject (the API layer
    maps this to 409) so the user reloads and re-reviews, NOT to fall back to the
    latest answer and bypass consent."""


class ConversationHasNoShareableAnswer(RuntimeError):
    """``share_conversation`` was asked to publish a conversation with no
    committed answer to bound the snapshot (codex #522 R5).

    "会话的已完成" is "at least one written answer before the watermark" (design
    doc §七 item 5). A never-answered / in-flight conversation has nothing to
    show, so the store refuses to mint a token AT ALL — it raises this INSIDE the
    same write transaction that resolves the boundary, so token issuance and the
    "has a shareable answer" check are one atomic step. This replaces the old
    share-then-compensate path (mint a NULL-watermark token, then a second
    ``discard_unwatermarked_share`` call rolls it back): that compensation left a
    permanent token-without-watermark row if the process died between the two
    steps. The API layer maps this to the existing zero-answer 409."""


class KgBuildAlreadyRunning(RuntimeError):
    """One notebook already has a durable running KG build job."""


class KgDerivedGenerationPreempted(RuntimeError):
    """批 3·W2:本轮代际重建的在飞认领已不属于自己——被 TTL 抢占,或
    delete_notebook_kg 把 state 行重置。写段的 building 复读与翻转双 CAS
    都以本异常响亮作废(本轮不发布、不留半态);调用方发结构化事件后照常
    走 finally 释放(对抢占者是 no-op)。"""

    def __init__(self, notebook_id: str, generation: int) -> None:
        super().__init__(f"{notebook_id} generation {generation}")
        self.notebook_id = notebook_id
        self.generation = generation


class KgDerivedLayerResetRaced(RuntimeError):
    """K1:一次派生层重算(canonical 关系 / 提及桥接)在入口读完种子之后,
    知识图谱被删除提交了(``kg_reset_epoch`` 已推进)。``replace_*`` 的
    seq 写入以入口纪元为条件,不相等就以本异常回滚整个事务——旧图算出的
    行不落库、该层保持删除哨兵 -2。调用方的 fail-open 照常吞掉。"""

    def __init__(self, notebook_id: str, layer: str) -> None:
        super().__init__(f"{notebook_id} {layer}: graph deleted during the rebuild")
        self.notebook_id = notebook_id
        self.layer = layer


class KgMaintenanceAlreadyRunning(RuntimeError):
    """One notebook already has an in-flight KG maintenance pass.

    ONE slot covers both no-LLM-precondition maintenance passes — isolated-node relink and
    the unified concept rebuild — because they are not independent: a rebuild
    rewrites ``concept_clusters`` and the community partition wholesale while
    relink appends edges to the very graph that clustering reads. Letting them
    overlap does not just double the cost, it lets one pass publish over inputs
    the other is still consuming. The editor-facing whole-notebook KG delete
    (「删除知识图谱」) is a third kind in the same slot: it removes the graph both
    passes read and rewrite. ``holder`` says which kind currently owns the
    slot so the 409 can name the action the user actually has to wait for; the
    status views each report only their own kind and answer ``idle``
    otherwise, so no poll can be parked on another kind's job.

    In-process rather than durable on purpose: neither pass has an LLM precondition
    deterministic work, so they do not belong in ``kg_build_jobs`` (whose
    user-facing consumers would narrate them as a source-by-source analysis) and
    must not inherit that table's LLM-configured precondition.
    """

    def __init__(
        self, notebook_id: str, holder: str, *, actor_id: str = "", actor_name: str = ""
    ) -> None:
        super().__init__(notebook_id)
        self.notebook_id = notebook_id
        # "relink" | "rebuild" | "delete" — the kind of pass currently holding
        # the slot ("buildkg" when an analysis job refused a maintenance claim).
        # Required, not defaulted: a default would let a future raise site tell
        # the user to wait on an action that is not the one running.
        self.holder = holder
        # Who started the pass holding the slot (share-edit P1): recorded on
        # the slot entry when it was claimed, from the request's user, so the
        # 409 can name another initiator without a read. Empty when unknown
        # (a pass started outside a request, or the "buildkg" refusals, whose
        # initiator is the durable job row's ``created_by``).
        self.actor_id = actor_id
        self.actor_name = actor_name


class KgCandidateAlreadyDecided(ValueError):
    """A conflict-review candidate was already decided (applied / rejected)
    when a second reviewer acted on it (share-edit P1, spec §5 and §13 item 1):
    the browser answers 409 「这一项已被处理」 instead of a raw message. A
    ``ValueError`` so every caller that already treats "not pending" as a
    refusal keeps doing so."""


class CatalogJobAlreadyRunning(RuntimeError):
    """One source already has a durable queued/running command-catalog job."""


class DocumentCapacityExceeded(RuntimeError):
    """The per-notebook visible-document ceiling refused a source INSERT —
    raised from INSIDE the creation write transaction, where the COUNT and the
    INSERT are one atomic step (SQLite: process write lock + BEGIN IMMEDIATE;
    PostgreSQL: a notebook-row lock serializes capacity-checked creators).

    This is the atomic backstop behind the API layer's read-then-check
    pre-flight: with one slot left, two concurrent creates could both snapshot
    capacity and both land (PR #584 codex R6). The pre-flight still exists for
    its cheap early 409 — this exception is what the LOSER of the race gets
    instead of silently overshooting the limit. Carries the transaction-local
    ``current`` count and the enforced ``limit`` so callers can phrase the same
    user-facing sentence (``document_capacity_message``) the pre-flight uses.

    Only raised when a caller passes ``capacity_limit`` — offline
    ``batch_ingest``, Memory/knowhow projections, and admin-owned notebooks
    keep passing None and pay zero extra queries."""

    def __init__(self, current: int, limit: int) -> None:
        super().__init__(f"notebook document capacity reached: {current}/{limit}")
        self.current = current
        self.limit = limit


@dataclass(frozen=True)
class ChunkWrite:
    id: str
    text: str
    section_path: str
    element_ids: tuple
    # ``chunks.navigation`` (SQLite v101 / PostgreSQL 0082): True for a chunk
    # the build judged to be a navigation page
    # (``app.services.navigation_chunks``). Writers without heading structure
    # (knowhow projection) keep the default.
    navigation: bool = False


# ``replace_source_chunks(expected_chunked_at=...)`` default: write without
# comparing the source's ``chunked_at`` (the knowhow projector, and the build's
# under-lock fallback). Any other value is a compare-and-set token read by
# ``chunk_generation``.
CHUNKED_AT_UNCHECKED = object()


@dataclass(frozen=True)
class SourceElementWrite:
    id: str
    element_type: str
    location_label: str
    text: str
    metadata: Mapping[str, Any]


# Distinguishes an omitted source-paper metadata value from a deliberate None.
# It is neutral because both persistence adapters must preserve this API shape.
SOURCE_PAPER_META_UNSET = object()


SourceScheduler = Callable[[str], None]
ExtractionProgress = Callable[[int, int, str, bool], None]
RebuildProgress = Callable[[str, int, int], None]
EmbeddingProgress = Callable[[int, int], None]
"""Scan progress: ``(rows scanned, rows total)``."""


class VectorFillCount(NamedTuple):
    """Running totals of a vector backfill, as opposed to scan progress."""

    written: int
    """Vectors stored so far."""
    attempted: int
    """Rows that can get a vector and lacked one (what the embedder was asked for)."""


VectorFillTally = Callable[[VectorFillCount], None]
IndexStageProgress = Callable[[str, int], None]
RepositoryRow = Mapping[str, object]
EncodedVectorUpdate = tuple[bytes, str, str]
VectorBatchEncoder = Callable[[Sequence[RepositoryRow]], Sequence[EncodedVectorUpdate]]


@runtime_checkable
class RepositoryDatabasePort(Protocol):
    """Opaque backend database boundary.

    Store operations receive their backend-owned transaction handles directly;
    this port intentionally does not pretend that SQLite and PostgreSQL share
    a connection API.
    """

    def resolve_path(self, value: str) -> Path: ...
    def connect(self) -> object: ...
    def connect_read(self) -> object: ...
    def write(self) -> object: ...
    def close(self) -> None: ...
    def pool_wait_stats(self) -> dict[str, int]: ...


class RepositorySeams(Protocol):
    """Compatibility callbacks supplied by the backend-neutral facade."""

    new_id: Callable[[str], str]
    now: Callable[[], str]
    copy_chunk_size: Callable[[], int]
    remap_json_ids: Callable[[Any, dict], Any]
    in_chunk_size: Callable[[], int]


class KGBuildResult(TypedDict):
    built: list[str]
    failed: list[str]
    skipped: list[str]


class ScaleBuildManifest(TypedDict, total=False):
    n_nodes: int


class JsonChatClientPort(Protocol):
    model: str

    @property
    def configured(self) -> bool: ...

    def chat_json(
        self,
        messages: List[Dict[str, str]],
        response_schema_hint: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        temperature: float = 1.0,
        top_p: float = 1.0,
        max_tokens: Optional[int] = None,
        cancel_event: CancelEvent = None,
        bypass_cache: bool = False,
        response_validator: Optional[Callable[[str], bool]] = None,
        thinking_mode: Optional[Literal["enabled", "disabled"]] = None,
        # Optional OUT-parameter (``app.core.llm.CALL_STATS_KWARG``): a
        # caller-owned mapping the implementation fills with this call's
        # provider-side outcome. It belongs on the port because the reflect layer
        # forwards it through the scheduled adapter down to the physical client —
        # without it, an empty completion and one the server cut off at
        # ``max_tokens`` are the same empty string everywhere downstream. Callers
        # that omit it are unaffected; implementations that cannot fill it declare
        # ``supports_call_stats = False`` and leave the mapping untouched.
        #
        # Keys an implementation writes on every exit it reports at all:
        #   ``status``            — ``ok`` | ``cancelled`` | ``error`` |
        #                           ``cache_hit`` (served from the implementation's
        #                           own process-side response cache; says nothing
        #                           about any provider-side prefix reuse).
        #   ``call_wall_ms``      — int, monotonic duration of this one call.
        #   ``attempts``          — int, provider requests ISSUED for this ONE
        #                           logical call. Above 1 whenever a retry or a
        #                           silent fallback fired; 0 on a cache hit.
        #   ``attempts_observed`` — True, meaning that count was taken at the
        #                           transport. Its ABSENCE (an untouched mapping)
        #                           is the signal that the request count is
        #                           unknown, and must never be read as zero.
        # Written only when they exist; an absent key means "not observed":
        #   ``finish_reason``     — str. ``""`` means the provider did not report
        #                           one; the key being absent means no completion
        #                           was produced at all.
        #   ``response_chars``    — int, length of the text handed back to the
        #                           caller (not of any clipped log copy).
        #   ``usage``             — dict of plain token counters; a counter the
        #                           provider did not report is an absent key,
        #                           never a fabricated 0.
        call_stats: Optional[Dict[str, Any]] = None,
    ) -> str: ...


class RerankClientPort(Protocol):
    @property
    def configured(self) -> bool: ...

    def rerank(
        self,
        query: str,
        documents: List[str],
        on_error: Callable[[Exception], None] | None = None,
        *,
        cancel_event: Any = None,
        timeout: float | None = None,
    ) -> list[int]: ...


class DirectedGraphPort(Protocol):
    def __getitem__(self, index: int) -> dict[str, object]: ...
    def successor_indices(self, index: int) -> Sequence[int]: ...
    def get_edge_data(self, source: int, target: int) -> dict[str, object]: ...


class IdentityReadRepository(Protocol):
    """The identity reads the facade itself carries (``NotebookRepository``
    inherits only these). Account writes, sessions and per-user settings live
    on ``IdentityRepository``, which ``deps.identity_repository()`` hands out
    as the runtime identity store, not the facade."""

    def current_user(self) -> UserProfile: ...
    def resolve_session(self, token: str) -> UserProfile | None: ...
    def audit_labels_for_user_ids(self, user_ids: Sequence[str]) -> dict[str, str]: ...


class IdentityRepository(IdentityReadRepository, Protocol):
    def create_user(self, username: str, password: str) -> UserProfile: ...
    def register_user_with_session(self, username: str, password: str) -> tuple[UserProfile, str]: ...
    # 测试观察点:生产登录刻意合成一个写事务(login_with_password);拆开的验密 / 建会话只给用例摆会话与核对口令
    def authenticate_user(self, username: str, password: str) -> UserProfile | None: ...
    def login_with_password(self, username: str, password: str) -> tuple[UserProfile, str] | None: ...
    # 测试观察点:生产登录刻意合成一个写事务(login_with_password);拆开的验密 / 建会话只给用例摆会话与核对口令
    def create_session(self, user_id: str) -> str: ...
    def delete_session(self, token: str) -> None: ...
    def set_user_role(self, actor_id: str, user_id: str, role: str) -> dict[str, str]: ...
    def set_user_ui_mode(self, user_id: str, ui_mode: str) -> UserProfile: ...
    # 系统更新通知(per-user 已看基线):``users.seen_release_ordinal`` 是该用户
    # 已看过说明的最新主线序号,NULL = 从未记录。``initialize`` 仅在仍为 NULL
    # 时写入(幂等,并发首读只有一次生效);``advance`` 用单条 SQL 原子取
    # max,只增不减。用户不存在时 get 返回 None、两个写方法是空操作。
    def get_seen_release_ordinal(self, user_id: str) -> int | None: ...
    def initialize_seen_release_ordinal(self, user_id: str, ordinal: int) -> None: ...
    def advance_seen_release_ordinal(self, user_id: str, ordinal: int) -> None: ...
    # Agentic Memory P3(B-Profile,T6):读-改-写 ``user_profiles.
    # search_profile_json`` 里的若干字段并返回更新后的 UserProfile。
    # ``origin="user"``(自助编辑,PATCH /me/search-profile)无条件覆盖;
    # ``origin="job"``(T7 归纳)跳过已被用户写过的字段——两侧规则都在
    # ``app.services.search_profile.merge_field`` 里,这里只是端口签名。
    # 读-改-写必须在同一写事务内(SQLite 写锁天然串行/PostgreSQL 显式行锁),
    # 否则用户编辑与后台归纳并发写会互相丢字段。
    def set_user_search_profile(
        self, user_id: str, fields: "Mapping[str, object]", origin: str
    ) -> UserProfile: ...
    # Agentic Memory P3(B-Profile,T8):一次主键点读该用户的检索/回答风格偏好
    # **文档**(``app.services.search_profile.parse_search_profile`` 的返回形状,
    # 而非整个 ``UserProfile``——Ask/reasoning-plan 注入点只需要这一份 JSON 去
    # 喂 ``render_style_block``,不需要 email/display_name/role 这些字段,
    # 也不必像 ``current_user()``/``_user_profile`` 那样再 join ``users`` 表)。
    # 行不存在、列缺失(旧库未跑迁移)或畸形 JSON 一律 fail-open 到
    # ``None``——调用方(``AskService._search_profile_style_block``/
    # ``ReasoningRetriever.run()``)据此把风格提示渲染成空串,调用形状与接入前
    # 逐字相同。绝不读 ``current_user()`` ContextVar——调用方必须显式传入
    # user_id(见两处调用方各自的红线注释)。
    def get_user_search_profile(self, user_id: str) -> "dict | None": ...
    def change_user_password(
        self, user_id: str, old_password: str, new_password: str, *, keep_token: str | None = None
    ) -> None: ...
    def admin_reset_user_password(
        self, actor_id: str, user_id: str, new_password: str
    ) -> dict[str, str]: ...
    def global_document_limit_default(self) -> int: ...
    def set_global_document_limit_default(self, actor_id: str, value: int) -> dict[str, int]: ...
    def set_user_document_limit_override(
        self, actor_id: str, user_id: str, value: int | None
    ) -> dict: ...


@runtime_checkable
class ModelStatusStorePort(Protocol):
    def get_all(self) -> dict[str, dict[str, object]]: ...

    def record(
        self,
        *,
        service_id: str,
        config_fingerprint: str,
        status: Literal["ok", "error"],
        latency_ms: int,
        code: str,
        trigger: Literal["manual_test", "observed_failure", "recovery_probe"],
        support_id: str,
        checked_at: str,
    ) -> None: ...


@runtime_checkable
class ExtensionToggleStorePort(Protocol):
    """部署插件运行时开关 + 审计。无行 = 启用——见两个后端 store 实现。"""

    def extension_runtime_disabled_ids(self) -> frozenset[str]: ...

    def list_extension_runtime_toggles(self) -> list[dict]: ...

    def set_extension_runtime_enabled(
        self, plugin_id: str, enabled: bool, actor_id: str,
        *, require_sso_admin: bool = False,
    ) -> dict: ...


class AskIntentHandleStorePort(Protocol):
    """MCP ``ask`` clarification handles (v90/0070): an opaque token keyed
    to the understood contract, for one hour. ``put`` purges expired rows;
    ``get`` answers None for an expired, unknown or foreign token."""

    def put_intent_handle(
        self,
        *,
        token: str,
        owner_id: str,
        scope_key: str,
        question_sha256: str,
        contract: dict,
        understanding_ms: int,
        ttl_seconds: int,
    ) -> None: ...

    def get_intent_handle(self, token: str, *, owner_id: str) -> "dict | None": ...


class MemorySuggestStorePort(Protocol):
    """Auto user-memory suggestions (v106/0087; design 2026-10-28).

    Rows: ``memory_suggest_users`` (the per-user switch and UTC daily budget),
    ``memory_suggest_jobs`` (one single-flight row per (notebook, owner): the
    ``agent_profile_jobs`` claim/settle protocol plus the sampling cursor) and
    ``memory_suggest_fingerprints`` (hash-only "never suggest again" rows).
    Every read binds its owner in SQL: ask jobs by ``created_by``, answers and
    feedback through ``conversations.created_by``, memories by ``created_by``.
    Instants are ISO strings in and out.
    """

    # Pure in-memory invalidation stamp; None while any mode writer is active.
    def mode_epoch(self) -> int | None: ...

    def user_state(self, owner_id: str) -> "dict | None": ...

    # The ONLY writer of user_profiles.memory_mode (with the switch row, in one
    # transaction); switching to manual deletes the owner's job rows. A supplied
    # clock is sampled after acquiring the write/mode barrier, so opt-in cannot
    # predate a read-loss transaction it waited for. Explicit instants remain
    # supported for deterministic fixtures.
    def set_memory_mode(self, user_id: str, mode: str, *, now: str | Callable[[], str]) -> None: ...

    # One write transaction, gated on the owner's switch being on AND the owner
    # still reading this live notebook (0 = not counted; PostgreSQL share-locks
    # the access rows first): creates the row at the triggering ask (inclusive)
    # or only counts; an empty/foreign ask id starts the window at ``now``.
    def note_signal(
        self, notebook_id: str, owner_id: str, *, ask_job_id: str, now: str
    ) -> int: ...

    def claim(
        self, notebook_id: str, owner_id: str, *, claim_token: str, now: str
    ) -> "dict | None": ...

    # CAS on the claim token; ``cursor`` None keeps it, else (created_at, id,
    # inclusive). Consumes the pending count observed at claim time.
    def settle(
        self,
        notebook_id: str,
        owner_id: str,
        *,
        claim_token: str,
        outcome: str,
        failure_reason: str,
        cursor: "tuple[str, str, bool] | None",
        consecutive_failures: int,
        consumed_pending: int,
        candidates_written: int,
        now: str,
    ) -> bool: ...

    # Settles rows a restart left ``running`` as one ``failed`` run
    # (FAILURE_REASON_INTERRUPTED, consecutive_failures + 1, cursor kept).
    def sweep_stale_on_start(self, *, now: str) -> int: ...

    # Rechecks current authority; surviving/regranted readers keep their window.
    def clear_job_rows(self, notebook_id: str, owner_ids: Sequence[str]) -> int: ...

    # One conditional UPDATE; False = at the cap for ``today_utc`` (or no row).
    def reserve_daily_quota(
        self, owner_id: str, *, today_utc: str, cap: int, now: str
    ) -> bool: ...

    def unadopted_candidate_count(self, owner_id: str, notebook_id: str) -> int: ...

    # ``{id, created_at}`` of the owner's earliest still-running ask here that
    # the sampling predicate would read once done within the current cursor
    # window. Read before the sampling scans; retain this fence until settle.
    def earliest_unfinished_ask(
        self, owner_id: str, notebook_id: str, *,
        cursor_created_at: str, cursor_id: str, inclusive: bool,
    ) -> dict[str, Any] | None: ...

    # The owner's finished web answers here (no report follow-up), ascending
    # from the cursor.
    def clarified_scan(
        self,
        owner_id: str,
        notebook_id: str,
        *,
        cursor_created_at: str,
        cursor_id: str,
        inclusive: bool,
        limit: int,
    ) -> list[dict]: ...

    # Ascending eligible asks and their immediate, independently eligible
    # same-conversation predecessor; the predecessor cannot predate this window.
    def corrected_scan(
        self,
        owner_id: str,
        notebook_id: str,
        *,
        cursor_created_at: str,
        cursor_id: str,
        inclusive: bool,
        window_started_at: str,
        limit: int,
    ) -> list[dict]: ...

    # Same predicate, newest first, at or after ``lower``.
    def repeated_window(
        self, owner_id: str, notebook_id: str, *, lower: str, limit: int
    ) -> list[dict]: ...

    # Only the owner's answers; the finalized intent's clarification answers
    # as {id, question, answer} (question cut to clarification_chars); the
    # excerpt is cut in SQL.
    def answer_projections(
        self,
        owner_id: str,
        answer_ids: Sequence[str],
        *,
        excerpt_chars: int,
        clarification_chars: int,
        with_sources: bool = False,
    ) -> dict[str, dict]: ...

    def latest_feedback(self, owner_id: str, answer_ids: Sequence[str]) -> dict[str, str]: ...

    # Any status (``idx_memory_answer_once``).
    def answers_with_memory(self, owner_id: str, answer_ids: Sequence[str]) -> set[str]: ...

    # Present = kind 'proposed', or an unexpired 'declined'.
    def fingerprints_present(
        self, owner_id: str, notebook_id: str, fingerprints: Sequence[str], *, now: str
    ) -> set[str]: ...

    # 'proposed' upgrades 'declined' and never expires; 'declined' never
    # downgrades 'proposed' and only extends a later expiry.
    def write_fingerprints(
        self,
        owner_id: str,
        notebook_id: str,
        fingerprints: Sequence[str],
        *,
        kind: str,
        expires_at: "str | None",
        now: str,
    ) -> None: ...

    # Per item: vector side (raw cosine over the most recently updated
    # vector-bearing memories) then lexical side; ``statuses`` must be a subset
    # of MemoryStatus (ValueError otherwise).
    def suggest_neighbors(
        self,
        owner_id: str,
        notebook_id: str,
        *,
        query_vectors: Sequence[Sequence[float]],
        lexical_queries: Sequence[str],
        statuses: Sequence[str],
        k: int,
    ) -> list[list[dict]]: ...

    # candidate -> rejected (revision reason 'expired') for suggestions only.
    def expire_overdue(
        self,
        *,
        now: str,
        cutoff: str,
        limit: int,
        owner_id: "str | None" = None,
        notebook_id: "str | None" = None,
    ) -> list[dict]: ...


@runtime_checkable
class WishStorePort(Protocol):
    def create_wish(
        self, *, kind: str, title: str, content: str, actor_id: str
    ) -> dict: ...

    def list_wishes(
        self,
        *,
        actor_id: str,
        kind: str | None = None,
        status: str | None = None,
        sort: str = "priority",
        offset: int = 0,
        limit: int = WISH_PAGE_DEFAULT,
    ) -> dict: ...

    def update_wish(
        self,
        wish_id: str,
        *,
        actor_id: str,
        kind: str | None = None,
        title: str | None = None,
        content: str | None = None,
    ) -> dict: ...

    def delete_wish(self, wish_id: str, *, actor_id: str) -> None: ...

    def set_wish_status(
        self, wish_id: str, *, status: str, actor_id: str
    ) -> dict: ...

    def toggle_wish_vote(self, wish_id: str, actor_id: str) -> dict: ...


@runtime_checkable
class KnowhowHistoryStorePort(Protocol):
    def head_seq(self, table_id: str) -> int: ...
    # 测试观察点:流水 / 里程碑观察点(生产走 knowhow_history_page 快照)
    def list_changes(
        self, table_id: str, limit: int = 50, before_seq: int | None = None
    ) -> list[dict]: ...
    def history_page(
        self, table_id: str, limit: int = 50, before_seq: int | None = None
    ) -> dict: ...
    def get_change(self, table_id: str, seq: int) -> dict | None: ...
    def changes_between(
        self, table_id: str, from_seq: int, to_seq: int
    ) -> list[dict]: ...
    def cell_history(
        self, table_id: str, row_id: str, column_id: str, limit: int = 50
    ) -> list[dict]: ...
    def revert_to(
        self, table_id: str, target_seq: int, expected_head_seq: int,
        actor: str = "",
    ) -> dict: ...
    def create_milestone(
        self, table_id: str, seq: int, name: str, note: str, created_by: str
    ) -> dict: ...
    def delete_milestone(self, table_id: str, milestone_id: str) -> None: ...
    # 测试观察点:流水 / 里程碑观察点(生产走 knowhow_history_page 快照)
    def list_milestones(self, table_id: str) -> list[dict]: ...
    def prune(self, table_id: str, before_iso: str) -> dict: ...


@runtime_checkable
class IdentityStorePort(IdentityRepository, Protocol):
    """Identity-store surface used by backend-neutral composition."""

    auth: AuthStorePort

    @staticmethod
    def _user_profile(user: object, profile: object) -> UserProfile: ...
    def user_document_limit_override(self, user_id: str) -> "int | None": ...
    def effective_document_limit(self, user_id: "str | None") -> int: ...
    def notebook_owner(self, notebook_id: str) -> "tuple[str | None, str | None]": ...


class NotebookAccessReadRepository(Protocol):
    """The access reads the facade itself carries (``NotebookRepository`` and
    ``McpMemoryRepository`` inherit only these). Membership, admin, ownership
    and sync-origin checks live on ``NotebookAccessRepository``, which
    ``deps.notebook_access_repository()`` hands out as the runtime sharing
    service, not the facade."""

    def user_can_access_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    def user_can_read_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    # P0-T2: exposed so callers that must resolve a source's owning notebook
    # BEFORE applying a capability guard (source_routes.py's body-level owner
    # self-checks — a route whose notebook_id is not a URL path segment, so it
    # cannot use a static Depends(require_notebook_capability(...))) can reuse
    # the same predicate the capability factory uses, instead of hand-rolling
    # an owner comparison (`<notebook owner of source> == user.id`).
    # `viewer_id` (E3-1): the Memory owner gate of the source/element read
    # endpoints — a Memory source not created by the viewer answers None, the
    # same as a missing id. `visible_only` (E3-1): the gate of the generic
    # source write endpoints — Memory/Knowhow projection rows answer None.
    # Exactly one of the two is required (TypeError otherwise): there is no
    # ungated mode, so a caller that forgets to choose fails loudly. No
    # in-tree plugin or extension SDK surface calls this method.
    def source_notebook_id(
        self,
        source_id: str,
        *,
        viewer_id: str | None = None,
        visible_only: bool = False,
    ) -> str | None: ...


class NotebookAccessRepository(NotebookAccessReadRepository, Protocol):
    # None means refused; an authorized legacy notebook may have owner_id="",
    # the same normalization as NotebookAccess. Callers must use `is None`.
    def owner_if_can_edit(self, notebook_id: str, user_id: str) -> str | None: ...
    def owner_if_can_admin(self, notebook_id: str, user_id: str) -> str | None: ...
    def collab_pulse_wanted(self, notebook_id: str, user_id: str) -> bool: ...
    # `DELETE /api/notebooks/{id}` 依赖专属（codex #659 R6 P2）:owner 判定
    # 不带生命周期过滤,好让 owner 对自己正在删除/拷贝中的库仍然"看得见"这一行,
    # 使路由体内的 request() 走到它自己的 409 分支而不是被依赖层挡成假 404。
    # 消费点只有 `deps.require_notebook_delete` 与 `deps.require_notebook_cancel_delete`;
    # 其它任何写端点都必须继续用
    # `user_can_access_notebook`(连同它的生命周期过滤)。
    def user_owns_notebook_regardless_of_lifecycle(
        self, notebook_id: str, user_id: str
    ) -> bool: ...
    def is_member(self, notebook_id: str, user_id: str) -> bool: ...
    # 管理权(P2 能力翻转):owner ∪ role='admin' 的有效授权边。与写权**并列**而不是
    # 取代它——notebook:delete 与 Agent/MCP 面仍恒 owner,两条谓词各有引用者。
    def user_can_admin_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    # 编辑权(分享编辑 P1,决策 D1):owner ∪ role IN ('admin','editor') 的有效授权边。
    # 与管理权并列——七个内容写能力走它,notebook:grant/manage 仍走管理权。
    def user_can_edit_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    # 访问级别点查(PD-5):一条语句答出 owner/admin/edit/read 与库主 id;无权或库
    # 不存在/非存活为 None。供既要判档、又要知道调用者是哪一档的体内判定用。
    def notebook_access_level(
        self, notebook_id: str, user_id: str
    ) -> NotebookAccess | None: ...
    # 目标端写入围栏的读侧(docs/incremental-sync-design.md §5):非空 ⇒ 这本笔记本
    # 是从别的环境同步来的镜像,值是源环境标识;本地库与不存在的行都返回 ''。
    # 它**不是**授权判定——`_CAPABILITY_MIRROR_FENCE` 在能力守卫放行之后才查它,
    # 所以它既不带生命周期过滤,也不回答「存不存在」。
    def notebook_sync_origin(self, notebook_id: str) -> str: ...
    def user_can_read_source(self, source_id: str, user_id: str) -> bool: ...
    def conversation_owner(self, conversation_id: str) -> str | None: ...
    # Authorisation for anything that acts on an answer: notebook read access AND
    # being the creator of the answer's conversation (E7-4). Replaces the former
    # ``user_can_read_answer`` here, one for one.
    def user_owns_answer(self, answer_id: str, user_id: str) -> bool: ...


class MemoryRepository(Protocol):
    def create_agent_profile(
        self, owner_id: str, name: str, description: str = ""
    ) -> AgentProfile: ...
    def list_agent_profiles(
        self, owner_id: str, offset: int = 0, limit: int = 100,
        *, include_deleted: bool = False,
    ) -> list[AgentProfile]: ...
    def update_agent_profile(
        self, profile_id: str, owner_id: str, patch: Mapping[str, Any] | Any
    ) -> AgentProfile: ...
    def delete_agent_profile(self, profile_id: str, owner_id: str) -> None: ...
    def issue_agent_token(
        self, owner_id: str, agent_profile_id: str, scopes: Sequence[str],
        default_notebook_id: str, notebook_ids: Sequence[str],
        expires_at: str | None, allow_answer_links: bool = False,
    ) -> AgentTokenIssued: ...
    def list_agent_tokens(
        self, owner_id: str, offset: int = 0, limit: int = 100
    ) -> list[AgentTokenSummary]: ...
    def revoke_agent_token(
        self, owner_id: str, token_id: str
    ) -> AgentTokenSummary: ...
    def update_agent_token_access(
        self, owner_id: str, token_id: str, scopes: Sequence[str],
        default_notebook_id: str, notebook_ids: Sequence[str],
        expires_at: str | None, expected: AgentTokenAccess | None = None,
        allow_answer_links: bool = False,
    ) -> AgentTokenSummary: ...
    def agent_token_secret(self, owner_id: str, token_id: str) -> str: ...
    def resolve_agent_token(self, raw_token: str) -> AgentPrincipal | None: ...
    # (principal, "") or (None, reason code); see MemoryService.
    def resolve_agent_token_status(
        self, raw_token: str
    ) -> tuple[AgentPrincipal | None, str]: ...
    def refresh_agent_principal(self, token_id: str) -> AgentPrincipal | None: ...
    def require_agent_access(
        self, principal: AgentPrincipal, scope: str, notebook_id: str
    ) -> None: ...
    def create_memory_candidate(
        self, notebook_id: str, user_id: str, agent_profile_id: str | None,
        client_request_id: str, title: str, content_md: str, tags: Sequence[str],
        reason: str, task_context: Mapping[str, Any] | None = None,
        evidence_refs: Sequence[Mapping[str, Any]] | None = None,
    ) -> MemoryRecord: ...
    def create_memory_from_answer(
        self, notebook_id: str, user_id: str, answer_id: str, title: str,
        content_md: str, tags: Sequence[str], extract_kg: bool = True,
    ) -> MemoryRecord: ...
    def memory_kg_eligible(self, notebook_id: str) -> bool: ...
    def update_memory(
        self, memory_id: str, user_id: str, patch: MemoryUpdate
    ) -> MemoryRecord: ...
    def confirm_memory(
        self, memory_id: str, user_id: str, patch: MemoryUpdate | None = None
    ) -> MemoryRecord: ...
    def reject_memory(self, memory_id: str, user_id: str) -> MemoryRecord: ...
    def deprecate_memory(self, memory_id: str, user_id: str) -> MemoryRecord: ...
    def delete_memory(self, memory_id: str, user_id: str) -> None: ...
    def bulk_delete_memories(
        self, user_id: str, memory_ids: Sequence[str]
    ) -> int: ...
    def get_memory(self, memory_id: str, user_id: str) -> MemoryRecord: ...
    def list_memories(
        self, user_id: str, notebook_id: str | None = None,
        status: str | None = None, origin: str | None = None, query: str = "",
        offset: int = 0, limit: int = 50,
    ) -> PaginatedMemories: ...
    def answer_memory_links(
        self, notebook_id: str, user_id: str, answer_ids: Sequence[str]
    ) -> dict[str, str]: ...
    def propose_memory_promotion(
        self, memory_id: str, user_id: str, *, target_base_id: str = ""
    ) -> dict: ...
    def transfer_memories(
        self, user_id: str, memory_ids: list[str], target_notebook_id: str,
        mode: str, extract_kg: bool = True,
    ) -> list[dict]: ...


class AnswerMemorySourceRepository(Protocol):
    """The one ask-state read the Memory routes make (``answer_memory_source``),
    as ``deps.ask_state_repository()`` hands it out. That accessor returns the
    facade, which carries only this member of the store-side
    ``AskStateStorePort`` -- binding the facade to the whole store port would
    promise methods it does not have."""

    def answer_memory_source(self, answer_id: str) -> dict[str, Any]: ...


class NotebookCatalogRepository(Protocol):
    def list_notebooks(self) -> list[NotebookSummary]: ...
    def create_notebook(self, payload: NotebookCreate) -> NotebookSummary: ...
    def get_notebook(self, notebook_id: str) -> NotebookSummary: ...
    def update_notebook(self, notebook_id: str, payload: NotebookUpdate) -> NotebookSummary: ...
    def delete_notebook(self, notebook_id: str) -> None: ...
    def mark_notebook_base(self, notebook_id: str) -> None: ...
    def set_notebook_personal(self, notebook_id: str) -> None: ...
    def notebook_analytics(self, notebook_id: str) -> NotebookAnalytics: ...
    def search_notebook(self, notebook_id: str, query: str) -> NotebookSearchResponse: ...


class NotebookShareReadRepository(Protocol):
    """The sharing reads the facade itself carries (``NotebookRepository``
    inherits only these). Share, copy and membership writes live on
    ``NotebookSharingRepository``, which ``deps.notebook_sharing_repository()``
    hands out as the runtime sharing service, not the facade."""

    def notebook_copy_stats(self, notebook_id: str) -> dict: ...
    def shared_preview(self, notebook_id: str) -> dict: ...
    def shared_by_me(self, user_id: str) -> list: ...


class NotebookSharingRepository(NotebookShareReadRepository, Protocol):
    # The share-state read the sharing routes make; the facade never carried a
    # consumer for it, so it is not part of ``NotebookShareReadRepository``.
    def share_state(self, notebook_id: str) -> dict: ...
    def share_notebook(self, notebook_id: str) -> dict: ...
    def unshare_notebook(self, notebook_id: str) -> None: ...
    def find_notebook_by_share_token(self, token: str) -> str | None: ...
    def copy_notebook(self, source_notebook_id: str, *, new_owner_id: str, actor_label: str | None = None, new_name: str | None = None) -> NotebookSummary: ...
    def add_member(self, notebook_id: str, user_id: str) -> None: ...
    def remove_member(self, notebook_id: str, user_id: str) -> None: ...
    def list_members(self, notebook_id: str) -> list: ...
    def join_shared(self, notebook_id: str, user_id: str, *, share_token: str) -> NotebookSummary: ...


class SourceRepository(Protocol):
    def list_sources(self, notebook_id: str) -> list[SourceSummary]: ...
    def list_sources_page(self, notebook_id: str, offset: int = 0, limit: int = 50, q: str = "") -> PaginatedSources: ...
    def import_sources(self, notebook_id: str, payload: SourceImportRequest) -> list[SourceSummary]: ...
    # ``agent_profile_id`` non-empty stamps v48 Agent provenance on rows the call
    # CREATES ("" -> NULL = a person added it). Reused dedup rows keep theirs.
    # ``capacity_limit`` is the notebook's ABSOLUTE visible-document ceiling
    # (None = exempt/offline), re-counted atomically inside each creation write
    # transaction — not a pre-computed remaining budget, which would re-open the
    # check-then-insert race this parameter closes. Over-limit URLs land in
    # ``rejected``; an over-limit upload raises ``DocumentCapacityExceeded``.
    # Its parameter POSITION differs between the two methods on purpose:
    # ``add_url_sources`` keeps it in the slot the retired ``capacity`` budget
    # occupied, ``upload_sources`` appends it last — both choices exist so the
    # positional callers each method already had keep their argument order.
    # ``trusted_proxy_origins`` is the deployment's normalized trusted-proxy
    # origin whitelist (None/empty = no exemption): the URL probe skips only
    # the SSRF public-address check for URLs whose origin matches exactly.
    # Only the plugin-port adapter passes it; browser/MCP callers never do.
    # It gates the import PROBE half only — the parse-time download half reads
    # the deployment settings itself (process_source), independent of this
    # parameter, so passing a set the deployment did not configure still
    # leaves the created source's download unexempted.
    def add_url_sources(self, notebook_id: str, urls: Iterable[str], scheduler: SourceScheduler | None = None, capacity_limit: "int | None" = None, agent_profile_id: str = "", trusted_proxy_origins: "frozenset[str] | None" = None) -> AddUrlSourcesResult: ...
    def upload_sources(self, notebook_id: str, files: Iterable[UploadedSourceFile], scheduler: SourceScheduler | None = None, agent_profile_id: str = "", capacity_limit: "int | None" = None) -> list[UploadedSourceSummary]: ...
    def get_source(self, source_id: str) -> SourceDetail: ...
    def process_source(self, source_id: str) -> SourceSummary: ...
    # Bounded probe of the per-source parse (chunk) lock: True while a parse is
    # in flight. Consumers that only SCHEDULE work (MCP's re-parse tool) use it
    # to refuse instead of queueing a duplicate pipeline run.
    def source_parse_busy(self, source_id: str, *, timeout: float = 0.0) -> bool: ...
    def parse_source(self, source_id: str) -> SourceSummary: ...
    def source_elements(self, source_id: str) -> list[SourceElement]: ...
    def source_elements_page(self, source_id: str, offset: int = 0, limit: int = 40, anchor_element_id: str = "", *, positions: Sequence[int] | None = None) -> PaginatedSourceElements: ...
    # `uploader_must_be`(分享编辑 P1,决策 D14):只删这个人自己上传的来源,判定在
    # 删除事务锁住的那一行上;不符(含上传人为空)一律 KeyError(路由 404)。
    def delete_source(
        self, source_id: str, *, uploader_must_be: str | None = None
    ) -> None: ...
    def extract_source(self, source_id: str) -> None: ...


class KnowledgeReadRepository(Protocol):
    def knowledge_types(self, notebook_id: str) -> list[KnowledgeTypeCount]: ...
    def list_knowledge(self, notebook_id: str, object_type: str, status: str | None = None, offset: int = 0, limit: int = 50) -> PaginatedKnowledge: ...
    def knowledge_graph(self, notebook_id: str) -> KnowledgeGraph: ...
    def kg_search(self, notebook_id: str, q: str, k: int = 30) -> list: ...
    def unified_graph(self, notebook_id: str, level: str = "concept", limit: int | None = None) -> dict: ...
    def concept_detail(self, notebook_id: str, canonical_id: str, *, source_notebook_id: str = "", limit: int | None = CONCEPT_DETAIL_PAGE_MAX, after: str = "") -> dict: ...
    def node_context(self, notebook_id: str, object_id: str, *, source_notebook_id: str = "", allowed_source_ids: Sequence[str] | None = None) -> dict: ...
    def kg_neighbors(self, notebook_id: str, object_id: str, cap: int = 50, *, source_notebook_id: str = "") -> dict: ...


class SchemaRegistryRepository(Protocol):
    def list_object_schemas(self, *, can_edit: bool = False) -> list[ObjectSchemaModel]: ...
    def list_notebook_object_schemas(
        self, notebook_id: str, *, can_edit: bool = False
    ) -> list[ObjectSchemaModel]: ...
    def create_object_schema(self, payload: ObjectSchemaCreate) -> ObjectSchemaModel: ...
    def create_notebook_object_schema(
        self, notebook_id: str, payload: ObjectSchemaCreate, *, created_by: str
    ) -> ObjectSchemaModel: ...
    def update_object_schema(self, object_type: str, payload: ObjectSchemaUpdate) -> ObjectSchemaModel: ...
    def update_notebook_object_schema(
        self, notebook_id: str, object_type: str, payload: ObjectSchemaUpdate,
        *, created_by: str,
    ) -> ObjectSchemaModel: ...
    def delete_object_schema(self, object_type: str) -> None: ...
    def delete_notebook_object_schema(
        self, notebook_id: str, object_type: str
    ) -> str: ...
    def propose_schemas(self, notebook_id: str) -> list[ObjectSchemaModel]: ...


class KnowledgeGovernanceRepository(Protocol):
    # ``actor_id`` (M1, E4-3) on the four id-addressed writes below: an object
    # or relation derived from someone else's Memory answers exactly like a
    # missing id (``KeyError``); ``None`` (internal callers) owns no Memory.
    def update_knowledge(self, notebook_id: str, knowledge_id: str, payload: KnowledgeUpdate, *, actor_id: str | None = None) -> RuleCard: ...
    def find_duplicates(self, notebook_id: str, object_type: str) -> list[DuplicateGroup]: ...
    def merge_knowledge(self, notebook_id: str, source_id: str, payload: MergeRequest, *, actor_id: str | None = None) -> RuleCard: ...
    # review_queue_page is the production read (items + same-version total in
    # one call — codex #638 R2 P2's consistency contract); the facade keeps a
    # review_queue member too, but its only remaining consumers are the
    # bit-equality oracle tests, so the typed contract exposes just the page
    # form (codex #638 R3 P2).
    def review_queue_page(self, notebook_id: str, limit: int = 100) -> dict: ...
    def set_edge_review(self, notebook_id: str, rel_id: str, status: str, *, actor_id: str | None = None) -> None: ...
    def pending_merges(self, notebook_id: str) -> list[dict]: ...
    def confirm_merge(self, notebook_id: str, candidate_id: str) -> None: ...
    def reject_merge(self, notebook_id: str, candidate_id: str) -> None: ...
    def pending_conflicts(self, notebook_id: str) -> list[dict]: ...
    def confirm_conflict(self, notebook_id: str, candidate_id: str) -> dict: ...
    def reject_conflict(self, notebook_id: str, candidate_id: str) -> None: ...
    def concept_whitelist_list(self) -> list[dict]: ...
    def concept_whitelist_add(self, term: str, note: str = "") -> dict: ...
    def concept_whitelist_remove(self, term: str) -> None: ...
    def review_pending_merges(self, notebook_id: str, limit: int = 50, confirm_threshold: float | None = None, separate_threshold: float | None = None) -> dict: ...
    def merge_review_job_status(self, notebook_id: str) -> dict: ...
    def run_merge_review_job(self, notebook_id: str, *, batch: int = 100) -> dict: ...
    def propose_promotion(self, notebook_id: str, object_id: str, *, target_base_id: str = "", actor_id: str | None = None) -> dict: ...
    def list_promotion_queue(self, status_filter: str | None = None) -> list[dict]: ...
    def approve_promotion_as_reviewer(
        self, candidate_id: str, reviewer_id: str
    ) -> dict: ...
    def reject_promotion_as_reviewer(
        self, candidate_id: str, reason: str, reviewer_id: str
    ) -> dict: ...


class KgMutationPort(Protocol):
    """The KG mutation side-effect coordinator's contract (Task 14).

    Every online KG write funnels its post-commit side effects through this
    port in the frozen per-operation order (mutation_phases.json); deep-copy,
    migration/recovery/seed and streaming-ask writes are exempt and never call
    it. ``mark_unified_kg_dirty`` is the ONLY entry that advances
    kg_mutation_seq; ``bump_cluster_mutation_seq`` runs inside the caller's
    open write transaction (cluster write + bump commit atomically) and never
    touches kg_mutation_seq (rebuild keeps it stable for idempotency).
    """

    def invalidate_unified_cache(self, notebook_id: str) -> None: ...
    def mark_unified_kg_dirty(self, notebook_id: str) -> None: ...
    def bump_cluster_mutation_seq(self, connection: object, notebook_id: str) -> None: ...


class KnowledgeLifecycleRepository(Protocol):
    # ``target_limit``/``retry_partial`` 只被 worker 侧(execute)消费;
    # prepare 自批 3·W4 T-W4-1 起不再读它们(受理不计数)。调用方必须把同
    # 一对参数传给 execute,只传给 prepare 的参数会静默蒸发。
    def prepare_notebook_kg_job(
        self,
        notebook_id: str,
        mode: str,
        *,
        target_limit: int | None = None,
        retry_partial: bool = False,
        allow_without_model: bool = False,
    ) -> dict: ...
    def fail_notebook_kg_job_submission(self, job_id: str) -> bool: ...
    def execute_notebook_kg_job(
        self,
        notebook_id: str,
        job_id: str,
        mode: str,
        *,
        progress: Callable | None = None,
        target_limit: int | None = None,
        retry_partial: bool = False,
        finalize: Callable[[dict], dict | None] | None = None,
        preserve_existing_rebuild: bool = False,
        indexing_pipeline_identity: tuple[str, str, str] | None = None,
    ) -> dict: ...
    def build_notebook_kg(
        self,
        notebook_id: str,
        *,
        progress: Callable | None = None,
        target_limit: int | None = None,
        retry_partial: bool = False,
        finalize: Callable[[dict], dict | None] | None = None,
    ) -> dict: ...
    def rebuild_notebook_kg(self, notebook_id: str) -> dict: ...
    def relink_notebook_kg(self, notebook_id: str) -> dict: ...
    def start_notebook_relink(self, notebook_id: str) -> dict: ...
    def notebook_relink_status(self, notebook_id: str) -> dict: ...
    def run_notebook_relink_job(self, notebook_id: str, job_id: str) -> dict: ...
    def fail_notebook_relink_submission(self, notebook_id: str, job_id: str) -> None: ...
    def rebuild_unified_kg(self, notebook_id: str, progress: Callable[[str, int, int], None] | None = None, force: bool = False) -> int: ...
    def start_unified_kg_rebuild(self, notebook_id: str) -> dict: ...
    def unified_kg_rebuild_status(self, notebook_id: str) -> dict: ...
    def run_unified_kg_rebuild_job(self, notebook_id: str, job_id: str) -> int: ...
    def fail_unified_kg_rebuild_submission(self, notebook_id: str, job_id: str) -> None: ...
    def start_kg_delete(self, notebook_id: str) -> dict: ...
    def kg_delete_status(self, notebook_id: str) -> dict: ...
    def run_kg_delete_job(self, notebook_id: str, job_id: str) -> dict: ...
    def fail_kg_delete_submission(self, notebook_id: str, job_id: str) -> None: ...
    def unified_kg_status(self, notebook_id: str) -> dict: ...


class IndexLifecycleRepository(Protocol):
    def trigger_scale_index_rebuild(self, notebook_id: str, when: str = "now", mode: str = "auto") -> dict: ...
    def cancel_scale_index(self, notebook_id: str) -> dict: ...
    def scale_index_status(self, notebook_id: str) -> dict: ...
    def index_status(self, notebook_id: str) -> dict: ...


class AskStateRepository(Protocol):
    def begin_ask_job(self, notebook_id: str, payload: AskRequest, mode: str, cancel_event: threading.Event) -> tuple[str, str]: ...
    def finish_ask_job(self, job_id: str, status: str, *, answer_id: str = "", error: str = "") -> None: ...
    def cancel_ask_job(self, job_id: str, user_id: str) -> dict: ...
    def append_ask_trace(self, job_id: str, step: dict) -> None: ...
    def ask_job_detail(self, job_id: str) -> dict: ...
    def ask_answer_detail(self, answer_id: str) -> dict | None: ...
    def guarded_ask_detail(
        self, job_id: str, *, actor_id: str, reader_id: str | None
    ) -> ContextManager[dict]: ...
    def list_conversations(self, notebook_id: str) -> list[ConversationSummary]: ...
    def get_conversation(self, conversation_id: str) -> ConversationDetail: ...
    def rename_conversation(self, conversation_id: str, title: str) -> None: ...
    def delete_conversation(self, conversation_id: str) -> None: ...
    def bulk_delete_conversations(
        self, notebook_id: str, older_than_days: int
    ) -> ConversationBulkDeleteResult: ...
    def submit_feedback(self, answer_id: str, payload: FeedbackRequest) -> FeedbackResponse: ...

    # --- Public share links -------------------------------------------------
    # Mirrors ReportRepository's block below. `public_conversation_by_token` is
    # the ONLY conversation read reachable without a session, so it takes no
    # notebook/owner argument: the token is the whole authorization, and it must
    # never consult the current-user ContextVar (which falls back to the seeded
    # admin when unset). `conversation_creator` is the notebook-scoped ownership
    # read behind the authenticated share endpoints' row-level gate.
    # `share_conversation` refuses a conversation with no committed answer
    # atomically (raises `ConversationHasNoShareableAnswer`, no token minted), so
    # there is no separate rollback method.
    def conversation_creator(self, notebook_id: str, conversation_id: str) -> str | None: ...
    def share_conversation(
        self,
        notebook_id: str,
        conversation_id: str,
        expected_through_id: str | None = None,
        *, share_evidence: dict | None = None,
    ) -> dict: ...
    def conversation_share_state(self, notebook_id: str, conversation_id: str) -> dict: ...
    def unshare_conversation(self, notebook_id: str, conversation_id: str) -> None: ...
    def public_conversation_by_token(self, token: str) -> dict | None: ...


class ReportRepository(Protocol):
    def create_report(
        self,
        notebook_id: str,
        question: str,
        depth: int = 2,
        *,
        submitted_via: StoredSubmittedVia = "",
    ) -> str: ...
    def update_report(self, notebook_id: str, report_id: str, *, status=None, progress=None, error=None, outline=None, sections=None, gaps=None, references=None, content_md=None, section_status=None, understanding=None) -> None: ...
    def claim_report_intent(self, notebook_id: str, report_id: str, understanding: dict) -> bool: ...
    def claim_report_generation(
        self,
        notebook_id: str,
        report_id: str,
        understanding: dict | None = None,
    ) -> bool: ...
    def get_report(self, notebook_id: str, report_id: str) -> dict: ...
    # Admin read-only detail (GET /admin/users/{user_id}/reports/{report_id}).
    # Same fence contract as `guarded_ask_detail`: `actor_id` pins the report's
    # creator, `reader_id` is None for administrators and the caller's id for
    # self-service (live read authority re-checked inside the fence); the
    # snapshot's locks are held until the caller leaves the context.  The
    # snapshot carries `section_errors`: `[{index, title, error}]` for the
    # sections whose `failed` is true, raw text the route discloses to
    # administrators only; `[]` on the retained-summary fallback.
    def guarded_report_detail(
        self, report_id: str, *, actor_id: str, reader_id: str | None
    ) -> ContextManager[dict]: ...
    # `created_by` is keyword-only and required on both listing reads (P1 group
    # sharing): reports inside a shared notebook are private to whoever created
    # them, so every call site must state which creator it means. `None` is the
    # explicit "whole notebook" escape hatch for ops/verification reads only.
    def list_reports(self, notebook_id: str, *, created_by: str | None) -> list: ...
    def delete_report(self, notebook_id: str, report_id: str) -> None: ...
    def export_reports(self, notebook_id: str, report_ids: list, *, created_by: str | None) -> list: ...

    # --- Public share links -------------------------------------------------
    # `public_report_by_token` is the ONLY report read reachable without a
    # session, so it takes no notebook/owner argument: the token is the whole
    # authorization. It must never consult the current-user ContextVar, which
    # falls back to the seeded admin when unset. Its row also carries
    # `failed_sections` (the failed sections' raw `{index, title, error}`, read
    # only when the body carries a raw, not neutral, failure note; else None)
    # for the caller to pop and use in rewriting stored failure notes
    # neutrally; never part of the payload.
    # `memory_guard` (M4): re-count the author's Memory on the page inside the
    # transaction that sets the token; a changed count raises
    # `ShareDisclosureRequired` and writes nothing.
    def share_report(
        self, notebook_id: str, report_id: str, *,
        memory_guard: ShareMemoryGuard | None = None,
        share_evidence: dict | None = None,
    ) -> str: ...
    def unshare_report(self, notebook_id: str, report_id: str) -> None: ...
    def report_share_token(self, notebook_id: str, report_id: str) -> str: ...
    def public_report_by_token(self, token: str) -> dict | None: ...


class AdminQueryRepository(Protocol):
    def list_user_usage(self) -> list[dict[str, Any]]: ...
    def list_admin_questions(
        self,
        *,
        kind: str | None = None,
        user_id: str | None = None,
        query: str = "",
        offset: int = 0,
        limit: int = ADMIN_QUESTIONS_DEFAULT_LIMIT,
        submitted_via: StoredSubmittedVia | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]: ...
    def list_user_notebooks(self, user_id: str) -> list[dict[str, Any]]: ...
    def notebook_exists_for_owner(self, notebook_id: str, user_id: str) -> bool: ...
    def list_user_activity(
        self,
        user_id: str,
        *,
        activity_type: str | None = None,
        include_inaccessible_questions: bool = False,
        notebook_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        before_ts: str | None = None,
        before_id: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]: ...
    def notebook_analytics(self, notebook_id: str) -> NotebookAnalytics: ...
    def pending_actions_projection_rows(self, user_id: str) -> dict: ...
    def search_notebook(self, notebook_id: str, query: str) -> NotebookSearchResponse: ...
    def load_notebook_scale_facts(self, notebook_id: str) -> NotebookScaleFacts: ...


class AskExecutionPort(Protocol):
    def preview_reasoning_intent(
        self, notebook_id: str, question: str, history: str = "",
        cancel_event: CancelEvent = None, *,
        source_scope: Any = None, base_scope: Any = None,
        user_id: str | None = None, report_id: str | None = None,
    ) -> QueryIntentContract: ...
    def validate_reasoning_submission(
        self, notebook_id: str, payload: AskRequest
    ) -> None: ...
    # PR-C: the entry point's follow-up preflight, run above the job-publishing
    # step like ``validate_reasoning_submission``.  Returns a
    # ``app.services.ask_followup.FollowupResolution``; it is annotated
    # ``object`` rather than imported because ``repositories`` may not grow a
    # new import edge into ``services``, not even under ``TYPE_CHECKING`` (see
    # ``scripts/check_architecture_boundaries.py::
    # repository_service_import_counts``, an intentional debt ceiling), and a
    # string naming a class this module never binds is an undefined name to
    # the backend lint gate (F821).
    def resolve_reasoning_followup(
        self, notebook_id: str, payload: AskRequest
    ) -> object: ...
    def ask(
        self,
        notebook_id: str,
        payload: AskRequest,
        *,
        submitted_via: StoredSubmittedVia = "",
        output: AskOutput = "answer",
    ) -> AskResponse | AskEvidence: ...


class McpMemoryRepository(
    MemoryRepository,
    NotebookAccessReadRepository,
    NotebookCatalogRepository,
    KnowledgeLifecycleRepository,
    AskExecutionPort,
    Protocol,
):
    """Consumer-owned MCP contract over existing composed services."""

    def agent_memory_hits(
        self,
        user_id: str,
        notebook_id: str,
        query: str,
        include_candidates: bool,
        limit: int = 8,
    ) -> list[MemoryHit]: ...


@runtime_checkable
class NotebookStorePort(Protocol):
    def tier_map(self, notebook_ids: Sequence[str]) -> dict[str, str]: ...
    def participant_notebook_ids(self, active_notebook_id: str, *, viewer_id: str | None) -> list[str]: ...
    @staticmethod
    def participant_ids(db: object, active_notebook_id: str, *, viewer_id: str | None) -> list[str]: ...
    @staticmethod
    def participant_rows(db: object, active_notebook_id: str, *, viewer_id: str | None) -> tuple[Any, list[Any]]: ...
    @staticmethod
    def participant_tiers(db: object, active_notebook_id: str, *, viewer_id: str | None) -> tuple[list[str], dict[str, str]]: ...
    def list_mount_edges_for_notebook(
        self, notebook_id: str, viewer_id: str | None = None,
        *, with_closes_when_shared: bool = False,
    ) -> list[dict]: ...
    def mounted_by_count_for_notebook(self, notebook_id: str) -> int: ...
    def mountable_for_notebook(self, notebook_id: str) -> list[dict]: ...
    def replace_mounts(self, notebook_id: str, base_notebook_ids: Sequence[str], created_by: str) -> None: ...
    def meta_for_notebook(self, notebook_id: str) -> dict | None: ...
    def apply_meta_for_notebook(self, notebook_id: str, *, guard_name: str, guard_generation: int, name: str, purpose: str) -> None: ...
    def tier(self, notebook_id: str) -> str: ...
    def indexing_pipeline_state(self, notebook_id: str) -> dict[str, str]: ...
    def set_indexing_pipeline_desired(
        self, notebook_id: str, pipeline_id: str, pipeline_version: str
    ) -> str: ...
    def attach_indexing_pipeline_job(
        self, notebook_id: str, generation: str, job_id: str
    ) -> bool: ...

# Stable database-write page shared by both indexing-stage publishers.  This
# bounds transient id lists; it never truncates a product because publishers
# continue until the matching set is empty.
INDEXING_PIPELINE_PUBLISH_DELETE_BATCH = 500


@runtime_checkable
class KgBuildJobStorePort(Protocol):
    def create_job(
        self,
        notebook_id: str,
        created_by: str,
        mode: str,
        total_sources: int,
    ) -> dict: ...
    def get(self, job_id: str) -> dict: ...
    def has_running(self, notebook_id: str) -> bool: ...
    def running_initiator(self, notebook_id: str) -> "tuple[str, str] | None": ...
    def latest(self, notebook_id: str) -> dict | None: ...
    def latest_on(
        self, db: object, notebook_id: str
    ) -> dict | None: ...
    def set_stage(
        self,
        job_id: str,
        stage: str,
        *,
        error_code: str = "",
        error_message: str = "",
    ) -> bool: ...
    def extend_total_sources(self, job_id: str, extra: int) -> bool:
        """把 ``extra`` 个新目标并进持久 ``total_sources``,只在
        ``status='running'`` 时生效(终态行返回 False、什么也不改)。

        两个消费者都在 ``_run_notebook_kg_job``:起跑时把 worker 自算的目标数
        从 0 抬到真值(批 3·W4 T-W4-1——``create_job`` 一律落 0,计数不再压在
        202 请求路径上;从 0 起 extend ≡ set),以及链 b 补漏轮把中途新发现的
        源并进分母(codex #673 R3)。两处都是「只增不减」,因为 completed/
        failed 随抽取单调前进,分母倒退会暴露 2/1 这种不可能进度。"""
        ...
    def record_source_result(
        self, job_id: str, *, succeeded: bool
    ) -> bool: ...
    def finish(
        self,
        job_id: str,
        status: str,
        *,
        error_code: str = "",
        error_message: str = "",
    ) -> bool: ...
    def clear_terminal_jobs(self, notebook_id: str) -> int:
        """把该笔记本所有非 running 且尚未 cleared 的作业行标成
        ``stage='cleared'``(只改 stage/updated_at,不删行——管理员用量按行计数),
        返回标记行数。「删除知识图谱」在排空图之前调用,使笔记本摘要不再复述
        上一次分析的结果;running 行永不触碰。"""
        ...
    def begin_indexing_pipeline_stage(
        self,
        job_id: str,
        notebook_id: str,
        pipeline_id: str,
        pipeline_version: str,
        pipeline_generation: str,
        source_ids: Sequence[str],
    ) -> None: ...
    def stage_indexing_pipeline_chunks(
        self, job_id: str, source_id: str, payload: dict
    ) -> bool: ...
    def stage_indexing_pipeline_kg(
        self, job_id: str, source_id: str, payload: dict
    ) -> bool: ...
    def complete_indexing_pipeline_stage_without_kg(self, job_id: str) -> bool: ...
    def discard_indexing_pipeline_stage(self, job_id: str) -> None: ...
    def publish_indexing_pipeline_success(
        self,
        job_id: str,
        notebook_id: str,
        pipeline_id: str,
        pipeline_version: str,
        pipeline_generation: str,
    ) -> bool:
        """Atomically publish staged products, identity and job terminal."""
        ...
    def fail_submission(self, job_id: str) -> bool: ...


@runtime_checkable
class NotebookDeleteJobStorePort(Protocol):
    """批 3·W1 PR-3 §T-3/T-4 的删除作业载体——形照 ``KgBuildJobStorePort``,
    但没有该端口的索引管线暂存/发布方法族：删除作业只有六个相位，没有
    per-source 的分阶段发布。

    Phase B 评审后修订（owner/lease CAS，见 ``mark_running``/
    ``ownership_snapshot``）：每次成功的 ``mark_running`` 都铸造一个新的
    ``lease_token``，此后该次 ``run()`` 调用发出的每一次写操作都带着同一个
    token 作 WHERE 围栏——一个被第二次 resubmit「偷走」所有权的 worker（只是
    慢，不是真死）即使继续跑下去，它的写也全部落空（rowcount 0），不会
    覆盖新主人的进度。"""

    def request(self, notebook_id: str, created_by: str) -> dict: ...
    # 中止的笔记本导入转交删除作业：``importing``(且 ``sync_origin=''``)CAS 成
    # ``deleting`` 并同事务建作业行;``stale_seconds`` 给出时只收心跳已过期的哨兵。
    # 行已不是这样的哨兵则返回 ``None``。
    def request_delete_from_import(
        self, notebook_id: str, *, stale_seconds: "float | None" = None
    ) -> "dict | None": ...
    # 删除整本笔记本的一天窗口（``app.domain.notebook_delete_grace``）：T1/T2/T3
    # 三个同事务 CAS，时刻一律显式传入（``None`` = 读一次 store 注入的时钟）。
    def request_pending(
        self, notebook_id: str, requested_by: str, *, now: object = None,
        delete_empty_immediately: bool = False,
    ) -> dict: ...
    def cancel_pending(self, notebook_id: str, *, now: object = None) -> str: ...
    def list_due_pending(self, *, now: object = None) -> list[str]: ...
    def promote_due_pending(
        self, notebook_id: str, *, now: object = None
    ) -> dict | None: ...
    def delete_notice_audience(self, notebook_id: str) -> list[str]: ...
    def recreate_for_deleting_notebook(
        self, notebook_id: str, *, attempts: int = 0
    ) -> dict:
        """§T-4 驱动 B + P1-E 的退避/上限修订：``attempts`` 是这个笔记本此前
        失败次数的延续（不是这一次新行自己的次数——新行从这个值起继续累加）。
        历史 failed 作业行与其 side-table 残留在**本方法自己的事务里**先清后
        插（codex #659 R4：分开两个事务会在崩溃窗里丢掉唯一携带 attempts/
        finished_at 的行，把重试上限重置回第一次）。"""
        ...
    def get(self, job_id: str) -> dict: ...
    def latest_for_notebook(self, notebook_id: str) -> dict | None: ...
    def mark_running(
        self, job_id: str, *, stale_cutoff_seconds: float
    ) -> str | None:
        """CAS ``'queued'``/``'waiting'`` → ``'running'``，**或**偷走一个
        ``updated_at`` 已超过 ``stale_cutoff_seconds`` 的陈旧 ``'running'``
        行（P2-a：sweep 驱动 A 对一个「实际还活着只是慢」的作业重新 submit
        时，不能无条件接管——旧 CAS 只认 queued/waiting，会让两个 run()
        并发跑同一个作业；新 CAS 加的这一条分支要求 updated_at 也确实陈旧，
        一个仍在正常心跳的活 worker 不会被这条分支偷走）。成功返回新铸造的
        ``lease_token``（此后每次写都要带它），失败返回 ``None``。"""
        ...
    def advance_phase(
        self, job_id: str, phase: str, *, lease_token: str,
        cursor_table: str = "", cursor_key: str = "", deleted_delta: int = 0,
    ) -> bool:
        """``lease_token`` 围栏写（P2-a）；``deleted_delta`` 累加进
        ``deleted_rows``（P3：这一列过去只声明用途从不写入，本修订让它名副
        其实——纯观测性质，不参与任何相位判定）。"""
        ...
    def mark_waiting(self, job_id: str, *, lease_token: str, note: str = "") -> bool:
        """**专属相位 2（quiesce）超时**（P2-c）——磁盘/锁不可用一律走
        ``mark_queued``，不再共用 'waiting'。"""
        ...
    def mark_queued(self, job_id: str, *, lease_token: str, note: str = "") -> bool:
        """相位 3/4/5 的独占锁拿不到/复验丢失时的落点（P1-B/P2-c）：置回
        ``'queued'``，交扫尾按正常节奏重排——不是 ``'waiting'``（那个状态只
        表示「在等一个在跑的 KG 重建停下」，锁不可用是另一种「在排队等一个
        资源」，两者对运维的含义不同，不应共用同一个状态值）。"""
        ...
    def finish(
        self, job_id: str, status: str, *, lease_token: str,
        error_code: str = "", error_message: str = "",
    ) -> bool:
        """``status='failed'`` 时同事务把 ``attempts`` 自增 1（P1-E）——
        ``recreate_for_deleting_notebook`` 靠这个值做退避与上限判定。

        P2-b（codex PR#659 round 1）：**带 ``lease_token`` 围栏**——旧版本
        故意不围栏，理由是「必须结算一个可能已经失去所有权的作业，围栏会让
        它永久卡死」；这个理由是错的：一个 worker 只有在 ``mark_running`` 的
        CAS 真的被别的 worker 抢走时才会失租，而 CAS 成功恰恰意味着**新主人
        必然在场**且已经在跑同一个 job_id——旧 worker 慢操作里抛出的异常此时
        应当是 no-op（它已经不是这行的所有者，没有资格替新主人的进度打
        'failed'），由新主人自己的下一次异常/成功来结算这行才是正确语义。
        不围栏的旧实现反而会出现新主人的活行被旧 worker 的迟到异常打成
        'failed' 并错误消耗一次 ``attempts``。``rowcount==0``（围栏未命中）
        只记日志，不抛异常——调用方（``run()`` 的顶层 except）本身就处在
        异常处理路径上，没有再抛一层的意义。"""
        ...
    def materialize_paths_page(
        self, job_id: str, notebook_id: str, after_id: str, limit: int,
        *, lease_token: str,
    ) -> "tuple[int, str | None] | None":
        """codex #659 R19 P2：写入 ``notebook_delete_files`` 前在同一事务里
        对作业行做 ``lease_token`` CAS（顺带刷新 ``updated_at`` 心跳——一页
        拷贝超过 sweep 窗口时不再被误判死亡）。围栏未命中返回 ``None``
        （调用方立即停手，不推进游标）；命中则照旧返回
        ``(rows_copied, last_source_id_or_None)``。"""
        ...
    def notebook_exists(self, notebook_id: str) -> bool: ...
    def ownership_snapshot(self, job_id: str) -> dict | None:
        """P1-A/P2-a：一条查询同时给出「这个作业行自己的 status/lease_token」
        与「它指向的 notebooks 行现在的 status（行不存在则为 None）」——
        取代过去 ``_still_deleting`` 分两次点查（先查作业表、再查 notebooks
        表）的写法。返回 ``{"status", "lease_token", "notebook_status"}``；
        作业行本身已经不在则返回 ``None``。"""
        ...
    def finish_residual(
        self, job_id: str, notebook_id: str, *, lease_token: str
    ) -> bool:
        """§T-4 驱动 A 的「作业行在、notebooks 行不在」残渣收尾终局
        （P1-A）：只删这个作业自己的两张 side table 行（``notebook_delete_
        files``/``notebook_delete_jobs``），**绝不**触碰归档投影或
        ``notebooks`` 表（它已经不在了）——复用
        ``NotebookDeleteJobStore.cleanup_job_on`` 的同一段 DELETE，只是这次
        是它自己的事务，不是嵌在 ``delete_row_and_orphan_embeddings``
        里面。

        P2-b：**带 ``lease_token`` 围栏**，与 ``finish`` 同一份论证——只有
        真正还持有这个 job_id 所有权的 worker 才能执行残渣收尾的终局删除；
        失租的 worker 这里也应当是 no-op（这个 job_id 的所有权已经转移给了
        真正在场的新 worker，让它自己去收尾）。围栏落在
        ``notebook_delete_jobs`` 这一行本身的 DELETE 上（先删这行、按
        rowcount 判断围栏是否命中，命中了才接着删 ``notebook_delete_files``
        侧表；没命中则两张表都不碰，不留半删状态）。返回围栏是否命中。

        codex #659 R6 P2：围栏命中时顺带 ``DELETE FROM conversations WHERE
        notebook_id=?``——这条路径里 ``notebooks`` 行更早（带外删除）就已经
        不在了，phase 3 那一次性 conversations 清扫与本次残渣收尾之间同样
        存在时间窗；理由与 ``delete_row_and_orphan_embeddings`` 的同名注释
        一致。"""
        ...

    def list_stale(self, older_than_seconds: float) -> list[dict]: ...
    def list_notebooks_missing_job(self) -> list[dict]:
        """P1-E 修订：每一项除 ``notebook_id`` 外，还带这个笔记本**最近一条
        failed 作业行**的 ``(attempts, finished_at)``（没有则两者皆
        ``None``）——调用方（``sweep_once``）用它在 Python 侧算退避窗口与
        上限，本方法自己不做时间判断（后端中立，见
        ``services/notebook_delete.py`` 的退避常量）。"""
        ...

    # ---- 批 3·W1 PR-3 Phase B: 相位 3(rows)批删原语（design §1.5） ----
    def delete_direct_page_form_one(
        self, table: str, id_column: str, filter_column: str,
        filter_value: str, cursor: str, limit: int,
    ) -> tuple[int, str | None]:
        """形一：keyset 取一页 ``id_column`` → 同事务 ``DELETE ... WHERE
        id_column = ANY(page) AND filter_column = filter_value``。返回
        ``(本页删除行数, 本页最后一个 id 或 None)`` —— 0 即该表清空。"""
        ...
    def delete_direct_batch_form_two(
        self, table: str, filter_column: str, filter_value: str, limit: int,
    ) -> int:
        """形二：ctid/rowid 形一批，单语句同快照（design §1.5）。返回本批
        删除行数——调用方按「``rowcount == 0`` 且连续 3 轮无进展」响亮失败，
        绝不用 ``rowcount < limit`` 判终止（并发 UPDATE 可让 rowcount 小于
        limit 而仍有剩余行，见 design §1.5 的终止条件论证）。"""
        ...
    def delete_knowhow_rows_page(
        self, notebook_id: str, cursor: str, limit: int,
        *, batch_ok: Callable[[], bool] | None = None,
    ) -> tuple[int, str | None]:
        """B 类 knowhow 链，行/单元格维度一页（P1-D 修复后拆出，跑在
        ``delete_knowhow_tables_page`` 之前）：只读连接取一页
        ``knowhow_rows.id``（经 ``knowhow_tables`` 关联过滤 notebook_id）→
        用 ``_drain_children_by_parent_ids``（``batch_ok`` 门控，每个子批各自
        独立提交、≤ ``_CHILD_BATCH_SIZE`` 行）限界排水 ``knowhow_cells``/
        ``knowhow_cell_code`` → 全部排空后单独开一个事务删本页
        ``knowhow_rows``。

        codex #659 round 10 P1：「本页行数 × 各自表的列数」这条上界推导本身
        没错，但列数在应用层**没有任何上限**（``add_knowhow_column`` 只校验
        非空/去重，不校验计数）——一页 500 行落在列数异常大的表上，原先单
        事务的 ``row_id = ANY(row_ids)`` 无界 DELETE 仍可能撞 PG
        statement_timeout / 长占 SQLite 写锁，是本轮补的第二处。若排水
        中途被 ``batch_ok`` 叫停，返回 ``(len(row_ids), None)``——count 非零
        （不让调用方误判「链已排空」），``last=None`` 让调用方游标不前进，
        父行不删。``None``（既有调用方/测试）保持本方法在本参数存在之前的
        行为逐字不变。返回 ``(本页行数, 最后一个 row id 或 None)``。"""
        ...
    def delete_knowhow_tables_page(
        self, notebook_id: str, cursor: str, limit: int,
        *, batch_ok: Callable[[], bool] | None = None,
    ) -> tuple[int, str | None]:
        """B 类 knowhow 链，表维度一页——跑在 ``delete_knowhow_rows_page``
        清空之后（此时 rows/cells 早已不剩，本方法不再触碰它们；**结构性
        前提**：这个先后次序由 ``notebook_delete_tables.py`` 的 ``_CHAINS``
        元组固定顺序保证，未在本方法运行时复核，见该文件对 ``_CHAINS`` 的
        完整注释）：只读取一页 ``knowhow_tables.id``（独立只读连接）→ 逐张
        子表用 ``_drain_children_by_parent_ids``（``batch_ok`` 门控，每个
        子批各自独立提交、≤ ``_CHILD_BATCH_SIZE`` 行）限界排水
        ``knowhow_columns``/``knowhow_changes``/``knowhow_milestones``——
        codex #659 round 9 P2：一页最多 500 张表的三张子表**合计**行数才是
        真正无界的维度（单表虽小，500 张表乘起来仍可能撞 PG
        statement_timeout / 长占 SQLite 写锁），不能再当"同量级小表"一次性
        单事务删完 → 三张子表全部排空之后，才单独开一个事务删本页
        ``knowhow_tables`` 行本身。若某张子表排水中途被 ``batch_ok`` 叫停，
        返回 ``(len(table_ids), None)``——count 非零（不让调用方误判「链已
        排空」），``last=None`` 让调用方的游标不前进，父表行本身不删。
        ``None``（既有调用方/测试）保持本方法在本参数存在之前的行为逐字
        不变。返回 ``(本页 table 数, 最后一个 table id 或 None)``。"""
        ...
    def delete_indexing_pipeline_stages_page(
        self, notebook_id: str, cursor: str, limit: int,
        *, batch_ok: Callable[[], bool] | None = None,
    ) -> tuple[int, str | None]:
        """B 类 indexing_pipeline_stages 链一页：只读连接取一页
        ``indexing_pipeline_stages.job_id`` → 用 ``_drain_children_by_parent_
        ids``（``batch_ok`` 门控，每个子批各自独立提交、≤
        ``_CHILD_BATCH_SIZE`` 行）限界排水 ``indexing_pipeline_stage_
        sources``（按 job_id ∈ 本页——codex #659 round 10 P1：一页 500 个
        job 合计牵出的 source 数可能远超一批的量级，此前虽然每条 DELETE
        语句有界，但整个循环仍挤在同一个事务里，事务总行量无界）→ 全部
        排空后单独开一个事务删本页 ``indexing_pipeline_stages``。若排水
        中途被 ``batch_ok`` 叫停，返回 ``(len(job_ids), None)``——count 非零
        （不让调用方误判「链已排空」），``last=None`` 让调用方游标不前进，
        父行不删。``None``（既有调用方/测试）保持本方法在本参数存在之前的
        行为逐字不变。返回 ``(本页 job 数, 最后一个 job_id 或 None)``。"""
        ...
    def delete_memory_items_page(
        self, notebook_id: str, cursor: str, limit: int,
    ) -> tuple[int, str | None]:
        """B 类 memory_items 链一页：取一页 ``memory_items.id`` → 先删
        ``memory_embeddings``/``memory_provenance``/``memory_revisions``
        （按 memory_id ∈ 本页——每条 memory 的这三张表天然行数很小，不需要
        P1-D 那类子批拆分）→ 再删本页 ``memory_items``。返回
        ``(本页 memory 数, 最后一个 id 或 None)``。"""
        ...
    def delete_source_elements_page(
        self, notebook_id: str, cursor: str, limit: int,
        *, batch_ok: Callable[[], bool] | None = None,
    ) -> tuple[int, str | None]:
        """只读父链：``sources`` 是归档输入表，相位 3 不删它的行，只分页
        读它的 ``id``（不删，独立一个只读事务）来驱动 ``source_elements``
        的清理；子级删除（P1-D：ctid/rowid 有界子批循环，各自独立提交的
        事务，直到这批父 source 确实一个子元素都不剩）与父页读分开——500
        个父 source 合计可能牵出远超一批量级的子元素，绝不用一条无界
        ``= ANY(source_ids)`` 语句删完。返回 ``(本页 source 数, 最后一个
        source id 或 None)`` —— 终止判据是**父页为空**，不是子表删除数为 0
        （某个 source 本就没有 element 是合法状态，不应提前终止分页）。

        ``batch_ok``（codex #659 round 8 P1）：在子批循环**每次提交之间**
        调用（不含第一次——调用方自己的 ``_batch_ok`` 已经在调用这整个方法
        之前查过一次）；返回 False 时子批循环就地停手，本方法返回
        ``(len(source_ids), None)``——count 非零（不让调用方的循环把它误判成
        「链已排空」），但 ``last=None`` 让调用方 ``cursor = last or cursor``
        变成 no-op，游标不前进；调用方下一轮自己的 ``_batch_ok`` 会用同一份
        失效状态立即失败，把作业交还扫尾，不会带着丢失的所有权硬闯。
        ``None``（每一个既有调用方/测试）保持这个方法的行为与本参数存在之前
        逐字相同。"""
        ...
    def delete_ask_trace_steps_page(
        self, notebook_id: str, cursor: str, limit: int,
        *, batch_ok: Callable[[], bool] | None = None,
    ) -> tuple[int, str | None]:
        """只读父链，同 ``delete_source_elements_page``（含 P1-D 的子批拆分、
        codex #659 round 8 P1 的 ``batch_ok``/``last=None`` 语义），父表换成
        ``ask_jobs``，子表换成 ``ask_trace_steps``（按 job_id）。"""
        ...
    def table_has_rows(self, table: str, filter_column: str, filter_value: str) -> bool:
        """形二终止条件的兜底存在性探针（design §1.5「定稿后处理」#1）：
        ``rowcount==0`` 之后用它分辨「表已清空」（正常终止）与「行仍在但
        连续几轮都不命中」（响亮失败信号）。"""
        ...
    def delete_fts_shadow_page(
        self, table: str, notebook_id: str, cursor_rowid: int, limit: int,
    ) -> "tuple[int, int]":
        """§4.4/P2-g + codex #659 R5：SQLite 的两张 FTS5 影子表
        （``kg_objects_fts``/``chunks_fts``）本没有到 ``notebooks`` 的 FK
        （虚表从不带级联），过去挂在相位 5 的尾巴上一条无界 DELETE——大库
        会占着 SQLite 单写者锁跑一个巨事务。现按 **rowid keyset** 每次删一
        页（返回 ``(deleted, next_cursor)``，序列整体只做一次前向扫描），
        跟着各自真身表的相位 3 单元循环到归零。PostgreSQL 上是结构性空操作
        （没有 FTS5 影子表）。runner 对每个 DirectTable 单元无条件循环它，
        不判断后端。"""
        ...

    # ---- 相位 4（files，design §T-3b）：读相位 1 物化的路径侧表 ----
    def list_files_page(
        self, job_id: str, after_ordinal: int, limit: int,
    ) -> list[dict]:
        """按 ``ordinal`` keyset 读一页 ``notebook_delete_files``（相位 1
        物化的全量 ``sources.file_path``）。只读——这些行留给相位 5 的
        ``cleanup_job_on`` 随作业行一并删除（design §T-3.1）。"""
        ...


# Both catalog stores share these bounds. They live here, on the neutral port,
# rather than in either adapter: a backend store must never import the other
# backend's module, and duplicating a bound in two adapters is exactly how the
# two silently drift into paging differently.
#
# MAX_CANDIDATE_BATCH bounds one ``add_candidates`` write (one section's rows);
# the pure layer already caps a section's rejections and its candidate list, so
# this is the write-side belt to those braces. MAX_CANDIDATE_PAGE is the hard
# ceiling on any single candidate page regardless of what a caller asks for.
CATALOG_MAX_CANDIDATE_BATCH = 128  # rows per INSERT batch; the input is
# CHUNKED to this size, never truncated to it — a store that drops rows the
# caller already counted produces exactly the under-report this feature
# exists to eliminate.
CATALOG_MAX_CANDIDATE_PAGE = 100
CATALOG_CANDIDATE_STATES = frozenset(
    {"candidate", "rejected", "applied", "dismissed"}
)
CATALOG_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


@runtime_checkable
class CatalogStorePort(Protocol):
    """Durable state for command-catalog extraction: one job row per run plus
    its reviewable candidate rows.

    Every read here is bounded on purpose. ``list_candidates`` is a keyset page
    over ``(job_id, state, position)``; ``candidates_by_ids`` and
    ``pending_candidates`` take explicit caps; ``preview_elements`` clips both
    the row count and each row's text so a cost preview can never turn into a
    full-source scan; ``source_text_stats`` is bounded the other way — it
    scans every row of one source, but returns only two integers, never any
    element text."""

    def create_job(
        self,
        notebook_id: str,
        source_id: str,
        created_by: str,
        *,
        source_generation: str = "",
    ) -> dict: ...
    def get_job(self, job_id: str) -> dict: ...
    def latest_job(self, source_id: str) -> dict | None: ...
    def active_job(self, source_id: str) -> dict | None: ...
    def latest_applied_table_id(self, source_id: str) -> str:
        """The most recently landed target across EVERY job this source has
        ever had — a bounded point query on the same
        ``(source_id, created_at DESC, id DESC)`` index ``latest_job`` already
        uses, narrowed to rows whose ``applied_table_id`` is non-empty. ``""``
        when no job for this source has ever landed a row anywhere.

        R18 (codex PR #412 review round 18): read by
        ``CommandCatalogService._resolve_target_table`` as the fallback a
        rerun's brand NEW job (its own ``applied_table_id`` still empty) uses
        so its confirm converges on the table an EARLIER job for the same
        source already wrote to, instead of re-deriving a title that may no
        longer resolve it (a knowhow rename, or a paper-metadata backfill
        changing the source's canonical title) and forking a second table.

        The id this returns is a HINT, exactly like ``job["applied_table_id"]``
        itself — the caller re-proves both existence and notebook membership
        before trusting it; this method does not touch ``knowhow_tables`` at
        all.
        """
        ...
    def start_job(self, job_id: str, sections_total: int) -> bool: ...
    def set_section_total(self, job_id: str, sections_total: int) -> bool: ...
    def record_section(
        self,
        job_id: str,
        *,
        entries: int,
        rejected: int,
        uncovered: int,
        truncated: int = 0,
    ) -> bool: ...
    def set_applied_table_id(self, job_id: str, table_id: str) -> bool:
        """Remember which knowhow table THIS job's confirms have landed in.

        Written once the first successful ``apply`` resolves a target (create
        or find-by-title) and read back on every later ``apply`` for the SAME
        job so a second confirmation page targets the SAME table even if a
        person renamed it in between — resolving by title again would either
        miss it (rename) or, worse, resolve a DIFFERENT table that happens to
        share the derived title with another source. Unconditional: apply is
        legal regardless of the job's own run status.
        """
        ...
    def finish_job(
        self,
        job_id: str,
        status: str,
        *,
        failure_reason: str = "",
        diagnostic: str = "",
    ) -> bool: ...
    def add_candidates(self, rows: Sequence[Mapping[str, Any]]) -> None: ...
    def update_candidate_payload(
        self,
        candidate_id: str,
        payload: Mapping[str, Any],
        reject_info: Mapping[str, Any],
    ) -> bool:
        """Overwrite ONE still-unreviewed candidate's payload and reject_info.

        v2's cross-window merge is the only writer. A command's documentation
        routinely spans several extraction windows (a long options table, or a
        second mention in an EXAMPLES chapter), and the catalog holds one row
        per command — so the row written when the command was first seen is
        revised in place as later windows add parameters to it, rather than a
        second row being appended for the same name.

        Deliberately narrow. It touches ``payload``/``reject_info`` and nothing
        else: ``position`` is the keyset cursor the review page pages on,
        ``state`` is the review lifecycle, and ``command_name``/``section_path``
        identify the row — a merge revises what is KNOWN about a command, never
        which command it is or where the reviewer finds it. It is also scoped to
        ``state='candidate'``, so a row a person already confirmed or skipped
        mid-run is left exactly as they saw it (the knowhow row it produced was
        written from the old payload and would not be revised by a later write
        here anyway); ``False`` says the row was not there to revise.
        """
        ...
    def list_candidates(
        self, job_id: str, *, state: str, cursor: int, limit: int
    ) -> list[dict]: ...
    def candidate_counts(self, job_id: str) -> dict[str, int]: ...
    def candidates_by_ids(
        self, job_id: str, candidate_ids: Sequence[str], *, limit: int
    ) -> list[dict]: ...
    def pending_candidates(self, job_id: str, *, limit: int) -> list[dict]: ...
    def mark_candidates_applied(
        self, job_id: str, candidate_ids: Sequence[str]
    ) -> int: ...
    def mark_candidates_dismissed(
        self,
        job_id: str,
        candidate_ids: Sequence[str],
        *,
        reject_info: Mapping[str, Any],
    ) -> int:
        """Move candidates OUT of ``candidate`` state without landing a row.

        Used for apply-time conflicts: a candidate whose command already has a
        row is left un-applied (v1's conservative merge, see
        ``CommandCatalogService.apply``) but must still leave ``candidate``
        state, or ``pending_candidates``'s cursor=0 keyset read would return
        the exact same page forever and a source whose first page is entirely
        conflicts could never be confirmed past it. ``dismissed`` is a
        terminal, non-`candidate` state distinct from ``rejected`` (which
        means "the model/grounding pass itself produced nothing usable") —
        this row WAS a legitimate command, it just already exists.
        """
        ...
    def expire_pending_candidates(
        self, job_id: str, *, reject_info: Mapping[str, Any]
    ) -> int:
        """Dismiss every still-``candidate`` row of one job in one statement.

        The complete-set counterpart of ``mark_candidates_dismissed``: that one
        takes an explicit, page-capped selection (apply's conflict set), this
        one takes the whole job. Used when a reparse invalidates a run — the
        restart guard reads "are any candidates still unreviewed", so a
        page-bounded expiry would leave a large job blocked forever.
        """
        ...
    def source_element_generation(self, source_id: str) -> str:
        """Opaque token that changes IFF this source's ``source_elements`` were
        swapped by ``replace_elements`` (a reparse).

        Snapshotted into ``catalog_jobs.source_generation`` when a run starts,
        and re-read before ``apply``/``dismiss``: a candidate row's command
        name, excerpt and section path all point at the element generation the
        run actually read, so confirming them after a reparse would write
        content the document no longer contains.

        Deliberately narrower than ``source_change_signal_rows``' token, which
        is built from ``sources.updated_at`` and is intentionally COARSE (it
        also moves on lifecycle transitions that never touch the elements).
        That signal feeds a count cache, where a false invalidation costs a
        recount; this one refuses a confirm and tells the user their source was
        reparsed, so it must not fire when it was not. Bounded: one indexed
        aggregate over one source, on human-paced paths only.
        """
        ...
    def preview_elements(
        self, source_id: str, *, limit: int, text_chars: int
    ) -> tuple[list[dict], bool]:
        """A row-capped, per-row-clipped prefix of one source's elements.

        Each row carries ``id`` / ``element_type`` / ``text`` /
        ``section_path`` plus ``full_chars``: the element's WHOLE stripped
        length, normalised exactly as ``source_text_stats`` normalises its
        sum. It cannot be derived from ``text`` (that string has already lost
        everything past ``text_chars``), and the caller needs it to subtract
        this prefix from that total exactly.
        """
        ...
    def source_text_stats(self, source_id: str) -> tuple[int, int]:
        """``(element_count, total_chars)`` over ALL of one source's elements —
        the same row universe ``preview_elements`` reads (``WHERE
        source_id=?``, no other predicate), just aggregated in SQL instead of
        clipped and returned.

        Feeds the v2 cost preview's ``estimated_windows`` (windows are packed
        by character count, so the window count is a function of the source's
        TOTAL text, not the bounded prefix ``preview_elements`` is willing to
        hydrate). One indexed, bounded scan per call — ``COUNT(*)`` and a sum
        over a single source's rows, computed entirely in SQL — and it
        transmits zero element text back to Python, unlike
        ``preview_elements`` which exists precisely to avoid that for its own
        (smaller, row-capped) read.

        ``total_chars`` sums each element's text AFTER stripping leading and
        trailing whitespace, mirroring the packer
        (``command_catalog._window_elements``). Raw ``LENGTH`` would make the
        caller's window arithmetic OVER-count — the one direction it may not
        err in, since the number is published as a lower bound. The join
        separators the packer inserts BETWEEN elements are deliberately not
        counted: that omission can only shrink the total, which keeps the
        bound on the safe side.
        """
        ...


@runtime_checkable
class SourceStorePort(Protocol):
    def visible_source_count(self, notebook_id: str, *, ceiling: frozenset | None = None) -> int: ...
    def all_visible_source_ids(
        self, notebook_id: str, *, digest_for_owner: str | None = None,
    ) -> list[str]: ...
    def hidden_source_ids(
        self, notebook_id: str, owner_id: str
    ) -> list[str]: ...
    def visible_source_scope_snapshot(
        self, notebook_id: str, source_ids: Sequence[str]
    ) -> tuple[list[str], int]: ...
    def evidence_elements(
        self, element_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]: ...
    def image_asset_rows(
        self, element_ids: Sequence[str]
    ) -> list[tuple[str, Any]]:
        """``(element_id, metadata)`` for the requested ids that are IMAGE
        elements — filtered in SQL, and WITHOUT the ``text`` column.

        Deliberately not ``evidence_elements`` plus a Python-side type test.
        The citation-image pass asks about every candidate element of every
        cited chunk, so the wide reader drags each of those element BODIES
        across the wire to answer a question about a handful of figures
        (measured on a 40-section MinerU PDF: 2 750 KiB of element text for one
        answer that attached zero images; a workbook-shaped source asks about
        908 ids at once).  Both selective predicates — the id set and
        ``element_type='image'`` — belong in the database, and ``text`` is
        never read on this path.  ``metadata`` arrives as the stored JSON TEXT
        on both backends, the same carrier ``evidence_elements`` hands over.
        """
        ...
    def source_metadata(
        self, source_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]: ...
    @staticmethod
    def retrieval_element_rows(
        db: object, notebook_id: str, *, with_navigation: bool
    ) -> list[Any]: ...
    def source_titles(self, source_ids: list[str]) -> dict[str, str]: ...
    def report_source_rows(
        self, notebook_id: str, *, representative_limit: int = 20,
        distribution_limit: int = 32,
    ) -> dict[str, Any]: ...
    def report_source_identity_rows(
        self, source_ids: Sequence[str]
    ) -> list[dict[str, Any]]: ...
    def get_source(self, source_id: str) -> SourceDetail: ...
    def mark_indexing_chunk_fallback(self, source_id: str, warning_code: str) -> None:
        """Persist/clear the visible chunk-fallback marker on the source row.

        Non-empty ``warning_code`` writes the stable
        ``INDEXING_CHUNK_FALLBACK_WARNING_PREFIX`` diagnostic only when
        ``error_message`` is empty or already carries this prefix (a MinerU
        degradation diagnostic must not be clobbered); empty ``warning_code``
        clears only this prefix's own diagnostic."""
        ...
    @staticmethod
    def source_exists_tx(connection: object, source_id: str) -> bool: ...
    @staticmethod
    def source_exists_for_update_tx(
        connection: object, source_id: str, notebook_id: str | None = None
    ) -> bool: ...
    def source_elements(self, source_id: str) -> list[SourceElement]: ...
    def source_elements_page(self, source_id: str, offset: int = 0, limit: int = 40, anchor_element_id: str = "", *, positions: Sequence[int] | None = None) -> PaginatedSourceElements: ...
    def source_elements_after(
        self, source_id: str, after: "tuple[Any, str] | None", limit: int
    ) -> "tuple[list[SourceElement], tuple[Any, str] | None]":
        """One keyset page of ``source_id``'s elements in the SAME global order
        ``source_elements`` returns (the reading order of
        ``app.repositories.element_reading_order``: ``created_at, <index
        digits>, id``), plus the cursor for the next page (``None`` once the
        walk is exhausted).

        This is the bounded reader for whole-source PIPELINES (re-embedding),
        distinct from ``source_elements_page``: that one is the source-detail
        window and pages by ``OFFSET``, which is O(n²) over a whole source.
        The cursor keeps every page an index range seek on
        ``idx_source_elements_reading_order``: on both backends a page past a
        cursor is ``after_cursor_sqls``' head range (same created_at and
        digits, later id, ordered by id) plus, only when that leaves the page
        short, its tail statement for the other two ranges.

        ``after`` carries values THIS adapter returned earlier and is never
        reparsed or reformatted — the same contract (and the same reason) as
        ``source_element_type_page``: PostgreSQL hands back ``timestamptz``
        ``datetime`` values, and a text round trip could skip or repeat a row
        at a page boundary through a microsecond/offset difference.

        Unlike ``source_elements``/``source_elements_page`` this does NOT probe
        for the source's existence: a missing source is indistinguishable from
        an exhausted one (``([], None)``), never a ``KeyError``. Callers that
        need the distinction take it from ``get_source`` before walking — a
        per-page existence probe would be a query per page for a fact the walk's
        one caller has already established.
        """
        ...
    def source_change_signal_rows(
        self, db: object, notebook_id: str
    ) -> list[tuple[str, str, str, bool]]:
        """``[(source_id, change_signal, created_at_key, user_visible)]`` for
        every physical source row EXCEPT the notebook's private Memory synthetic
        rows.

        ``change_signal`` is an OPAQUE backend-formatted token: equal tokens
        mean "this source's ``source_elements`` cannot have changed since the
        token was taken".  Adapters build it from the source row alone so the
        whole notebook costs ONE query; the collection catalog keys its
        per-source element-count cache on it (see
        ``app.services.collection_catalog``).  Never parse it, never compare
        it across backends or processes — only for equality against a token
        taken from the same store.

        ``created_at_key`` is a SORT key, not a timestamp to display or to
        compare across backends: text that orders the notebook's sources the
        way ``list_sources`` orders them (``ORDER BY created_at, id``), so the
        sources collection can walk the roster in the order the source tab
        shows it.  Adapters normalize it (PostgreSQL hands back ``datetime``
        where SQLite hands back the stored text) such that lexicographic
        comparison within one backend equals that backend's own SQL ordering.
        It rides along on a row the query already visits — the column is in the
        same row as the three signal columns, so carrying it costs nothing —
        and it is deliberately NOT part of the change signal: a source's
        creation time never changes, so folding it into the token would only
        make the token wider.

        ``user_visible`` says whether the USER-FACING source list shows this row
        — i.e. each adapter evaluates its own visible-source predicate (the one
        ``list_sources`` / ``list_sources_page`` / ``visible_document_count``
        share) as a projected column.  The sources collection is defined as "what
        the source tab lists", so it must consume that predicate rather than a
        second spelling of it, and it must NOT pay a separate query to learn it:
        nothing indexes ``source_type``, so a "which ids are hidden" query has to
        scan every source row of the notebook — on the request path, right after
        this query walked the same rows.  Evaluated in the projection it is free.
        Like ``created_at_key`` it stays out of the change signal: a source's
        type does not change, and widening the token would invalidate every
        cached count for a reason that cannot affect any of them.

        The Memory exclusion is part of the contract, not an adapter detail: a
        typed-collection listing is scoped to a notebook's participants and has
        no owner filter, so leaving Memory in would let any member of a shared
        notebook read another member's confirmed Memory through its formulas /
        tables / images / code blocks.  ``memory_source_ids`` returns exactly
        the rows this one drops.
        """
        ...
    def memory_source_ids(
        self, db: object, notebook_id: str, *,
        holders_among: Sequence[str] | None = None,
    ) -> list[str]:
        """The notebook's private Memory synthetic source ids — the exact
        complement of ``source_change_signal_rows``' exclusion, and the single
        definition of "which sources are Memory" that the services layer
        consumes.

        ``holders_among`` (E4-7, the notebook list's counts): the batched
        presence form -- ``notebook_id`` is then ignored and the answer is the
        notebook ids among ``holders_among`` that hold at least one Memory
        source (distinct, any order), in ONE statement whatever the number of
        notebooks; the list is bound through ``id_binding``.

        Bounded by the notebook's Memory count (``idx_sources_memory_id``
        allows one derived source per Memory) and index-seeked on
        ``notebook_id``.  The KG enumeration path needs the ids rather than a
        predicate because ``knowledge_objects`` carries no source type: it
        filters the rows it reads against this set, and subtracts the objects
        those sources own from the enumeration denominator.
        """
        ...
    def visible_parse_status_counts(
        self, db: object, notebook_id: str
    ) -> list[tuple[str, int]]:
        """``[(parse_status, count)]`` over the notebook's USER-VISIBLE sources.

        A separate query rather than a fourth field on
        ``source_change_signal_rows``: that row's ``change_signal`` is
        contractually OPAQUE ("never parse it"), so the ``parse_status`` baked
        into it is not readable by a consumer even though the characters are
        physically there.  Widening that tuple instead would push a column into
        the collection catalog's hottest read for a caller it does not have.

        Bounded by construction — the notebook's source rows are visited once
        (the same ``notebook_id``-prefixed seek the signal query uses; the
        visible-source predicate is a residual filter on rows already in hand,
        never a second access path) and the RESULT is one row per distinct
        status, i.e. a handful.  The visible predicate is each adapter's own
        ``VISIBLE_SOURCE_TYPES_PREDICATE``, the same one ``list_sources`` and
        ``source_change_signal_rows``' ``user_visible`` projection evaluate, so
        the denominator here means what the source tab shows.
        """
        ...
    def element_type_count_rows(
        self, db: object, source_ids: Sequence[str], element_types: Sequence[str]
    ) -> list[tuple[str, str, int]]:
        """``[(source_id, element_type, count)]`` for the requested sources,
        restricted to the requested element types.

        Bounded and index-assisted by contract: the query shape is
        ``WHERE source_id IN (...) AND element_type IN (...)
        GROUP BY source_id, element_type``, which
        ``idx_source_elements_type_reading_order`` (source_id, element_type,
        created_at, <index digits>, id) covers.  For every requested type EXCEPT ``table``,
        both adapters resolve this as a covering index search on the first
        two key columns (no heap/row fetch). ``table`` is the one exception:
        a ``table`` element whose ``location_label`` ends in " part N" (N>=2)
        is a later retrieval segment of an overlong table that parsing split
        (``parsers.py::_split_table_into_elements``) and must count once, not
        once per segment — evaluating that predicate reads ``location_label``,
        so ``table`` counts are answered by a SEPARATE statement (still index
        seek plus a cheap heap fetch, never a table scan, and deliberately
        never a ``metadata`` read: that column is JSONB/TOASTed and holds the
        full rendered table HTML, so filtering on it would force a decompress
        per candidate row). PostgreSQL's planner keeps the access-path choice
        for the non-table statement (an index or bitmap scan by selectivity);
        what the contract fixes is that the type restriction stays IN THE
        QUERY, never a post-filter in Python, so a source's prose elements
        are never read to count its formulas. Both id lists are deduplicated
        and batched by the adapter, so callers may pass a whole notebook's
        source list; types absent from a source simply do not appear in the
        result.
        """
        ...
    def element_page_rows(
        self,
        db: object,
        source_id: str,
        element_type: str,
        after: tuple[object, str] | None,
        limit: int,
    ) -> list[Any]:
        """One keyset page of ONE source's elements of ONE type, ordered by
        ``(created_at, id)`` ascending and bounded by ``limit``.

        ``after`` is the ``(created_at, id)`` pair of the last row the caller
        consumed, or ``None`` for the first page; ``created_at`` must be the
        value THIS store handed back (SQLite text / PostgreSQL ``datetime``),
        never a reformatted one — the cursor is opaque and process-local for
        exactly that reason (see ``app.services.collection_enumeration``).

        Index path is part of the contract:
        ``idx_source_elements_type_reading_order`` (source_id, element_type,
        created_at, <index digits>, id; reading order, see
        ``app.repositories.element_reading_order``) makes this an equality seek
        on the first two columns plus a range on the rest, so the page cost is
        O(limit) regardless of how many prose elements the source holds and no
        ORDER BY sort is materialized.  Rows carry id / source_id /
        element_type / location_label / text / created_at / asset_id.

        For ``element_type == "table"``, rows whose ``location_label`` ends
        in " part N" (N>=2) — later segments of an overlong table split by
        ``parsers.py::_split_table_into_elements`` — are excluded so
        enumeration returns one row per logical table, not one per physical
        segment.  This still costs a heap fetch of ``location_label`` per
        candidate (not a covering index scan) but never touches ``metadata``,
        which is where the same column's JSONB/TOAST cost would otherwise
        land.

        ``asset_id`` is projected out of ``metadata`` IN SQL, never by
        selecting the column and picking a key in Python: a table element's
        metadata holds its full rendered HTML, so selecting it would move
        megabytes across a page of tables to read one short id.  The row is
        visited either way; what the projection saves is transfer and memory.
        """
        ...
    def source_display_rows(
        self, db: object, source_ids: Sequence[str]
    ) -> list[Any]:
        """``id / notebook_id / title / file_name / is_paper / paper_title``
        for the given sources, on the CALLER's connection.

        ``notebook_id`` rides along because an explicitly requested source has
        to be proven in-scope, and doing that here is one primary-key read
        instead of re-listing every notebook's sources to look for the id.

        A bounded primary-key lookup (plus the 1:1 ``source_paper_meta``
        outer join) used to label enumerated items.  The narrow twin of
        ``source_listing_rows``, which adds summary/doc_type; a per-element
        walk needs neither, and one label window covers up to 256 sources —
        carrying a summary for each of them would move a page of prose to
        render a page of titles.
        """
        ...
    def source_listing_rows(
        self, db: object, source_ids: Sequence[str]
    ) -> list[Any]:
        """``id / notebook_id / title / file_name / summary / doc_type /
        source_type / is_paper / paper_title`` for the given sources, on the
        CALLER's connection.

        The projection the SOURCE-CARD shape needs: the sources collection
        (design doc §6.2) lists a document by display title, document type and
        its already-stored summary, and ``source_metadata`` — which wants the
        identical columns — is implemented on top of this method so the two can
        never drift into two spellings of one projection.  The difference
        between them is only the connection: this one runs on the caller's, so
        an enumeration keeps its whole walk on a single connection.

        Bounded primary-key lookup plus the 1:1 ``source_paper_meta`` outer
        join, batched by the adapter.  Callers page it (one window per
        enumeration page); it must never be handed a whole library's ids just
        because it can batch them.
        """
        ...
    def source_from_row(self, db: object, row: object, *, paper_meta: object = SOURCE_PAPER_META_UNSET) -> SourceSummary: ...
    def sources_from_rows(self, db: object, rows: list[object]) -> list[SourceSummary]: ...
    def extraction_warning(self, db: object, source_id: str) -> str | None: ...
    def meta_sources(self, notebook_id: str, pending_source_id: str = "") -> list[dict]: ...
    def get_paper_meta(self, source_id: str, notebook_id: str) -> dict | None: ...
    def sources_missing_paper_meta(self, notebook_id: str, include_existing: bool = False) -> list[str]: ...
    def paper_meta_for_sources(self, db: object, source_ids: Sequence[str], *, notebook_id: str) -> dict[str, dict]:
        """Paper metadata (``source_paper_meta`` + authors) for the given sources on the
        CALLER's connection, narrowed to rows whose own ``notebook_id`` is
        ``notebook_id`` (a legacy cross-notebook child row is not this source's
        metadata). Sources without a row are absent."""
        ...
    def paper_cards_for_sources(self, db: object, source_ids: Sequence[str], *, notebook_id: str) -> dict[str, dict]:
        """Paper-card cache rows (``source_paper_cards``) for the given sources, one
        query per ``IN_CHUNK`` batch on the CALLER's connection, narrowed to
        ``notebook_id`` (the notebook those sources live in) like
        ``paper_meta_for_sources``. Validity (basis / card version / still a paper)
        is the caller's judgement; this only reads rows."""
        ...
    def upsert_paper_card(self, source_id: str, notebook_id: str, *, basis: str, card_version: int, status: str, card: dict, raw_json: dict, model: str) -> bool:
        """Write one paper card; returns whether a row was written. Lock order of
        ``upsert_paper_meta`` (notebook, then source ``FOR KEY SHARE``, ownership
        checked; ``KeyError`` when the source is gone). Conditional: a ``failed``
        write never overwrites a ``ready`` row of the same basis and card version;
        ``attempts`` is incremented in SQL on ``failed`` and reset on ``ready``."""
        ...
    def source_card_basis(self, source_id: str) -> str:
        """The paper card ``basis`` of one source: its element-generation witness
        (``MAX(source_elements.created_at)``; ``""`` without elements). PostgreSQL
        renders it as a UTC ISO string (independent of the session time zone);
        SQLite returns the raw text, verbatim the ``CatalogStore.source_element_generation``
        token. Bases are only compared within one backend. Callers must compute a
        card's basis with this method or ``source_card_bases`` (never
        ``CatalogStore.source_element_generation``) and must pass ``upsert_paper_card``
        the very witness value that guarded their sampling."""
        ...
    def source_card_bases(self, db: object, source_ids: Sequence[str]) -> dict[str, str]:
        """Batched ``source_card_basis`` on the CALLER's connection: one
        ``GROUP BY source_id`` per batch (PostgreSQL <= 1024 ids, SQLite <= 900).
        A source without elements is absent from the result (treat as ``""``)."""
        ...
    def visible_document_count(self, notebook_id: str) -> int: ...
    def find_sources_metadata_rows(
        self,
        db: object,
        notebook_id: str,
        *,
        terms: Sequence[str] = (),
        year_from: int | None = None,
        year_to: int | None = None,
        venue: str = "",
        author: str = "",
        kind: str = "papers",
        allowed_source_ids: Sequence[str] | None = None,
        with_titles: bool = False,
    ) -> dict:
        """``find_sources``' metadata leg over ONE library, on the caller's
        connection.  ``rows``: one light dict per USER-VISIBLE source
        (``list_sources_page``'s predicate) that passes ``kind``
        (``"papers"``: ``is_paper=1`` plus eligible sources without a
        paper-meta row; ``"all"``), the year range, the venue / author
        substrings and, when given, ``allowed_source_ids`` -- ``source_id,
        notebook_id, pub_year, pending`` (eligible for paper meta, none
        extracted yet), ``sort_title`` with ``with_titles``, and ``matches``:
        ``{field: word_boundary}`` for the ``terms`` (fields of
        ``source_find_terms.FIND_SOURCES_FIELDS``; the file name counts as
        ``title``; keywords one element at a time).  Counts: ``scope_total``
        (visible ∧ allowed, before the filters), ``visible_total`` and
        ``meta_pending_excluded`` (eligible meta-less sources a year / venue /
        author filter excluded) and ``meta_state`` (``count|latest
        updated_at`` of the scope's paper-meta rows).  Matching is ``lower(col) LIKE`` with
        ``%``/``_`` escaped, re-checked in Python with SQL's ASCII-only fold."""
        ...


@runtime_checkable
class ChunkStorePort(Protocol):
    def question_index_chunk_page(
        self,
        notebook_id: str,
        *,
        after_id: str,
        limit: int,
        include_existing: bool,
    ) -> list[dict[str, Any]]: ...
    def replace_chunk_questions(
        self,
        chunk_id: str,
        notebook_id: str,
        source_id: str,
        rows: Sequence[tuple[str, str, Any]],
        *,
        created_at: str,
    ) -> None: ...
    # A notebook import clears the question-index mark of the chunks whose
    # stored questions it could not keep (``notebook_transfer.import_``).
    def clear_question_index_marks(self, notebook_id: str, chunk_ids: Sequence[str]) -> int: ...
    def question_index_rows(
        self,
        notebook_id: str,
        *,
        actor_id: str,
        allowed_source_ids: Sequence[str] | None,
        limit: int,
    ) -> list[dict[str, Any]]: ...
    def question_index_stats(self, notebook_id: str) -> dict[str, int]: ...
    @staticmethod
    def language_probe_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def retrieval_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def ids_for_sources(
        db: object,
        notebook_id: str,
        source_ids: Sequence[str],
        *,
        presence_only: bool = False,
    ) -> list[Any]: ...
    @staticmethod
    def hydrate_rows(db: object, chunk_ids: Sequence[str]) -> list[Any]: ...
    @staticmethod
    # ``allowed_source_ids`` (PR-E2, E2-3 implements): ``None`` = unrestricted,
    # byte-identical; otherwise a per-library mapping, library id -> its allowed
    # source ids, or ``None`` = no ceiling for that library; an empty collection
    # rejects that library's chunks.
    def graph_hydrate_rows(db: object, chunk_ids: Sequence[str], *, allowed_source_ids: Mapping[str, Iterable[str] | None] | None = None) -> list[Any]: ...
    @staticmethod
    def retrieval_contribution_rows(
        db: object,
        notebook_id: str,
        chunk_ids: Sequence[str],
        *,
        actor_id: str,
        source_mode: str | None,
        source_ids: Sequence[str],
    ) -> list[Any]: ...
    @staticmethod
    def id_element_rows(
        db: object, notebook_id: str, page_rows: int | None = None
    ) -> Iterable[Any]:
        """Whole-notebook ``(id, element_ids)`` rows in chunk insertion order.

        LAZY on PostgreSQL (a keyset-paged generator), a materialized list on
        SQLite. Consume it exactly once, by iteration, INSIDE the connection
        scope that produced it: ``len()``, indexing, a second pass, or any use
        after ``db`` is closed is a backend-dependent bug that the SQLite
        suites cannot catch.

        ``page_rows`` (batch-3 W4, codex #676) is the PostgreSQL keyset page
        size (``settings.graph_fetch_page_rows``, ``None`` resolves the
        module default at call time); SQLite accepts and ignores it, since
        that backend never paged this read."""
        ...
    @staticmethod
    def chunks_for_element_ids(
        db: object, notebook_id: str, element_ids: Sequence[str], *,
        navigation_source_id: str | None = None,
    ) -> list[Any]: ...
    @staticmethod
    def rows_by_ids(db: object, chunk_ids: Sequence[str]) -> list[Any]: ...
    @staticmethod
    def id_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def knowhow_chunk_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def knowhow_bridge_version_row(db: object, notebook_id: str) -> Any: ...
    @staticmethod
    def chunks_by_section(db: object, notebook_id: str, source_id: str, section_path: str, limit: int) -> list[Any]: ...
    # The section outline's bounded read: ``(id, section_path, navigation,
    # source_chunked_at)`` in document order, at most ``max_scan`` rows, plus
    # whether the source has more (``truncated``). Never reads the text.
    @staticmethod
    def source_outline_rows(db: object, notebook_id: str, source_id: str, max_scan: int) -> tuple[list[Any], bool]: ...


@runtime_checkable
class EmbeddingStorePort(Protocol):
    def bind_write(self, write: Callable) -> None: ...
    @staticmethod
    def version_row(db: object, notebook_id: str, table: str) -> Any: ...
    @staticmethod
    def vector_rows(db: object, notebook_id: str, table: str, id_col: str) -> list[Any]: ...
    @staticmethod
    def vector_rows_for_ids(db: object, notebook_id: str, table: str, id_col: str, ids: Sequence[str]) -> list[Any]: ...
    @staticmethod
    # ``with_source_id`` (PR-E2, for E2-2's Memory relation cache): also return
    # each relation's ``source_id``; ``False`` = the historical statement.
    def relation_delta_rows(db: object, notebook_id: str, source_ids: Sequence[str], *, with_source_id: bool = False) -> list[Any]: ...
    @staticmethod
    def knowledge_delta_rows(db: object, notebook_id: str, source_ids: Sequence[str]) -> list[Any]: ...
    @staticmethod
    def chunk_delta_rows(db: object, notebook_id: str, source_ids: Sequence[str]) -> list[Any]: ...
    @staticmethod
    def rows_by_ids(db: object, table: str, id_col: str, ids: Sequence[str]) -> list[Any]: ...


@runtime_checkable
class KnowledgeStorePort(Protocol):
    relink_work: RelinkWorkStorePort
    # ``viewer_id`` (M1, E4-4) on the KG read side below, one meaning
    # everywhere (``memory_sql.memory_viewer_filter``): ``None`` = every row;
    # ``""`` = no Memory-derived row at all (the ``memory:read`` channel is
    # closed); a user id = no row derived from ANOTHER member's Memory.
    # For ROW readers ``None`` keeps the statement text unchanged; for the
    # COUNT readers (``type_counts``, ``count_active_objects``, the query
    # store's ``knowledge_type_count_rows``) ``None`` gives unchanged results
    # with zero live reads (both cached halves summed).  ``own_memory_only``
    # (needs a ``viewer_id``) reads just the viewer's own Memory-derived rows —
    # the overlay over the viewer-independent viz artifact.
    @staticmethod
    def lock_schema_registry(db: object) -> None: ...
    @staticmethod
    def schema_rows(db: object) -> list[Any]: ...
    @staticmethod
    def schema_row(db: object, object_type: str) -> Any | None: ...
    @staticmethod
    def notebook_schema_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def notebook_schema_row(
        db: object, notebook_id: str, object_type: str
    ) -> Any | None: ...
    @staticmethod
    def insert_notebook_schema(db: object, **values: Any) -> None: ...
    @staticmethod
    def update_notebook_schema_columns(
        db: object, notebook_id: str, object_type: str,
        updates: List[str], values: List[object],
    ) -> None: ...
    @staticmethod
    def delete_notebook_schema_row(
        db: object, notebook_id: str, object_type: str
    ) -> None: ...
    @staticmethod
    def notebook_schema_has_objects(
        db: object, notebook_id: str, object_type: str
    ) -> bool: ...
    @staticmethod
    def legacy_typed_table_ids(
        connection: object, object_types: Sequence[str], id_prefix: str
    ) -> list[str]: ...
    @staticmethod
    def active_object_count(db: object, notebook_id: str) -> int: ...
    @staticmethod
    def count_active_objects(db: object, notebook_id: str, *, viewer_id: str | None = None) -> int: ...
    @staticmethod
    def concept_embedding_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def delete_notebook_graph_rows(db: object, notebook_id: str, now: str) -> dict[str, int]: ...
    @staticmethod
    def clear_source_index_backfilled(db: object, notebook_id: str) -> None:
        """T-5a(codex #663 R16 P1):撤销反向索引完备性证书——排水首页同
        事务调用;成功终局后按排水前快照回授。中断的排水不再留下
        「已认证却不完整」的反向索引。"""
        ...
    @staticmethod
    def begin_graph_reset_isolation(db: object) -> None:
        """batch-3-W1 T-5a(codex #663 R12 P1):终局事务的第一条语句——
        PG 上钉 REPEATABLE READ 快照(事务内探针从此原子界定其后所有
        DELETE 的可见集;40001 冲突由调用方按重试轮处理),SQLite 空操作
        (全局写锁本就原子)。"""
        ...
    @staticmethod
    def graph_drain_backlog(
        db: object, notebook_id: str, threshold: int, start: int = 0,
        *, scope: str = "drain",
    ) -> "tuple[str, int] | None":
        """batch-3-W1 T-5a：``delete_notebook_kg`` 预排水的探针——从登记表
        下标 ``start`` 起,返回第一张匹配行数仍超过 ``threshold`` 的
        ``(表名, 下标)``,余下全部 ≤threshold 时返回 ``None``(= 终局单事务
        已经有界,可以停止排水)。只读点探(LIMIT 1 OFFSET threshold),小图
        路径零写事务;``start`` 游标依托登记表严格向前的收敛性(评审 F4)。
        ``scope``(K1):``"drain"`` 探全部步(排水与终局事务内上限复验);
        ``"settle"`` 终局提交后的阈值 0 幸存者复验,跳过冲突候选与合并预审
        进度两步(它们有删除围栏挡不住的写者);``"sweep"`` 只探这两步(复验
        之后的清扫)。合并预审进度每库至多一行,阈值 ≥1 的探针不探它。"""
        ...
    @staticmethod
    def drain_notebook_graph_rows_page(
        db: object, notebook_id: str, step: int, limit: int
    ) -> dict[str, int]:
        """batch-3-W1 T-5a：按该表在排水登记表里的谓词删除一页(§1.5 形一
        rowid / 形二 ctid),事务归调用方所有——每页一个 ``write()``,且同事务
        必须经 ``mark_unified_kg_dirty_in_tx`` 闸口 bump
        ``kg_mutation_seq``(census 纪律与单一闸口红线)。返回本页按表计的
        删除行数(空 dict = 本步已无匹配)。``step`` 是排水登记表下标(表名
        会在预排水步与镜像步之间重复,名字不再唯一)。``knowledge_objects`` 页按
        ``_delete_object_id_batch`` 同形连带同事务清掉本页对象的
        embeddings/簇成员/kos 行(评审 F3:任何提交都不暴露对象已消失的
        簇行)。"""
        ...
    @staticmethod
    def embedding_rows_for_objects(db: object, notebook_id: str, object_ids: object) -> list[Any]: ...
    @staticmethod
    def fts_search(db: object, notebook_id: str, q: str, k: int = 30, *, viewer_id: str | None = None) -> list[dict]: ...
    @staticmethod
    def incremental_object_rows(db: object, notebook_id: str, source_id: str, object_type: str, *, exclude_source: bool = False, exclude_memory_derived: bool = False) -> list[Any]: ...
    @staticmethod
    def insert_kg_fts_rows(connection: object, rows: object) -> None: ...
    @staticmethod
    def insert_object_chunk(connection: object, rows: object) -> None: ...
    @staticmethod
    def insert_object_source_rows(connection: object, rows: object) -> None: ...
    @staticmethod
    def prune_cluster_rows_for_source(
        connection: object, notebook_id: str, source_id: str,
        keep_object_ids: object = (),
    ) -> int: ...
    @staticmethod
    def validate_source_fact_publish(
        connection: object, notebook_id: str, source_id: str,
        source_generation: str, element_ids: Sequence[str]
    ) -> None: ...
    @staticmethod
    def validate_stage_source_elements(
        connection: object, notebook_id: str, source_id: str,
        element_ids: Sequence[str]
    ) -> None: ...
    @staticmethod
    def insert_source_fact_rows(
        connection: object,
        rows: object,
        element_rows: object,
        *,
        projection_origin: str = "live",
    ) -> None: ...
    @staticmethod
    def insert_relation_chunk(connection: object, rows: object) -> None: ...
    @staticmethod
    def completion_validate_scope(
        connection: object, notebook_id: str, source_id: str, run_id: str,
        object_ids: Sequence[str], element_ids: Sequence[str]
    ) -> bool: ...
    @staticmethod
    def completion_existing_keys(
        connection: object, notebook_id: str, object_ids: Sequence[str]
    ) -> set[tuple[str, str, str]]: ...
    @staticmethod
    def completion_page(
        connection: object, notebook_id: str, source_id: str, run_id: str,
        mode: str, schema_version: int, reasoning_edge_types: Sequence[str],
        edge_contract_rows: Sequence[tuple[str, str, str]],
        known_edge_types: Sequence[str], core_node_types: Sequence[str],
        limit: int, now: str
    ) -> dict: ...
    @staticmethod
    def completion_candidate_rows(
        connection: object, notebook_id: str, source_id: str,
        object_ids: Sequence[str]
    ) -> list[Any]: ...
    @staticmethod
    def completion_element_rows(
        connection: object, source_id: str, element_ids: Sequence[str]
    ) -> list[Any]: ...
    @staticmethod
    def completion_pending_states(
        connection: object, after_source_id: str, after_mode: str, limit: int
    ) -> list[Any]: ...
    @staticmethod
    def completion_mark_state_stale(
        connection: object, notebook_id: str, source_id: str,
        run_id: str, mode: str, now: str
    ) -> bool: ...
    @staticmethod
    def completion_transition_mode_state(
        connection: object, notebook_id: str, source_id: str, run_id: str,
        old_mode: str, new_mode: str, schema_version: int, now: str
    ) -> bool: ...
    @staticmethod
    def completion_advance_state(
        connection: object, notebook_id: str, source_id: str, run_id: str,
        mode: str, schema_version: int, expected_cursor: str,
        next_cursor: str, status: str, now: str
    ) -> bool: ...
    @staticmethod
    def insert_completion_relations(connection: object, rows: object) -> int: ...
    @staticmethod
    def neighbor_relation_rows(db: object, notebook_id: str, object_ids: object, *, viewer_id: str | None = None) -> list[Any]: ...
    @staticmethod
    def knowledge_object_page_rows(
        db: object,
        notebook_id: str,
        object_type: str,
        after: tuple[object, str] | None,
        limit: int,
        *,
        allowed_source_ids: Sequence[str] | None = None,
    ) -> list[Any]:
        """One keyset page of one notebook's knowledge objects of ONE type,
        ordered by ``(created_at, id)`` ascending and bounded by ``limit``.

        RAW rows: this page carries NO usability predicate, and every row it
        returns carries its ``status`` so the caller can apply one.  That is
        deliberate.  ``idx_knowledge_objects_nb_type_created``
        (notebook_id, object_type, created_at, id) does not contain ``status``,
        so a status predicate in this query would be a residual filter over an
        unbounded number of visited index entries — on a notebook whose history
        is mostly deprecated objects, "one page" would stop being O(limit) and
        the engine would walk as far as it had to.  Keeping the query purely
        keyset-ordered makes the cost exactly ``limit`` rows, and the caller
        (``app.services.collection_enumeration``) filters with the SAME
        ``USABLE_STATUSES`` object the counting path uses, over-scans within an
        explicit ceiling, and reports an honest partial when that ceiling
        fires.  The predicate therefore still has exactly one definition; only
        the layer that evaluates it moved.

        The private-Memory exclusion travels the same road and for the same
        reason: ``source_id`` rides on every row, and the caller drops the
        objects whose source is in ``memory_source_ids`` inside that same
        ceiling.  A ``NOT EXISTS`` against ``sources`` here would be a second
        unindexed residual with the identical unbounded-skip hazard.

        The per-run source ceiling is the exception, and it lives IN the
        query: ``allowed_source_ids`` (``None`` = no ceiling, byte-identical
        statement; empty = deny all, ``[]`` without a query) keeps only
        objects with at least one EVIDENCE item from a listed source, below
        the ``LIMIT``.  A ceiling routinely excludes most of a library, so
        filtering it after the ``LIMIT`` would starve every page; the keyset
        ordering and cursor are unchanged.  ``count_knowledge``'s
        ``supported_by_source_ids`` applies the identical predicate.

        ⚠ Cost under a ceiling: the database scans the type's keyset until
        ``limit`` SUPPORTED rows are found or the type is exhausted, one
        indexed support probe per row it passes over.  That work is linear
        and NOT bounded by the executor's ``raw_scan_limit``, which counts
        returned rows only: measured ~1.6–2.2 µs per scanned row on
        PostgreSQL (~2.4 µs on SQLite), so a 150k-object type with nothing
        inside the ceiling costs ~240–325 ms for one (empty) page.  A whole
        walk is still a single pass over the type — the cursor advances to the
        last returned row and a short page ends it.

        ``after`` is the opaque ``(created_at, id)`` pair of the last consumed
        row (see ``element_page_rows``).  Rows carry id / object_type /
        source_id / payload / evidence / status / created_at.
        """
        ...
    @staticmethod
    def notebook_tier_row(db: object, notebook_id: str) -> Any: ...
    @staticmethod
    def object_meta_rows_for_notebook(db: object, notebook_id: str, object_ids: object, *, viewer_id: str | None = None) -> list[Any]: ...
    @staticmethod
    def relink_object_rows_for_source(
        db: object, notebook_id: str, source_id: str = "",
        *, source_ids: Sequence[str] | None = None, with_citing: bool = False,
    ) -> list[Any]: ...
    @staticmethod
    def relink_relation_rows_for_objects(
        db: object, notebook_id: str, object_ids: object
    ) -> list[Any]: ...
    @staticmethod
    def relink_node_rows_for_source(
        db: object, notebook_id: str, source_id: str,
    ) -> list[dict]:
        """Insertion-ordered id/object_type/name/element_ids (a set) projection."""
        ...
    @staticmethod
    def relink_source_is_live(
        db: object, notebook_id: str, source_id: str
    ) -> bool: ...
    @staticmethod
    def source_build_state_page(
        db: object,
        notebook_id: str,
        after_created_at: object | None,
        after_id: str,
        limit: int,
    ) -> list[Any]: ...
    @staticmethod
    def unified_graph_rows(db: object, notebook_id: str, *, viewer_id: str | None = None, own_memory_only: bool = False) -> object: ...
    @staticmethod
    def source_ids_from_evidence(evidence_json: str | list | None) -> set: ...
    @staticmethod
    def delete_object_sources(connection: object, object_ids: Sequence[str]) -> None: ...
    def has_kg(self, notebook_id: str) -> bool: ...
    def finish_extraction(self, run_id: str, status: str, message: str) -> None: ...
    # ``owner_notebook_id`` (PR-E2 E2-4, ledger B-11): only elements of sources
    # owned by that (live) notebook are read; entries pointing elsewhere keep
    # their stored ``quoted_span`` / ``source_title``.  ``None`` = unchanged.
    def _element_texts(self, db: object, element_ids: object, *, with_ordinal: bool = False, owner_notebook_id: str | None = None) -> object: ...
    def _enrich_evidence(self, db: object, evidence: object, *, owner_notebook_id: str | None = None, sources_only: bool = False) -> object: ...
    # ``allowed_source_ids``: None → values unchanged (plus the additive
    # ``definition_basis`` / ``definition_source_id`` / ``definition_element_id``);
    # a sequence (empty = deny all) → no text from a source outside it reaches
    # any field (see the PostgreSQL store's docstring).
    def node_context(self, notebook_id: object, object_id: object, *, check_access: bool = True, allowed_source_ids: Sequence[str] | None = None, name_only: bool = False) -> object: ...
    # ``supported_by_source_ids``: None → unrestricted (byte-identical SQL);
    # a sequence (empty = 0) → only objects with an evidence item from a listed
    # source — ``knowledge_object_page_rows(allowed_source_ids=...)``'s own
    # predicate.  ``excluding_owner_source_ids``: objects whose OWNER column
    # ``knowledge_objects.source_id`` is listed are not counted (the executor's
    # private-Memory row drop, in SQL).  See the PostgreSQL store's docstring.
    @staticmethod
    def count_knowledge(
        db: object,
        notebook_id: str,
        object_type: str,
        statuses: object,
        *,
        supported_by_source_ids: Sequence[str] | None = None,
        excluding_owner_source_ids: Sequence[str] = (),
    ) -> int: ...
    @classmethod
    def replace_object_sources(cls, connection: object, object_id: str, notebook_id: str, evidence_json: str | None) -> None: ...
    @staticmethod
    def source_index_backfilled(db: object, notebook_id: str) -> bool: ...
    def mark_source_index_backfilled(self, db: object, notebook_id: str) -> None: ...
    @staticmethod
    def chunk_elements_indexed(db: object, notebook_id: str) -> bool: ...
    def mark_chunk_elements_indexed(self, db: object, notebook_id: str) -> None: ...
    def clear_source_graph_state(self, db: object, source_id: str, notebook_id: str) -> None: ...
    def clear_source_extraction_state(self, db: object, source_id: str, notebook_id: str, *, clear_embeddings: bool) -> None: ...
    def retrieval_objects_compat(self, db: object, notebook_id: str, object_type: str, statuses: object, id_filter: object) -> list[dict]: ...
    @staticmethod
    def duplicate_seed_rows(
        db: object, notebook_id: str, object_type: str
    ) -> list[dict[str, Any]]:
        """R3 T-B1 (KG-3) dedup pass 1 -- the thin BLOCKING projection
        ``find_duplicates`` needs to build ``by_seed``, in place of shipping
        every object's full ``payload``+``evidence`` for the type
        (``retrieval_objects``) when most objects land in a singleton block
        and are never looked at again.

        ``status != 'deprecated'`` is pushed down (the old code fetched every
        status and filtered in Python): no LIMIT sits above this predicate,
        so the total row count visited is unchanged -- only the per-row
        transfer/construction cost for excluded rows is removed.

        Rows for ``object_type in {'concept','claim','formula'}`` carry a raw
        ``name`` column (``payload->>'name'`` / ``json_extract(payload,
        '$.name')`` -- dialect-native type, NOT yet coerced to text) because
        the seed function and the acronym alias map only ever read
        ``payload["name"]``. ``object_type == 'procedure'`` carries the FULL
        ``payload`` instead, under the ``payload`` key -- ``seed_procedure``
        also needs ``payload["steps"]``'s signature, which has no scalar SQL
        projection. Ordered ``created_at ASC, id ASC``, identical to
        ``retrieval_objects``'s no-id-filter branch: ``find_duplicates``'s
        ``by_seed`` insertion order, each block's member order, and the
        final stable sort's tie-break all derive from this order.
        """
        ...
    @staticmethod
    def duplicate_member_rows(
        db: object, notebook_id: str, object_ids: Sequence[str], *, batch_size: int = 900
    ) -> list[dict[str, Any]]:
        """R3 T-B1 (KG-3) dedup pass 2 -- the FULL ``payload`` backfill for
        the members of blocks ``duplicate_seed_rows`` grouped to >=2 members
        (singleton blocks -- the majority of a notebook's objects -- never
        reach this read).

        ``evidence`` is deliberately NOT selected: the only reader,
        ``KnowledgeGovernanceService._knowledge_similarity``, is called with
        ``element_vectors={}`` from ``find_duplicates``, which makes its
        evidence-vector branch unreachable dead code (design review B5a) --
        the caller fills ``"evidence": []`` in Python instead of shipping the
        column.

        Return order is UNSPECIFIED -- callers needing pass-1 order (this
        method's only consumer does) must re-key the result by ``id`` and
        re-apply pass 1's order themselves; batching this by ``object_ids``
        chunks would scramble a single global order anyway.
        """
        ...


@runtime_checkable
class EvidenceKnowledgeContextPort(Protocol):
    def cluster_map(self, notebook_id: str) -> dict[str, str]: ...
    # 有界化(B2 热点整改批 1):knowledge_context 的 canonical 折叠只需要
    # 本次装配命中的这一小撮 id,不需要整表 cluster_map()。member→canonical,
    # 缺席的 member(非簇成员)不进返回 dict——调用方按
    # ``fold.get(object_id, object_id)`` 回退原 id,与 cluster_map() 整表
    # dict 的同一回退语义逐字等价(两者查的是同一张表,只是谓词范围不同)。
    def cluster_fold(
        self, notebook_id: str, object_ids: Sequence[str]
    ) -> dict[str, str]: ...
    def node_context(self, notebook_id: str, object_id: str, *, allowed_source_ids: Sequence[str] | None = None, name_only: bool = False) -> dict[str, Any]: ...
    # ``with_source_ids`` (PR-E2 E2-4, ledger B-6): the notebooks whose rows
    # carry ``source_id`` (one row per edge and source, no id list bound)
    # because a source ceiling covers them; the caller judges those rows.
    # Other notebooks, and ``None``, read as before.
    def in_network_relations(
        self, participant_ids: Sequence[str], object_ids: Sequence[str], *,
        with_source_ids: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]: ...
    # 保留:唯一生产调用方已改用下面的批量 relation_support_counts(有界化
    # B1 热点整改批 1)。逐条调用每次都要整表冷缓存 edge_support_map(8.35M
    # 行~3.6GB)+ cluster_map(整表);批量版按 triples 定点查询。不删是因为
    # 语义仍然是唯一真源(批量实现按它的 docstring 差分钉住),且仍有测试
    # 双态实现着它。
    # 测试观察点:逐条支撑数的语义真源,批量 relation_support_counts 按它做差分
    def relation_support_count(
        self, notebook_id: str, source_id: str, edge_type: str, target_id: str
    ) -> int: ...
    def relation_support_counts(
        self, notebook_id: str, triples: Sequence[tuple[str, str, str]]
    ) -> dict[tuple[str, str, str], int]: ...


class RetrievalKnowledgeStorePort(KnowledgeStorePort, Protocol):
    # Capability declaration, not dialect branching: the service asks the bound
    # adapter whether the KNN access-path hint can ever do anything, and skips
    # the sizing verdict (a version query per probe, five scale aggregates on a
    # cold cache) when it cannot.  SQLite declares False; PostgreSQL True.
    lexical_knn_capable: bool
    lexical_budget_capable: bool
    def fts_search(self, db: object, notebook_id: str, q: str, k: int = 30, *, allowed_source_ids: Sequence[str] | None = None, corpus_langs: Sequence[str] | None = None, allow_knn: bool = False, authoritative_source_filter: bool = False, knn_max_term_chars: int | None = None, routing_stats: dict[str, int | float] | None = None, viewer_id: str | None = None, time_budget_seconds: float | None = None) -> list[dict[str, Any]]: ...
    def chunk_fts_search(self, db: object, notebook_id: str, q: str, k: int = 30, *, allowed_source_ids: Sequence[str] | None = None, corpus_langs: Sequence[str] | None = None) -> list[dict[str, Any]]: ...
    # ``allowed_source_ids`` (PR-E2 E2-4, ledger B-9): ``None`` = unrestricted,
    # byte-identical; empty = []; otherwise only chunks of those sources,
    # filtered below the probe's LIMIT.
    def chunk_exact_search(self, db: object, notebook_id: str, needle: str, k: int = 50, *, allowed_source_ids: Sequence[str] | None = None) -> list[dict[str, Any]]: ...
    def retrieval_objects(self, db: object, notebook_id: str,
                          object_type: str, statuses: Iterable[str] | None,
                          id_filter: Iterable[str] | None, *,
                          batch_size: int = 900) -> list[dict[str, Any]]: ...
    def any_mounted_has_kg_on(self, db: object, notebook_id: str, *, viewer_id: str | None) -> bool: ...
    def object_version_row(self, db: object, notebook_id: str) -> Any: ...
    def relation_context_rows(self, db: object, notebook_id: str, relation_ids: Sequence[str] | None = None, *, batch_size: int = 900) -> list[Any]: ...
    def relation_id_rows_for_objects(self, db: object, notebook_id: str, object_ids: Sequence[str], limit: int, *, batch_size: int = 900) -> list[Any]: ...
    def relation_exists(self, db: object, notebook_id: str) -> bool: ...
    def relation_endpoint_rows(self, db: object, notebook_id: str) -> list[Any]: ...
    def relation_connected_object_ids(self, db: object, notebook_id: str, object_ids: Sequence[str]) -> list[Any]: ...
    def neighbor_ids(self, db: object, notebook_id: str, object_id: str, *, endpoint: str, edge_type: str | None = None, limit: int | None = None, usable_statuses: Sequence[str] | None = None) -> list[Any]: ...
    def usable_object_rows_on(self, db: object, object_ids: Sequence[str], statuses: Sequence[str], *, batch_size: int = 500) -> list[Any]: ...
    def graph_object_rows(self, db: object, notebook_id: str, statuses: Sequence[str]) -> list[Any]: ...
    def graph_relation_rows(self, db: object, notebook_id: str, *, include_id_evidence: bool = True) -> list[Any]: ...
    def object_evidence_rows(self, db: object, object_ids: Sequence[str], *, with_evidence: bool = True) -> list[Any]: ...
    def notebook_object_evidence_rows(self, db: object, notebook_id: str) -> list[Any]:
        """Whole-notebook ``(id, evidence)`` rows for the ONLINE retrieval
        path — one unordered whole-table read, returning a LIST on both
        backends. Kept separate from the paged entry point below so the
        offline build's memory diet can never add an ``ORDER BY`` to this hot
        read (measured +31% when it did)."""
        ...
    def notebook_object_evidence_rows_paged(self, db: object, notebook_id: str, page_rows: int | None = None) -> Iterable[Any]:
        """The same rows, bounded, for the OFFLINE build's gather only.

        LAZY on PostgreSQL (an ``id``-keyset paged generator), the same
        materialized list as above on SQLite. Consume it exactly once, by
        iteration, INSIDE the connection scope that produced it: ``len()``,
        indexing, a second pass, or any use after ``db`` is closed is a
        backend-dependent bug the SQLite suites cannot catch. Row ORDER is
        backend- and mode-dependent; both feed the same order-insensitive
        ``{object_id: set(chunk_id)}`` map."""
        ...
    def follow_start_row(self, db: object, object_id: str, active_notebook_id: str, statuses: Sequence[str], participant_ids: Sequence[str] | None = None, *, viewer_id: str | None) -> Any: ...
    def follow_endpoint_rows(self, db: object, notebook_id: str, object_id: str, endpoint: str, limit: int) -> list[Any]: ...
    # ``notebook_id`` (PR-E2 E2-4, ledger N-4): only relation rows of that
    # notebook.  The source title is always read from the relation's own
    # notebook only.
    def follow_relation_evidence_rows(self, db: object, relation_ids: Sequence[str], *, notebook_id: str | None = None) -> list[Any]: ...
    def follow_object_rows(self, db: object, notebook_id: str, object_ids: Sequence[str], statuses: Sequence[str]) -> list[Any]: ...
    # ``with_source_ids`` (PR-E2 E2-4, ledger B-6): ``False`` = unchanged;
    # ``True`` = also project ``r.source_id`` (one row per edge and source,
    # ordered by it last); no source list is bound.
    def in_network_relation_rows(self, db: object, notebook_id: str, object_ids: Sequence[str], *, with_source_ids: bool = False) -> list[Any]: ...


@runtime_checkable
class UnifiedKgStorePort(Protocol):
    @staticmethod
    def concept_rank_visible_source_ids(db: object, notebook_id: str) -> List[str]: ...
    @staticmethod
    def concept_rank_representatives(
        db: object, notebook_id: str, canonical_ids: Sequence[str],
    ) -> Dict[str, str]: ...
    @staticmethod
    def concept_rank_header(
        db: object, notebook_id: str,
    ) -> Optional[tuple[int, int]]: ...
    @staticmethod
    def concept_rank_precomputed_rows(db: object, notebook_id: str) -> List[dict]: ...
    # concept_rank_full_rows 是禁止整库在线 GROUP BY 的唯一例外：仅当服务层
    # 把整库可用 concept 数门控到 KG_RANK_ONLINE_MAX_OBJECTS（5 万）以内才调用。
    # 设计 §4.1/§16：5 万对象 PG 17–32 ms；不得把它当作任意规模的在线读。
    @staticmethod
    def concept_rank_full_rows(
        db: object, notebook_id: str, *, ceiling: Optional[frozenset],
    ) -> List[tuple[str, int, int]]: ...
    @staticmethod
    def concept_rank_candidate_canonicals(
        db: object, notebook_id: str, object_ids: Sequence[str],
    ) -> Dict[str, str]: ...
    @staticmethod
    def concept_rank_member_counts(
        db: object, notebook_id: str, canonical_ids: Sequence[str],
    ) -> Dict[str, int]: ...
    @staticmethod
    def concept_recount_rows(
        db: object, notebook_id: str, canonical_ids: Sequence[str], *,
        ceiling: Optional[frozenset],
    ) -> List[tuple[str, int, int]]: ...
    @staticmethod
    def concept_rank_names(
        db: object, notebook_id: str, canonical_ids: Sequence[str], *,
        ceiling: Optional[frozenset], scan: int,
    ) -> Dict[str, str]: ...
    @staticmethod
    def concept_rank_citation_rows(
        db: object, notebook_id: str, canonical_ids: Sequence[str], *,
        ceiling: Optional[frozenset], scan: int,
    ) -> List[tuple[str, str, str, object]]: ...
    @staticmethod
    def canonical_relation_seed_rows(db: object, notebook_id: str) -> object: ...
    @staticmethod
    def canonical_relations_count(db: object, notebook_id: str) -> int: ...
    def checkpoint_put(
        self, notebook_id: str, input_version: str, stage: str, rows: object, now: str,
        *, reset_epoch: "int | None" = None,
    ) -> bool: ...
    @staticmethod
    def clear_mention_bridge(db: object, notebook_id: str) -> None: ...
    @staticmethod
    def clear_scratch_run(db: object, notebook_id: str, run_id: str) -> None: ...
    @staticmethod
    def clear_canonical_scratch_run(db: object, notebook_id: str, run_id: str) -> None: ...
    @staticmethod
    def cluster_description_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def cluster_evidence_rows(db: object, notebook_id: str, run_id: str, seeds: object) -> list[Any]: ...
    @staticmethod
    def cluster_input_facts(db: object, notebook_id: str, *, exclude_emb_count: bool = False) -> object: ...
    @staticmethod
    def cluster_fold_rows(db: object, notebook_id: str, ids: list[str]) -> list[Any]: ...
    @staticmethod
    def cluster_map_rows(db: object, notebook_id: str) -> dict[str, str]: ...
    @staticmethod
    def communities_count(db: object, notebook_id: str, level: int) -> int: ...
    # ⚠ 返回 `(names, relations)`:`names` 是已物化的字典,`relations` 是**流式整表读**
    # (PG:`cursor().stream()` 生成器;SQLite:惰性 `sqlite3` 游标)。流的使用契约 ——
    # `source_canonical_rows` 同款,调用方必须遵守:
    #   · 流占住调用方的连接:必须读完,或在离开 `with` 之前 `close()` 它;读的期间不能
    #     往这条连接发任何别的语句。流被丢下(循环抛异常 / `break`)而连接被释放,在 PG 上
    #     会让池的 `rollback()` 永久阻塞(psycopg 3.3 实测)—— 调用方经 `closing(...)` 兜底。
    #   · PG 实现会把调用方**事务剩余部分**的 `statement_timeout` 抬到 ≥600 s(事务本地、
    #     只抬不压、0 保持):stream 下语句要等客户端读完才算结束,超时覆盖整个消费期。
    #     所以不得在 `write()` 里调它,也不得在同一个 `with` 里接着发写语句 —— 写语句不该
    #     顺带吃到放宽后的超时。
    @staticmethod
    def community_graph_rows(db: object, notebook_id: str) -> object: ...
    # 测试观察点:已发布社区成员观察点
    @staticmethod
    def community_member_ids(db: object, notebook_id: str, level: int) -> list[Any]: ...
    # 上一代划分(设计 2026-10-19 §五 S2):``generation`` 那一代 ``level`` 层每个板块成员
    # 的 ``(canonical_id, board_key)``,成员表按 ``(community_id, generation)`` 连回板块。
    # 流式读,契约与 `community_graph_rows` 相同:读完或在离开 `with` 之前 `close()`;PG
    # 实现把调用方事务剩余部分的 `statement_timeout` 抬到 ≥600 s,所以不得在 `write()`
    # 里调,也不得在同一个 `with` 里接着发写语句。行序不承诺(分区与续用都与它无关)。
    @staticmethod
    def community_board_key_rows(db: object, notebook_id: str, level: int, generation: int) -> object: ...
    @staticmethod
    def community_rows_for_summary(db: object, notebook_id: str, level: int) -> list[Any]: ...
    # (批 3·W2:旧 `board_partition_still_holds` 已退役——代次化后「行还在」
    # 不再蕴含「没被换过」(退休代行活过翻转)、`FOR SHARE` 无 DELETE 可阻塞,
    # 守卫恒真化。替代判据:补账本路径读板块时连带记下当时的
    # `community_generation`,发布事务内经 `state_row` 重读比对,变了即放弃
    # ——见 `KnowledgeLifecycleService.rebuild_communities` 的发布段。)
    @staticmethod
    def concept_clusters_count(db: object, notebook_id: str) -> int: ...
    @staticmethod
    def distinct_cluster_count(db: object, notebook_id: str) -> int: ...
    @staticmethod
    def finish_rebuild_state(db: object, notebook_id: str, cluster_input_version: str, cluster_count: int, now: str, published_generation: int, *, input_seq: int | None = None, cluster_code_version: str) -> None:
        """Rebuild end-write. ``input_seq`` is the ``kg_mutation_seq`` the rebuild
        claimed with (``claim_derived_generation``); dirty is cleared only while
        the current seq still equals it, so a change that arrived mid-rebuild
        keeps the notebook dirty (E4-2). ``None`` (unknown start) never clears it.
        ``cluster_code_version`` (required, SQLite v97 / PostgreSQL 0077) is the
        code component of this merge (``kg_merge.cluster_code_version``),
        stored beside ``cluster_input_version`` in the same statement."""
    @staticmethod
    def stamp_cluster_code_version(
        db: object, notebook_id: str, cluster_input_version: str,
        cluster_code_version: str,
    ) -> bool:
        """The inputs-unchanged skip path's write of the merge code component,
        inside the caller's write transaction, guarded by
        ``cluster_input_version = <the version just computed>`` (that version
        folds in the code component, so equality proves the stored merge was
        built under this code) and skipped when the value already matches.
        True when a row was written."""
    @staticmethod
    def insert_scratch_rows(db: object, rows: object) -> None: ...
    @staticmethod
    def insert_canonical_scratch_rows(db: object, rows: object) -> None: ...
    @staticmethod
    def graph_seq_row(db: object, notebook_id: str) -> tuple[int, int, int, int]:
        """O(1) single-row ``(kg_mutation_seq, cluster_mutation_seq,
        mention_seq, kg_reset_epoch)``; ``(0, 0, -1, 0)`` when the notebook
        has no state row. ``kg_reset_epoch`` MUST stay the trailing element —
        existing callers consume this tuple by position (spread or ``[0]``).

        Already the version key behind graph/PPR snapshot caching and the
        collection catalog's KG-count memo — declared here because it is a
        cross-backend read primitive both adapters implement identically, not
        a private helper of one of them.
        """
        ...
    @staticmethod
    def mention_edges_count(db: object, notebook_id: str) -> int: ...
    @staticmethod
    def mention_seed_rows(db: object, notebook_id: str) -> object: ...
    # E2-1 (PR-E2): ``with_source_id`` adds the sample relation's own
    # ``source_id`` column (fast-path verification); ``allowed_source_ids`` /
    # ``viewer_id`` (at most one) resolve names only for sample relations that
    # themselves come from an in-ceiling source / are not derived from another
    # user's Memory.  Without keywords the statement and its columns are the
    # historical ones.
    @staticmethod
    def relation_endpoint_name_rows(db: object, notebook_id: str, relation_ids: list[str], *, allowed_source_ids: Iterable[str] | None = None, viewer_id: str | None = None, with_source_id: bool = False) -> list[Any]: ...
    @staticmethod
    def relation_support_rows(
        db: object, notebook_id: str, triples: list[tuple[str, str, str]]
    ) -> list[Any]:
        """Bounded point lookup by ``canonical_relations``'s primary key
        ``(notebook_id, canonical_src, edge_type, canonical_tgt)`` — the
        batched replacement for calling ``edge_support_rows`` (a per-notebook
        full-table scan, up to 8.35M rows in production) once per relation
        via ``relation_support_count``. ``triples`` holds already-canonical
        ``(canonical_src, edge_type, canonical_tgt)`` tuples, at most the
        handful of distinct relation identities one answer assembly admits.
        Returns rows with ``canonical_src, edge_type, canonical_tgt,
        support_count, source_count``; empty ``triples`` returns ``[]``
        without querying.

        两个消费者(热路径修复批 2 · R2-1 起):``relation_support_counts``
        只读 ``source_count``;``KnowledgeQueryService.annotate_edge_support``
        读 ``(support_count, source_count)`` 二元组——那是它替换掉的整表
        ``edge_support_map`` 的值形状。两列同在 PK 行内,多投影一列不改访问
        路径,所以这条仍是 canonical_relations 支撑数的唯一有界定点原语。
        """
        ...
    @staticmethod
    def replace_canonical_relations(db: object, notebook_id: str, rows: object, seq: int, *, reset_epoch: int | None = None) -> bool: ...
    # 批 3·W2 §1.3:旧 replace_communities(整表删再插)拆成两半——写新代在
    # 发布事务**外**先行(write_communities_generation,无 DELETE),发布事务
    # 内 copy-forward 未重建的 level(板块 id 重铸+成员行重映射)再翻
    # community_generation 指针(flip_community_generation,双 CAS)。
    # ``board_keys``(v102/0083)与 ``kept`` 逐行对齐:第 i 个板块的跨代身份
    # (`kg_partition.Board.key`),写进 `communities.board_key`。
    @staticmethod
    def write_communities_generation(db: object, notebook_id: str, level: int, kept: object, names: object, deg: object, now: str, generation: int, *, board_keys: Sequence[str]) -> None: ...
    @staticmethod
    def copy_forward_communities(db: object, notebook_id: str, exclude_level: int, from_generation: int, to_generation: int, mint_id: object) -> int: ...
    # ⚠ 必须与社区发布(copy-forward + 指针翻转)在**同一个写事务**里调:板块 id 被重铸(发布)的那一刻,
    # `kg_community_edges` / `kg_source_profiles` 的每一行都成了悬空引用,而 T3 的
    # 记忆化签名(state 的 seq + 账本行的 seq/created_at)在 `force=True` 的同 seq
    # 重铸上一个字段都不会变。理由与「为什么只作废这两份」见
    # `app.domain.kg_analysis_contracts.BOARD_DEPENDENT_ARTIFACT_KINDS`。
    # ⚠ 它只覆盖**本次自己重铸板块**那一档(全量路径:发布与作废同事务,构造上自洽)。
    # 「板块被**别人**换掉」那一档由发布事务内的 community_generation 比对守
    # (见上面退役注记)—— 补账本路径根本不调本方法(它不重铸板块),两条都要。
    @staticmethod
    def discard_board_dependent_kg_analysis_artifacts(db: object, notebook_id: str) -> None: ...
    @staticmethod
    def replace_mention_bridge(db: object, notebook_id: str, edges: object, comention_rows: object, seq: int, *, reset_epoch: int | None = None) -> bool: ...
    @staticmethod
    def scratch_vector_rows(db: object, notebook_id: str, run_id: str) -> object: ...
    @staticmethod
    def seed_payload_rows(db: object, notebook_id: str, object_type: str) -> object: ...
    @staticmethod
    def set_community_seq(db: object, notebook_id: str, seq: int) -> None: ...
    # 已发布划分的分区算法版本与方式(`kg_partition.PARTITION_ALGO_VERSION` /
    # `BoardPartition.mode`)。发布路径在翻转指针的同一个写事务里调;
    # ``--cold-partition`` 把版本写回 0(「下一次从冷启动开始」)。``expected_version``
    # 给了版本就是 CAS(当前值仍是它才写;mode 总是写),返回版本是否写成。
    @staticmethod
    def set_community_partition(db: object, notebook_id: str, *, version: int, mode: str, expected_version: Optional[int] = None) -> bool: ...
    @staticmethod
    def state_row(db: object, notebook_id: str) -> Any: ...
    @staticmethod
    def stream_seed_rows(db: object, notebook_id: str, object_type: str) -> object: ...
    # ---- 批 3·W2 代际原语(取代旧 swap_cluster_map_from_scratch 的
    # DELETE+INSERT 同事务换表:写新代与发布指针解耦,读者永不见半态)。
    @staticmethod
    def claim_derived_generation(
        db: object, notebook_id: str, *, ttl_seconds: int
    ) -> Any: ...
    @staticmethod
    def release_derived_claim(
        db: object, notebook_id: str, generation: int
    ) -> None: ...
    @staticmethod
    def refresh_derived_claim(
        db: object, notebook_id: str, generation: int
    ) -> bool: ...
    @staticmethod
    def derived_claim_still_held(
        db: object, notebook_id: str, generation: int
    ) -> bool: ...
    # 写代段按 keyset 分页:每次写一页,返回下一页起点(末页 None)。
    @staticmethod
    def write_cluster_map_generation(
        db: object,
        notebook_id: str,
        object_type: str,
        run_id: str,
        created_at: str,
        generation: int,
        *,
        start: int | None = None,
        page_rows: int,
    ) -> int | None: ...
    @staticmethod
    def flip_cluster_generation(
        db: object,
        notebook_id: str,
        *,
        published_from: int,
        generation: int,
        catchup_from_ts: str,
        now: str,
        concept_seed_version: int,
    ) -> bool:
        """Publish ``generation`` (double CAS on the published pointer and the
        in-flight claim) and record the concept seed space it was built in,
        in ONE statement (``unified_kg_state.concept_seed_version``)."""
        ...
    @staticmethod
    def flip_community_generation(
        db: object,
        notebook_id: str,
        *,
        published_from: int,
        generation: int,
        now: str,
    ) -> bool: ...
    @staticmethod
    def clear_catchup_marker(db: object, notebook_id: str, ts: str, published_generation: int) -> None: ...
    @staticmethod
    def catchup_window_members(
        db: object,
        notebook_id: str,
        published_generation: int,
        since_ts: str,
        skew_seconds: int,
        limit: int,
        *,
        after_object_type: str = "",
        after_member_object_id: str = "",
    ) -> list: ...
    @staticmethod
    def community_generation_for_publish(db: object, notebook_id: str) -> int: ...
    @staticmethod
    def reap_derived_generations_page(
        db: object,
        notebook_id: str,
        table: str,
        keep: tuple,
        limit: int,
        *,
        after: "tuple | None" = None,
    ) -> "tuple[int, tuple | None]": ...
    # E2-1 (PR-E2): with ``allowed_source_ids`` (the run's frozen ceiling;
    # empty = deny all) or ``viewer_id`` (at most one), keep only edges whose
    # TARGET still has an object supported inside the ceiling / not derived
    # from another user's Memory; the gate is applied before ``LIMIT``.
    # Without either keyword the statement is the historical one.
    @staticmethod
    def weak_support_relation_rows(
        db: object,
        notebook_id: str,
        canonical_ids: list[str],
        source_max: int,
        limit: int,
        *,
        allowed_source_ids: Iterable[str] | None = None,
        viewer_id: str | None = None,
    ) -> list[Any]: ...
    def mention_alias_candidate_batches(
        self, claims: Sequence[tuple[str, str]], aliases: Sequence[str]
    ) -> ContextManager[Iterator[tuple[str, Iterator[tuple[str, str]]]]]: ...
    @staticmethod
    def cluster_member_rows(db: object, notebook_id: str) -> list[Any]: ...
    @staticmethod
    def mention_rows(db: object, notebook_id: str) -> list[Any]: ...
    def checkpoint_gc(self, notebook_id: str, input_version: str) -> None: ...
    def checkpoint_clear(self, notebook_id: str) -> None: ...
    def checkpoint_load(
        self, notebook_id: str, input_version: str, stage: str,
        *, item_key: "str | None" = None,
    ) -> dict[str, dict]: ...
    def checkpoint_prune_stage(
        self, notebook_id: str, stage: str, keep_version: "str | None",
        drop_keys: Sequence[str],
    ) -> None: ...
    # ---------------------------- concept-description rewrite (kg rewrite-descriptions)
    @staticmethod
    def concept_description_member_page(
        db: object, notebook_id: str, generation: int, *,
        after: "tuple[str, str] | None", limit: int,
    ) -> list[Any]: ...
    @staticmethod
    def lock_published_concept_clusters(db: object, notebook_id: str) -> tuple[int, int]: ...
    @staticmethod
    def concept_description_publish_rows(
        db: object, notebook_id: str, generation: int, canonical_ids: Sequence[str],
        *, lock_rows: bool = True,
    ) -> list[Any]: ...
    @staticmethod
    def concept_description_row_counts(
        db: object, notebook_id: str, generation: int, canonical_ids: Sequence[str]
    ) -> dict[str, int]: ...
    @staticmethod
    def lock_concept_cluster_rows(
        db: object, notebook_id: str, row_ids: Sequence[str]
    ) -> list[str]: ...
    @staticmethod
    def rewrite_concept_description(
        db: object, notebook_id: str, row_ids: Sequence[str], description: str, sig: str
    ) -> int: ...
    # ---------------------------------------- KG 质量分析的只读聚合(T1)
    # 与上面的 community-peer 原语同形:**自开只读连接**,绝不写库。
    #
    # ⚠ 调用契约(T2 起的唯一调用方是 KnowledgeLifecycleService._compute_kg_analysis,
    # 它整个跑在发布写事务之外):**调用方不得持有外层写事务**。
    # 实现两侧都自开连接——SQLite 侧是本线程复用的读连接,PostgreSQL 侧是**从池里另取
    # 一条**。从 `write()` 里调用会读到该事务提交前的旧数据,而且**不会响亮失败**:它
    # 会安静地返回一份过时的报告;SQLite 上还额外把**进程级写锁**按住一整趟全表扫。
    #
    # 这条契约**不再只是注释**:两侧实现的头一行都调
    # `_reject_inside_write_transaction()`,读 `database.in_write_transaction`
    # (SQLite = thread-local write_depth,PostgreSQL = _WRITE_ACTIVE ContextVar)并当场
    # 硬失败。必须是运行时守卫而不是形状断言:这几条查询一张产物表都不碰、在 SQLite 上
    # 还跑在另一条连接上,所以「哪个写事务碰过产物表」那类形状守卫对它们完全无效 ——
    # 评审用「把三条调用搬进 `_write()`」的移动变异实测过,25 条测试全绿。
    #
    # concept_rank_full_rows 是整库在线 GROUP BY 禁令的唯一例外：服务层须先把
    # 整库可用 concept 数门控到 KG_RANK_ONLINE_MAX_OBJECTS（5 万）以内。
    # 设计 §4.1/§16 的 PG 5 万对象实测为 17–32 ms；不放宽下面三条预计算查询。
    #
    # ⚠ **三条都是全表级的重活,一条都不能挂在在线请求路径上。** 别只盯着最后一条,
    # 也别以为 `largest_clusters` 因为有 LIMIT 就便宜 —— 三者**同一量级**:
    #   · cluster_size_histogram      本 notebook 的 concept_clusters 全扫 + 每行一次
    #                                 knowledge_objects 匹配 + 分组聚合(生产 200 万+ 簇行)
    #   · largest_clusters            同形状的扫描 + 分组,**之后还多一次排序**;LIMIT
    #                                 只截断输出,不减少扫描/排序的输入。它只扫 concept
    #                                 分片,所以在 claim 占多数的库上**绝对**耗时可以低于
    #                                 直方图,但**单位输入**的代价更高。总之不便宜。
    #   · relation_provenance_counts  knowledge_relations 全扫 + 两个端点匹配(生产 800 万+ 边)
    #
    # 代价量级**按后端分开标**,同一条查询在两侧可以差好几倍,别用一个数字盖住。
    # 本机实测(同一批合成数据:30 万对象 / 30 万簇行 / 60 万边,均为热态;
    # PostgreSQL 16 本机实例,SQLite 为同规模临时库):
    #
    #     查询                          SQLite      PostgreSQL 16
    #     cluster_size_histogram        300 ms      197 ms   (Hash Left Join + HashAggregate)
    #     largest_clusters(20)          178 ms      152 ms   (Hash Join + HashAgg + top-N heapsort)
    #     relation_provenance_counts   1039 ms      234 ms   (Parallel Hash Left Join ×2,2 worker)
    #
    #   · SQLite     nested-loop + 每行随机 PK 探查,没有并行。**热态读数不可线性外推**:
    #                同一批查询在本机 5.1GB 真实库上冷跑(全新进程、页缓存全冷)是
    #                直方图 1024 ms / 边出处 1165 ms,而暖态只要 64 ms / 217 ms —— 差
    #                6~16 倍,而那还只是 4.2 万簇行 / 5.2 万边。仓库有同形状的实测事故:
    #                relation_connected_object_ids 在 835 万边上**冷扫 39 分钟**,而那条
    #                查询还**没有**每行两次探查。437GB 的生产库上,这三条应按
    #                「与那个 39 分钟数据点同量级或更差」估,不要留任何秒级外推数字。
    #   · PostgreSQL 规划器对这三个形态都选 hash join;边出处那条还并行顺扫(实测 2 个
    #                worker),所以比 SQLite 快约 1.5×(簇查询)到 4.4×(边查询)。量级
    #                明显更好,但**仍是全表级**,冷态同样受随机 IO 支配 —— 依旧属于预计算。
    #                实测计划里两条簇查询的 HashAggregate 已经溢出到磁盘(Planned
    #                Partitions 4 / Disk Usage ~7MB @30 万行),规模再上去会放大。
    #                边查询的外层原本还落一次 external merge sort(规划器对那个巨大的
    #                CASE 表达式估不出基数),T2 已把它换成固定的 `count(*) FILTER` 单行
    #                聚合 —— CASE 保留(分桶语义是有序互斥的,拆成独立谓词必错),只砍掉
    #                外层 GROUP BY,那次排序整个消失。SQLite 侧刻意保持 GROUP BY 形态,
    #                好让「SQL 冒出契约外的桶名就炸」那条绊线至少在一个后端上原生活着;
    #                PG 侧用同一趟扫描里的一个 `min(bucket) FILTER (WHERE NOT …)` 把同一
    #                条绊线补回来。理由与守卫见两侧 `relation_provenance_counts` 的
    #                docstring(§3.35:允许形态分岔,但必须写明理由 + 两侧都有守卫)。
    #
    # ⚠ **`cluster_size_histogram` 与 `largest_clusters` 刻意不合并成一趟扫描 —— 量过的
    # 取舍,不是「T1 恰好写成两个方法」的副产品。**
    # 两者确实高度重叠:都是「扫 concept_clusters + 每行一次 knowledge_objects 主键探查 +
    # 按 canonical 分组」,榜单的输入是直方图内层分组的严格子集(只 concept),只多要一个
    # `canonical_name`。把 `MIN(NULLIF(canonical_name,''))` 加进直方图的内层分组,一趟就能
    # 导出两份产物。实测(本机真实库 nb-b37185f4ae,41713 簇行 / 37340 个 canonical;
    # 每次全新进程 = 全新 SQLite 页缓存,OS 页缓存仍暖,所以这是节省的**下界**):
    #
    #     现状(两趟)  直方图 79.5 / 70.0 / 62.8 + 榜单 12.5 / 12.3 / 11.9 = 92.0 / 82.3 / 74.7 ms
    #     合并(一趟)  物化 69.7 / 62.9 / 61.3 + 6.4 / 6.0 / 6.0 + 1.2 / 1.0 / 1.0 = 77.2 / 69.9 / 68.2 ms
    #     暖态(同连接三取最小)  62.5 vs 61.3 ms(nb-b37185f4ae)、53.3 vs **54.0** ms(nb-012fb94249)
    #     两种写法的榜单前 20 逐字相同(已比对)。
    #
    # 结论:**不合并。** 冷进程下省 8~16%、暖态是个平局(有一个库反而更慢),而代价是把
    # 内层分组物化成 O(簇数) 行的临时表:实测 37340 行 +8.8 MB RSS ≈ 236 B/行,线性外推到
    # 生产的约 200 万簇行是**约 470 MB**,而 SQLite 侧 `temp_store = MEMORY` 意味着它**不能
    # 落盘**。用 470 MB 不可落盘的常驻内存,去买五份产物里两份的 8~16% —— 而整个预计算的
    # 大头是 `relation_provenance_counts`(836 万边)与 `source_community_counts`(878 万
    # 对象)—— 在 #340/#342/#347/#351/#352/#354 那条 OOM 轨道盯着的同一个库上是明确的负收益。
    # 效率红线要求「新增前先问能不能合并」,这就是问过之后的答案:问了、量了、不合并。
    # (日后 SQLite 退役、只剩 PostgreSQL 时值得重估:PG 的 HashAggregate 本来就会溢盘,
    # 没有「不可落盘」这一条,取舍会翻过来。)
    #
    # 生产将迁移到 PostgreSQL,性能设计以 PG 为一等目标;两侧的 SQL 形态因此允许分岔
    # (`community_overview` 已经分了:PG 一条窗口函数,SQLite 逐板块有界 top-K)。
    # parity 要求的是**语义等价 + 两侧都有守卫**,不是 SQL 逐字相同。
    def cluster_size_histogram(self, notebook_id: str) -> dict[str, object]: ...
    def largest_clusters(self, notebook_id: str, limit: int = 20) -> dict[str, object]: ...
    # ⚠ `community_overview` 有**两个**入口,刻意的:
    #   · `community_overview`      自开一个多语句共享快照(手上没有读连接的调用方用);
    #   · `community_overview_on`   connection-taking,骑调用方的快照。
    # 后者是给 T3 的总览用的:那一趟要读 state 行、账本、板块列表、跨板块边**四样**,
    # 板块列表自开快照的话,并发的社区重建提交在中间就会把「上一代的新鲜度戳」与
    # 「新一代的板块 id」拼进同一份响应(codex 第 12 轮 P2)。查询本体只有一份,住在
    # `_on` 里;自开入口只负责那道 `_reject_inside_write_transaction` 与开快照。
    def community_overview(
        self, notebook_id: str, *, level: int = 0, limit: int = 50, top_k: int = 5
    ) -> dict[str, object]: ...
    @staticmethod
    def community_overview_on(
        db: object,
        notebook_id: str,
        *,
        level: int = 0,
        limit: int = 50,
        top_k: int = 5,
    ) -> dict[str, object]: ...
    def relation_provenance_counts(self, notebook_id: str) -> dict[str, object]: ...
    # ---------------------------------------- KG 质量分析的预计算产物(T2)
    # 与上面的只读聚合**相反**:这两个是 connection-taking 的,骑调用方
    # (KnowledgeLifecycleService.rebuild_communities)的事务边界。
    #
    # ⚠ `replace_kg_analysis_artifacts` 必须整个跑在**一个写事务**里(设计 §3.3);
    # 而且从 codex 第 13 轮起,那个事务同时是**板块自己的**发布事务:板块与全部产物
    # 一起可见,不再有「新板块 + 旧账本」的中间态(生产上那是分钟级的窗口)。
    # 一次预计算要么整批可见、要么完全不可见。允许「跨板块边是新的、来源画像是旧的」
    # 这种组合的话,报告里的数字会互相矛盾,而且矛盾得很隐蔽 —— 用户没有任何线索。
    # 账本行(`kg_analysis_artifacts`)带 `kg_mutation_seq`,让**每一份**产物自证建于
    # 哪个 KG 状态;它的**存在与否**才是「这份产物在不在」的判据,明细表的行数不是
    # (单一板块的图 legitimately 产出 0 条跨板块边)。
    #
    # ⚠ `source_canonical_rows` 是**重活**:本 notebook 的 knowledge_objects 全扫 +
    # 每行一次索引探查,与 `community_graph_rows` 同量级。它只能待在预计算路径上;
    # 返回游标,调用方**流式**折叠。
    # 它**刻意不 join `community_members`、也不 GROUP BY**:原子发布要求产物在板块
    # 落库**之前**就算得出来,而那一刻板块划分只在内存里。canonical → 板块 这一跳因此
    # 由 `kg_analysis_precompute.SourceBoardCounter` 做(结果与旧形态逐字相同 ——
    # 同 level 下 `community_members` 是一个划分,而内存里的 membership 就是它)。
    #
    # ⚠ 它的口径里有两条**排除**,两侧逐字一致:`source_id=''`(共享空来源,算进去就是
    # 伪造一个「空来源」的画像),以及隐藏合成来源 `source_type IN ('memory','knowhow')`
    # (产品其余各处一律当隐藏源,它们的标题是用户内容)。第二条必须写成
    # `NOT EXISTS (... AND s.source_type IN (...))` —— **孤儿引用**(source_id 指向已删
    # 来源)要留下,读侧靠 `kg_source_profile_page` 的 `source_missing` 把它报出来。
    # 写成 `JOIN sources` 或 `LEFT JOIN ... WHERE s.source_type NOT IN (...)` 都会把
    # 孤儿一起吞掉,把一个有意的诊断信号变成静默丢弃。
    #
    # ⚠ 三张产物表**都没有 level 维度**:`community_seq` 本身不分 level,一次预计算产出
    # 的永远是一套自洽的产物,它描述的 level 记在账本 payload 里。三张表统一按 notebook
    # 整表重写,删除口径因此只有一个。
    #
    # ⚠ `edges` / `profiles` 按**可迭代**声明,实现必须分批消费、不得再物化一份完整
    # 列表:`edges` 是一份最多 20 万行的有界物化,落库这一刻它整个压在栈帧上。
    # (折叠结果本身已在取完 top-N 之后当场释放,见 `_compute_kg_analysis` 的
    # `del folder` —— 那是 codex 第 9 轮 P1-2 的修法;这里说的是 `edges` 那一份。)
    #
    # ⚠ `source_canonical_rows` 返回的是**流式整表读**(PG:`cursor().stream()` 生成器;
    # SQLite:惰性游标),使用契约与 `community_graph_rows` 完全相同:
    #   · 流占住调用方的连接:必须读完,或在离开 `with` 之前 `close()` 它;读的期间不能
    #     往这条连接发任何别的语句。流被丢下而连接被释放,在 PG 上会让池的 `rollback()`
    #     永久阻塞(psycopg 3.3 实测)—— 调用方经 `closing(...)` 兜底。
    #   · PG 实现会把调用方**事务剩余部分**的 `statement_timeout` 抬到 ≥600 s(事务本地、
    #     只抬不压、0 保持)。所以不得在 `write()` 里调它,也不得在同一个 `with` 里接着发
    #     写语句。
    @staticmethod
    def source_canonical_rows(db: object, notebook_id: str) -> object: ...
    @staticmethod
    def replace_kg_analysis_artifacts(
        db: object,
        notebook_id: str,
        kg_mutation_seq: int,
        edges: object,
        profiles: object,
        payloads: object,
        now: str,
        *,
        findings_rows: object,
        prune_marks: object,
        concept_ranks: "ConceptRankWrite | None" = None,
    ) -> None:
        """…and (SQLite v97 / PostgreSQL 0077) ``findings_rows``, the whole
        ``kg_analysis_findings`` detail as tuples in ``FINDING_ROW_FIELDS``
        order, replaced in the same transaction as the ledger (more than
        ``KG_FINDINGS_ROWS_MAX`` rows is a hard failure: the read side relies on
        that bound), plus ``prune_marks``, the ``(rule_id, subject_key, kind)``
        keys of marks whose subject no longer exists, deleted by primary key."""
    # ------------------------------------- 问题清单的明细与标记(SQLite v97 / PG 0077)
    # 设计 docs/superpowers/specs/2026-10-19-kg-analysis-findings-design_zh.md §8。
    #
    #   · kg_analysis_finding_rows / kg_analysis_mark_rows  connection-taking 的整份读,
    #       主键序,有界(写入口保证 ≤ KG_FINDINGS_ROWS_MAX / KG_ANALYSIS_MARKS_MAX,多一行
    #       硬失败)。前者有一处**刻意**在写事务里调用:发布事务读旧明细(继承
    #       first_seen、算对比摘要),所以不挂 `_reject_inside_write_transaction`,约束换成
    #       「行数有界 + 走主键前缀」。
    #   · write_kg_analysis_mark / clear_kg_analysis_mark  按主键 upsert / 删除,骑调用方
    #       的写事务;kind 只取 MARK_KINDS(两侧另有 CHECK)。
    #   · kg_finding_source_states  读侧派生「已处理」的来源点查(一页的来源 id,经
    #       id_binding):是否存在、标题、类型、两个状态列、chunked_at、最近一次抽取的时间
    #       与状态(只随重新解析/抽取变化,不用 sources.updated_at)。隐藏合成来源不给标题。
    #   · kg_finding_display_name_rows  自开连接(预计算里、写事务之外;挂守卫):按
    #       (来源, canonical) 取**该来源自己的**可用对象的名字,排除 memory/knowhow 来源的
    #       对象 —— canonical 名可能来自别的来源或 knowhow 对象,不能拿来显示。
    @staticmethod
    def kg_analysis_finding_rows(
        db: object, notebook_id: str
    ) -> list[dict[str, object]]: ...
    @staticmethod
    def kg_analysis_finding_keys(
        db: object, notebook_id: str, keys: Sequence[tuple[str, str]]
    ) -> set:
        """Which ``(rule_id, subject_key)`` of ``keys`` are in the notebook's
        current findings detail — primary-key probes, never the whole detail
        (the dismissal write's existence check; the overview's dismissed count)."""
    @staticmethod
    def kg_analysis_mark_rows(
        db: object, notebook_id: str
    ) -> list[dict[str, object]]: ...
    @staticmethod
    def write_kg_analysis_mark(
        db: object,
        notebook_id: str,
        rule_id: str,
        subject_key: str,
        kind: str,
        *,
        at_kg_seq: int,
        actor_user_id: str,
        note: str,
        now: str,
    ) -> None: ...
    @staticmethod
    def clear_kg_analysis_mark(
        db: object, notebook_id: str, rule_id: str, subject_key: str, kind: str,
    ) -> bool: ...
    @staticmethod
    def kg_finding_source_states(
        db: object, notebook_id: str, source_ids: Sequence[str]
    ) -> dict[str, dict[str, object]]: ...
    @staticmethod
    def kg_finding_member_name_rows(
        db: object, notebook_id: str, canonical_ids: Sequence[str]
    ) -> list[tuple[str, str, bool, int]]:
        """``(canonical_id, name, visible, objects)`` for EVERY member object of
        the given canonicals (PR-2, KG findings): the F4 / S1 rules match stored
        merge decisions by the members' v1 seeds (hidden members included —
        the names only decide), and take display names from the visible ones.
        Connection-taking, bounded by the id list (batched by 500)."""
    def kg_finding_display_name_rows(
        self, notebook_id: str, pairs: Sequence[tuple[str, str]]
    ) -> list[tuple[str, str, str, int]]: ...
    # -------------------------- KG 质量分析产物的**读**路径(T3,在线请求路径)
    # 这三个是唯一**可以**挂在在线请求上的 KG 分析读:它们只碰预计算产物表,代价按
    # 行数硬有界,与上面那三条 T1 全表重活(200 万簇行 / 836 万边)差一到两个数量级。
    #
    #   · kg_analysis_artifact_rows  账本全文,每 notebook ≤5 行,复合主键点读。
    #                                返回 `{kind: {kg_mutation_seq, payload, created_at}}`。
    #                                **读账本只有这一个入口**:预计算的新鲜度闸与 T3 的
    #                                报告共用它。早先另有一个只取 seq 的窄读,簇世代改盖
    #                                进 payload(刻意不加列)之后闸也必须拿 payload,两个
    #                                方法就只差一个 created_at —— 合成一个,账本的判据与
    #                                读取都只剩一处,不可能漂。
    #   · kg_community_edges_top     跨板块边 top-N。**没有 weight 索引**(主键是
    #                                (notebook_id, src, dst)),所以是本 notebook 分片
    #                                的一次范围扫 + 有界 top-N 排序器 —— 有界靠的是 T2
    #                                的 `MAX_PERSISTED_COMMUNITY_EDGES`(20 万行硬上限),
    #                                不是索引。真机若成为瓶颈,正解是加
    #                                (notebook_id, weight) 索引(一次迁移),不是放宽上限。
    #   · kg_source_profile_page     来源画像的一页 + 总行数。生产 48 836 个来源,一次
    #                                全返回既是几 MB payload 也没人读得完,所以分页是
    #                                硬要求。排序键 `mainstream_share` 走
    #                                idx_kg_source_profiles_nb_mainstream,并列消歧
    #                                `source_id ASC` 是**分页正确性**的一部分(混杂库里
    #                                一大片恰好 0.0,没有次级键就会跨页重复/漏行,而且
    #                                两个后端各给一种顺序)。
    #
    # 连接契约:三个都是 connection-taking,骑调用方(T3 的 KgAnalysisService)的**读**
    # 连接,故不需要上面那道 `_reject_inside_write_transaction`(它防的是「自开的另一条
    # 连接读到提交前的库」,骑调用方连接不存在这个失配)。服务层入口另有一道同语义断言。
    #
    # ⚠ 调用方骑的那条连接必须由 `read_snapshot()` 开 —— 一个**多语句共享快照**,而不是
    # 裸 `database.connect()`,而且**一趟只开一个**(每条读各开一个 = 和没开一样)。
    # 两个端点都是多条读:
    #   · `/sources`   state 行 + 账本 + COUNT + 一页(codex 第 8 轮 P2);
    #   · 总览          state 行 + 账本 + 板块列表(`community_overview_on`)+ 跨板块边
    #                  (codex 第 12 轮 P2)。
    # 两个后端的默认读都是**每条语句各取一个快照**(SQLite 自动提交 / PostgreSQL
    # READ COMMITTED)。并发的预计算整批重写产物表、社区重建整批重铸板块 id,只要提交在
    # 中间:`/sources` 会把新写入的画像行盖上**上一代**账本的世代戳、`total` 与 `rows`
    # 互相对不上;总览会把「上一代的新鲜度戳」配上「新一代的板块 id」,或者把旧板块配上
    # 新边 —— 俯瞰图照着画出来的连线是悬空的,而那份数据还盖着另一个世代的戳。
    # 两侧兑现方式不同(`BEGIN DEFERRED` 的 WAL 快照 / `BEGIN … READ ONLY` +
    # REPEATABLE READ),语义等价;**参数表刻意为空**,方言细节不外泄给后端中性的 service。
    #
    # 上限:`limit` 两侧都硬 clamp(KG_COMMUNITY_EDGES_MAX / KG_SOURCE_PAGE_MAX),
    # `offset` 收到 [0, ∞)(它天然被表的行数兜住)。截断绝不静默 —— 调用方拿返回条数
    # 与账本里的 `edges` / 这里的 `total` 一比即可,不需要多取一行来判。
    def read_snapshot(self) -> object: ...
    @staticmethod
    def kg_analysis_artifact_rows(
        db: object, notebook_id: str
    ) -> dict[str, dict[str, object]]: ...
    @staticmethod
    def kg_community_edges_top(
        db: object, notebook_id: str, limit: int = 200
    ) -> list[tuple[str, str, int]]: ...
    @staticmethod
    def kg_source_profile_page(
        db: object,
        notebook_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
        ascending: bool = True,
    ) -> "tuple[int, list[dict[str, object]]]": ...


class CommunityQueryPort(Protocol):
    def mounted_base_ids(
        self, active_notebook_id: str
    ) -> list[str]: ...
    def resolve_comparison_peers(
        self,
        base_notebook_id: str,
        focal_name: str,
        question: str,
        *,
        top_k: int,
        candidates: int,
    ) -> tuple[list[str], str]: ...
    def sibling_peers(
        self, notebook_id: str, focal_name: str, *, top_k: int = 8
    ) -> list[tuple[str, int]]: ...


class EvidenceContextPort(Protocol):
    def source_metadata(
        self, source_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]: ...
    def citation_source_info(
        self, source_ids: Iterable[str]
    ) -> dict[str, dict[str, str]]: ...
    def collection_item_citations(
        self,
        items: Sequence[object],
        *,
        active_notebook_id: str,
    ) -> dict[str, Citation]: ...
    def chunk_context(
        self,
        chunks: Sequence[RetrievedChunk],
        *,
        notebook_id: str,
        id_offset: int = 0,
        budget_chars: int | None = None,
        # ``evidence_context.CitationLookups`` (a service-layer type, so it is
        # not named here): records the three batch reads for card reuse.
        lookup_sink: Any = None,
    ) -> tuple[str, dict[str, dict[str, Any]]]: ...
    def element_context(
        self,
        elements: Sequence[RetrievedElement],
        *,
        notebook_id: str,
        id_offset: int = 4000,
        budget_chars: int | None = None,
    ) -> tuple[str, dict[str, dict[str, Any]]]: ...
    def knowledge_context(
        self,
        notebook_id: str,
        hits: Sequence[RetrievedKnowledge],
        *,
        id_offset: int = 0,
        budget_chars: int | None = None,
        # ``priority_object_ids`` are assembled before the rest and may carry a
        # tighter sub-budget.  It is one call, not two, because the ``relations:``
        # line is computed over this call's own evidence map: splitting the hits
        # across two calls silently drops every edge whose endpoints land on
        # opposite sides.
        priority_object_ids: Sequence[str] = (),
        priority_budget_chars: int | None = None,
        # Filled with why a hit got no key (folded into a cluster member's
        # key, or withheld for what it is); the context is unchanged by it.
        outcome: KnowledgeContextOutcome | None = None,
    ) -> tuple[str, dict[str, dict[str, Any]]]: ...
    def parse_anchors(
        self,
        answer: str,
        evidence_by_id: Mapping[str, Mapping[str, Any]],
    ) -> list[AnswerAnchor]: ...
    def citations_from(
        self,
        hits: Sequence[RetrievedKnowledge],
        valid_element_ids: set[str],
        label: str,
        *,
        notebook_id: str,
    ) -> list[Citation]: ...
    def tier_map(self, notebook_ids: Sequence[str]) -> dict[str, str]: ...


class RetrievalPort(Protocol):
    def replace_embedder(self, embedder: Any) -> None: ...
    def replace_notebook_languages(
        self, notebook_languages: dict[str, list[str]]
    ) -> None: ...
    def preload_scale_artifacts(
        self, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, int]: ...
    def retrieve_scored(self, notebook_id: str, query: str, types: Iterable[str] | None = None, w_keyword: float = W_KEYWORD, w_semantic: float = W_SEMANTIC, *, allowed_source_ids: Iterable[str] | None = None) -> list[RetrievedKnowledge]: ...
    def retrieve_relations_scored(self, notebook_id: str, query: str) -> list[RetrievedRelation]: ...
    def relations_with_names(self, notebook_id: str, relation_ids: list[str] | None = None) -> list[dict]: ...
    def federated_retrieve(self, active_notebook_id: str, query: str, types: Iterable[str] | None = None, w_keyword: float = W_KEYWORD, w_semantic: float = W_SEMANTIC, *, allowed_source_keys: Iterable[tuple[str, str]] | None = None) -> list[RetrievedKnowledge]: ...
    def retrieve_neighbors(self, notebook_id: str, object_id: str, edge_type: str | None = None, direction: str = "both") -> NeighborExpansion: ...
    def retrieve_elements(self, notebook_id: str, query: str, limit: int = 8, *, allowed_source_ids: Iterable[str] | None = None) -> list[RetrievedElement]: ...
    def federated_retrieve_elements(self, active_notebook_id: str, query: str, *, allowed_source_keys: Iterable[tuple[str, str]], limit: int = 8) -> list[RetrievedElement]: ...
    def ppr_retrieve(self, notebook_id: str, question: str) -> list[RetrievedChunk]: ...
    def exact_lookup_chunks(self, notebook_id: str, query: str) -> list[RetrievedChunk]: ...
    # In-document navigation (reasoning's ``browse_sections`` / ``read_section``).
    # ``notebook_id`` is the library that OWNS ``source_id`` (a mounted or peer
    # library's own id); a source outside the run's ceiling answers exactly like
    # one that does not exist: empty.  ``section_outline``: the source's
    # ``(chunk_id, section_path, navigation)`` rows in document order (bounded by
    # ``REASONING_SECTION_OUTLINE_MAX_ROWS``) and whether the scan was cut.
    # ``section_chunk_similarities``: per chunk id of that source, the max cosine
    # over the query texts' vectors ({} when vectors are unavailable).
    # ``section_chunks``: those chunks read back in document order, navigation
    # pages dropped, at most ``limit``, each scored against ``question``.
    def section_outline(self, notebook_id: str, source_id: str) -> tuple[tuple[tuple[str, str, bool], ...], bool]: ...
    def section_chunk_similarities(self, notebook_id: str, source_id: str, chunk_ids: Sequence[str], query_texts: Sequence[str]) -> dict[str, float]: ...
    def section_chunks(self, notebook_id: str, source_id: str, chunk_ids: Sequence[str], limit: int, question: str) -> list[RetrievedChunk]: ...
    # ``find_sources``' semantic leg: the ordinary chunk recall of ONE library
    # (``notebook_id`` owns the sources) restricted to ``allowed_source_ids``
    # before Top-K, ``recall`` candidates at most, behind the result-boundary
    # ceiling filter.  Returns ``(chunks, lane)``; ``lane`` is the recall lane
    # that ran: ``baseline`` (bounded brute force), ``ann`` or ``fts_degraded``
    # (lexical candidates only).  A federated caller calls it per library.
    def retrieve_chunks_in_sources(self, notebook_id: str, query: str, recall: int, allowed_source_ids: Sequence[str], *, peer: bool = False, narrowed: bool = False) -> tuple[list[RetrievedChunk], str]: ...
    # The raw-passage retrieval pair (reasoning's ``search_chunks`` channel).
    # Spelled here as well as on ``AskCandidatePort`` because reasoning reaches
    # them through its own ``RetrievalPort`` handle, not through the ask
    # candidate producer -- the two ports have different owners and the
    # coverage guard reads each one against its own live call sites.
    def retrieve_chunk_candidates(self, notebook_id: str, query: str) -> tuple[list[RetrievedChunk], list[str], np.ndarray | None]: ...
    def select_chunk_candidates(self, scored: list[RetrievedChunk], ids: list[str], matrix: np.ndarray | None, k: int, lambda_: float, *, active_notebook_id: str) -> list[RetrievedChunk]: ...
    # The lexical (FTS) half of the raw-passage surface, spelled here for the
    # same reason as the pair above: reasoning's first-round passage seed (graph
    # or not, since 2026-09-29) reaches it
    # through its own ``RetrievalPort`` handle (``ReasoningRetriever.
    # keyword_chunks``), while ask's chunk mode reaches the identical channel
    # through ``AskCandidatePort``. Two owners, two declarations.
    def keyword_chunk_candidates(self, notebook_id: str, keywords: str) -> list[RetrievedChunk]: ...
    # The KG-availability pair, spelled here as well as on ``AskCandidatePort``
    # for the same reason as the raw-passage pair above: reasoning decides
    # whether a graph is in scope through its own ``RetrievalPort`` handle
    # (``reasoning_retrieval.kg_in_scope_for``), not through the ask candidate
    # producer. Declaring it is what lets that call site be a plain attribute
    # call instead of a ``getattr`` probe with a catch-all fallback.
    def has_kg(self, notebook_id: str) -> bool: ...
    def any_base_has_kg(self, notebook_id: str) -> bool: ...
    def follow_chain(self, active_notebook_id: str, start_object_id: str, edge_type: str | None = None, target_object_id: str = "", direction: str = "out", max_fan_out: int = 8, max_results: int = 4) -> FollowChainResult: ...
    def node_context(self, notebook_id: str, object_id: str, *, allowed_source_ids: Sequence[str] | None = None, name_only: bool = False) -> dict[str, Any]: ...
    def runtime_dim(self) -> int: ...
    def in_batches(self, ids: Iterable[str], batch_size: int = 900) -> Iterable[list[str]]: ...
    def weak_support_relations(self, notebook_id: str, object_ids: Iterable[str]) -> list[GapRelationRow]: ...
    def cluster_map(self, notebook_id: str) -> dict[str, str]: ...
    def hydrate_chunk_candidates(
        self, candidate_ids: Iterable[str]
    ) -> tuple[list[dict[str, Any]], list[str], Any]: ...
    def hydrate_retrieval_contribution_chunks(
        self, notebook_id: str, actor_id: str, candidate_ids: Iterable[str]
    ) -> list[RetrievedChunk]: ...
    def community_queries(
        self, settings: Settings | None = None
    ) -> CommunityQueryPort: ...


class AskCandidatePort(Protocol):
    def notebook_languages(self, notebook_id: str) -> list[str]: ...
    def chunk_plan(self, notebook_id: str, queries: list[str]) -> "ChunkRetrievalPlan": ...
    def keyword_chunk_candidates(self, notebook_id: str, keywords: str) -> list[RetrievedChunk]: ...
    def exact_lookup_chunks(self, notebook_id: str, query: str) -> list[RetrievedChunk]: ...
    def retrieve_chunk_candidates(self, notebook_id: str, query: str) -> tuple[list[RetrievedChunk], list[str], np.ndarray | None]: ...
    def retrieve_chunk_candidates_multi(self, notebook_id: str, queries: list[str]) -> tuple[dict[str, RetrievedChunk], list[dict[str, RetrievedChunk]], list[str], np.ndarray | None]: ...
    def mixed_chunk_candidates(self, notebook_id: str, query: str, high_level: str, queries: list[str]) -> tuple[list[RetrievedChunk], str, dict[str, dict[str, object]], list[RetrievedKnowledge], int]: ...
    # merge_chunk_candidates was dropped from this port when #489's ask_service
    # rewrite removed its last port-mediated call site; the protocol-coverage
    # guard requires every declared member to have a live service/route call.
    def select_chunk_candidates(self, scored: list[RetrievedChunk], ids: list[str], matrix: np.ndarray | None, k: int, lambda_: float, *, active_notebook_id: str) -> list[RetrievedChunk]: ...
    # A finished report's cited items read back for a follow-up question; the
    # retrieval layer judges every reference under the run's installed ceiling.
    def restore_report_references(self, active_notebook_id: str, actor_id: str, cited: Iterable[CitedReportReference]) -> RestoredReportEvidence: ...
    # has_kg / any_base_has_kg moved to ``RetrievalPort`` when the KG-availability
    # fact got a single evaluation point (``reasoning_retrieval.kg_in_scope_for``,
    # which both ask's no-KG early exit and reasoning's graph gates read):
    # nothing reaches them through the candidate-producer seat any more, and the
    # protocol-coverage guard requires every declared member to have a live
    # service/route call -- same reason merge_chunk_candidates was dropped above.


@runtime_checkable
class ReasoningModelProvider(Protocol):
    def chat(self, workload_id: str) -> JsonChatClientPort: ...
    def configured(self, workload_id: str) -> bool: ...
    def parallelism(self, workload_id: str) -> int: ...


class ModelClientProvider(ReasoningModelProvider, Protocol):
    def rerank(self, workload_id: str) -> RerankClientPort: ...


class AskModelClientProvider(ModelClientProvider, Protocol):
    def primary_unconfigured(self) -> bool: ...


class ModelErrorSink(Protocol):
    def note_model_error(
        self,
        stage: str,
        error: Exception,
        *,
        workload_id: str,
    ) -> None: ...


class AssetMaintenancePort(Protocol):
    def sweep_orphan_assets(
        self,
        notebook_id: str,
        *,
        min_age_seconds: float = 0.0,
        waive_grace_if_no_tables: bool = False,
    ) -> dict[str, object]: ...


class OfflineMaintenanceBusyError(RuntimeError):
    """A second direct maintenance process could not claim the operator lock."""


# The facade carries chat/configured/parallelism, never rerank: rerank callers
# hold the runtime's model provider (``ModelClientProvider``), and
# ``ReasoningRetriever._chunk_rerank_client`` probes ``model_clients`` for
# ``rerank`` so the knowhow ``from_repository`` path, whose ``model_clients``
# is the facade, stays on MMR. Inheriting ``ModelClientProvider`` here would
# promise a method the facade must not grow (S2-A).
class FacadePropertyContract(ReasoningModelProvider, Protocol):
    settings: Settings
    storage_dir: Path
    retrieval: RetrievalPort
    maintenance: AssetMaintenancePort


class AskStreamPort(Protocol):
    def current_user(self) -> UserProfile: ...
    def start_ask_stream(
        self,
        notebook_id: str,
        payload: AskRequest,
        mode: "AskMode | None",
        *,
        user_id: str,
        attach_only: bool = False,
        submitted_via: StoredSubmittedVia = "",
    ) -> "queue.Queue[dict[str, object] | None] | None": ...


class NotebookRepository(IdentityReadRepository, NotebookAccessReadRepository, NotebookCatalogRepository, NotebookShareReadRepository, SourceRepository, KnowledgeReadRepository, SchemaRegistryRepository, KnowledgeGovernanceRepository, KnowledgeLifecycleRepository, IndexLifecycleRepository, AskStateRepository, ReportRepository, AskExecutionPort, FacadePropertyContract, Protocol):
    def close(self) -> None: ...


class BatchMaintenancePort(Protocol):
    """Backend-neutral maintenance surface consumed by offline batch workflows.

    Physical datastore conversions and fixture-only helpers deliberately do not
    belong here.  Implementations may delegate to stores/services, but callers
    must not know which SQL dialect is active.
    """

    def offline_maintenance_lock(self) -> ContextManager[None]: ...
    def resolve_owner_profile(self, owner: str | None) -> UserProfile | None: ...
    def resolve_notebook_owner_profile(
        self, notebook_id: str
    ) -> UserProfile | None: ...
    def all_notebook_ids(self) -> list[str]: ...
    def build_chunk_question_index(
        self,
        notebook_id: str,
        *,
        workers: int,
        force: bool = False,
        progress: Callable[[dict[str, int]], None] | None = None,
    ) -> dict[str, int]: ...
    def source_id_by_hash(self, notebook_id: str, digest: str) -> str | None: ...
    def user_source_ids_page(
        self, notebook_id: str, *, after_id: str = "", limit: int = 500
    ) -> list[str]: ...
    def user_source_title_rows_page(
        self, notebook_id: str, *, after_id: str = "", limit: int = 500
    ) -> list[dict[str, object]]: ...
    def source_has_kg(self, source_id: str) -> bool: ...
    def source_has_elements(self, source_id: str) -> bool: ...
    def source_is_user_visible(self, notebook_id: str, source_id: str) -> bool: ...
    def source_ids_missing_elements_page(
        self, notebook_id: str, *, after_id: str = "", limit: int = 500
    ) -> list[str]: ...
    # 测试观察点:旧批处理的抽取目标判据,用例拿来断言流水线目标集合(并断言生产不再调用旧查询)
    def kg_target_source_rows_page(
        self,
        notebook_id: str,
        *,
        after_id: str = "",
        limit: int = 500,
        retry_partial: bool = False,
    ) -> list[dict[str, object]]: ...
    # 测试观察点:旧批处理的抽取目标判据,用例拿来断言流水线目标集合(并断言生产不再调用旧查询)
    def count_sources_missing_kg(self, notebook_id: str) -> int: ...
    def paper_metadata_source_ids_page(
        self,
        notebook_id: str,
        *,
        after_id: str = "",
        limit: int = 500,
        include_existing: bool = False,
    ) -> list[str]: ...
    def ensure_paper_metadata_source(self, source_id: str, *, force: bool = False) -> str: ...
    def run_extraction(
        self, source_id: str, *, preserve_existing_until_complete: bool = False
    ) -> None: ...
    def set_source_status(
        self,
        source_id: str,
        status: str,
        *,
        summary: str | None = None,
        error_message: str = "",
    ) -> None: ...
    def missing_chunk_embedding_page(
        self,
        notebook_id: str,
        *,
        after_id: str = "",
        limit: int = 500,
        only_source_id: str | None = None,
    ) -> list[dict[str, object]]: ...
    def missing_element_embedding_page(
        self,
        notebook_id: str,
        *,
        after_id: str = "",
        limit: int = 500,
        only_source_id: str | None = None,
    ) -> list[dict[str, object]]: ...
    # 交互式 backfill 的「单次发现 → 按页主键 hydrate」对(审计批4修订):`_page` 的
    # keyset 在无 ANALYZE 的 SQLite 上每页都退化成整表主键区间扫,逐源分页因此比一次
    # 发现贵一个数量级;id 只有几十字节,发现一次全取回来、正文才按页取。
    def missing_chunk_embedding_ids(self, notebook_id: str, *, only_source_id: str | None = None) -> list[str]: ...
    # The Knowhow counterpart: one hidden source's chunks without a vector (the generic
    # discovery above leaves Knowhow sources out; they belong to knowhow_embedding).
    def missing_knowhow_chunk_embedding_ids(self, notebook_id: str, *, source_id: str) -> list[str]: ...
    def missing_element_embedding_ids(self, notebook_id: str, *, only_source_id: str | None = None) -> list[str]: ...
    def chunk_texts_by_ids(self, ids: Sequence[str]) -> list[dict[str, object]]: ...
    def element_texts_by_ids(self, ids: Sequence[str]) -> list[dict[str, object]]: ...
    def embed_chunks_batch(self, notebook_id: str, items: list[dict[str, object]]) -> int: ...
    def embed_elements_batch(self, notebook_id: str, items: list[dict[str, object]]) -> int: ...
    def embed_chunks_for_source(self, source_id: str) -> None: ...
    def backfill_node_embeddings(
        self,
        notebook_id: str,
        progress: EmbeddingProgress | None = None,
        tally: VectorFillTally | None = None,
    ) -> int: ...
    def count_missing_chunk_vectors(self, notebook_id: str) -> int: ...
    def count_missing_element_vectors(self, notebook_id: str) -> int: ...
    def count_missing_node_vectors(self, notebook_id: str) -> int: ...
    # What the KG backfills would still find (embeddable rows without a vector), read
    # from storage after a pass: the notebook-reembed legs' "remaining".
    def count_missing_embeddable_node_vectors(self, notebook_id: str) -> int: ...
    def count_missing_embeddable_relation_vectors(self, notebook_id: str) -> int: ...
    def mark_unified_kg_dirty(self, notebook_id: str) -> None: ...
    def has_scale_index(self, notebook_id: str) -> bool: ...
    def selected_source_graph_artifact_status(
        self, notebook_id: str
    ) -> dict[str, object]: ...
    def begin_source_index_backfill(
        self, notebook_id: str, *, force: bool = False
    ) -> dict[str, object]: ...
    def resume_source_index_backfill_batch(
        self, notebook_id: str, *, batch_size: int = 2000
    ) -> dict[str, object]: ...
    def mark_source_index_backfill_failed(
        self, notebook_id: str, failure_code: str
    ) -> None: ...
    def begin_chunk_element_backfill(
        self, notebook_id: str, *, force: bool = False
    ) -> dict[str, object]: ...
    def resume_chunk_element_backfill_batch(
        self, notebook_id: str, *, batch_size: int = 2000
    ) -> dict[str, object]: ...
    def mark_chunk_element_backfill_failed(
        self, notebook_id: str, failure_code: str
    ) -> None: ...
    def chunk_elements_indexed(self, notebook_id: str) -> bool: ...
    # 测试观察点:整表清空 / 单页重建反向索引,用例用来构造「回填进行到一半」的状态测续跑
    def clear_source_index(self, notebook_id: str) -> int: ...
    # 测试观察点:整表清空 / 单页重建反向索引,用例用来构造「回填进行到一半」的状态测续跑
    def backfill_source_index_batch(
        self, notebook_id: str, last_id: str, batch_size: int
    ) -> tuple[int, int, str]: ...
    def mark_source_index_backfilled(self, notebook_id: str) -> None: ...
    def source_fact_backfill_target_page(
        self, notebook_id: str, *, after_id: str = "", limit: int = 500
    ) -> list[str]: ...
    def source_index_backfilled(self, notebook_id: str) -> bool: ...
    def backfill_source_fact_batch(
        self,
        notebook_id: str,
        source_id: str,
        *,
        batch_size: int = 500,
        projection_version: int = 1,
        force: bool = False,
    ) -> dict[str, object]: ...
    def mark_source_fact_backfill_failed(self, source_id: str, code: str) -> None: ...


class SQLiteVectorConversionPort(Protocol):
    """Physical legacy-vector conversion that is meaningful only on SQLite."""

    def count_text_vector_rows(
        self, table: str, id_col: str, notebook_id: str | None
    ) -> int: ...
    def convert_text_vector_batch(
        self,
        table: str,
        id_col: str,
        notebook_id: str | None,
        batch_size: int,
        encode: VectorBatchEncoder,
    ) -> tuple[int, int]: ...


class SQLiteMaintenancePort(
    BatchMaintenancePort, SQLiteVectorConversionPort, AssetMaintenancePort, Protocol
):
    def delete_notebook_kg(self, notebook_id: str) -> dict[str, object]: ...
    def build_scale_index(self, notebook_id: str, on_stage: IndexStageProgress | None = None) -> dict[str, object]: ...
    def fold_scale_index_delta(self, notebook_id: str, _assume_locked: bool = False) -> dict[str, object]: ...
    def resolve_owner_profile(self, owner: str | None) -> UserProfile | None: ...
    def resolve_notebook_owner_profile(self, notebook_id: str) -> UserProfile | None: ...
    def all_notebook_ids(self) -> list[str]: ...
    def notebook_rows(self) -> list[dict[str, object]]: ...
    def source_id_by_hash(self, notebook_id: str, digest: str) -> str | None: ...
    def source_ids(self, notebook_id: str) -> list[str]: ...
    def set_sources_doc_type(self, notebook_id: str, doc_type: str) -> None: ...
    # 测试观察点:旧批处理的抽取目标判据,用例拿来断言流水线目标集合(并断言生产不再调用旧查询)
    def partial_kg_source_ids(self, notebook_id: str) -> set[str]: ...
    # 测试观察点:旧批处理的抽取目标判据,用例拿来断言流水线目标集合(并断言生产不再调用旧查询)
    def count_sources_missing_kg(self, notebook_id: str) -> int: ...
    def run_extraction(
        self, source_id: str, *, preserve_existing_until_complete: bool = False
    ) -> None: ...
    def set_source_status(self, source_id: str, status: str, *, summary: str | None = None, error_message: str = "") -> None: ...
    def latest_extraction_run(self, source_id: str) -> dict[str, object] | None: ...
    def seed_parsed_source(self, notebook_id: str, *, title: str, doc_type: str, file_name: str, file_path: str, elements: Sequence[Mapping[str, object]], status: str = "extracted") -> str: ...
    def seed_rule_object(self, notebook_id: str, *, payload: Mapping[str, object], evidence: Sequence[Mapping[str, object]], source_id: str) -> str: ...
    def invalidate_unified_cache(self, notebook_id: str) -> None: ...
    def sample_knowledge_objects(self, notebook_id: str, limit: int = 5) -> list[dict[str, object]]: ...
    def element_text(self, element_id: str) -> str | None: ...
    # ⚠ reference-only(审计批4):这两条无界 rows 声明**没有生产调用方**——它们把该
    # notebook/该源的每一行全文一次性物化进内存,大库上就是 GB 级。留着只因为它们是判据的
    # 参考实现(等价差分测试拿它们当基准)。生产要「缺哪些向量」走
    # ``missing_*_embedding_ids`` + ``*_texts_by_ids``(单次发现 + 按页主键 hydrate),
    # 离线 CLI 走 ``missing_*_embedding_page``。勿在生产接回。
    # 测试观察点:无界版缺向量判据,keyset 分页版按它做等价差分
    def missing_chunk_embedding_rows(self, notebook_id: str) -> list[dict[str, object]]: ...
    # 测试观察点:无界版缺向量判据,keyset 分页版按它做等价差分
    def missing_element_embedding_rows(self, notebook_id: str) -> list[dict[str, object]]: ...
    def missing_chunk_vector_source_ids(self, notebook_id: str) -> list[str]: ...
    def missing_element_vector_source_ids(self, notebook_id: str) -> list[str]: ...
    def embed_elements_batch(self, notebook_id: str, items: list[dict[str, object]]) -> int: ...
    def embed_chunks_batch(self, notebook_id: str, items: list[dict[str, object]]) -> int: ...
    def embed_chunks_for_source(self, source_id: str) -> None: ...
    def chunk_and_embed_source(self, source_id: str) -> None: ...
    def embed_objects_batch(self, notebook_id: str, items: list[dict[str, object]], progress: EmbeddingProgress | None = None, commit_every: int | None = None) -> int: ...
    def knowledge_object_payload_page(self, notebook_id: str, *, after_id: str = "", limit: int = 500, include_deprecated: bool = False) -> list[dict[str, object]]: ...
    def backfill_node_embeddings(self, notebook_id: str, progress: EmbeddingProgress | None = None, tally: VectorFillTally | None = None) -> int: ...
    def node_embedding_counts(self, notebook_id: str) -> tuple[int, int]: ...
    def count_missing_chunk_vectors(self, notebook_id: str) -> int: ...
    def count_missing_element_vectors(self, notebook_id: str) -> int: ...
    def count_missing_node_vectors(self, notebook_id: str) -> int: ...
    def count_chunks(self, notebook_id: str) -> int: ...
    def purge_kg_embeddings(self, notebook_id: str) -> None: ...
    def backfill_relation_embeddings(self, notebook_id: str, tally: VectorFillTally | None = None) -> int: ...
    def mark_unified_kg_dirty(self, notebook_id: str) -> None: ...
    def relations_with_names(self, notebook_id: str, relation_ids: list[str] | None = None) -> list[dict[str, object]]: ...
    def knowledge_context(self, notebook_id: str, hits: Sequence[RetrievedKnowledge]) -> tuple[str, dict[str, dict[str, object]]]: ...
    def load_scale_index(self, notebook_id: str, allow_stale: bool = False) -> ScaleIndexView | None: ...
    def has_scale_index(self, notebook_id: str) -> bool: ...
    def gold_knowledge_object_rows(self, notebook_id: str) -> list[dict[str, object]]: ...
    def kg_object_counts_by_notebook(self) -> dict[str, int]: ...
    def mark_source_index_backfill_failed(self, notebook_id: str, failure_code: str) -> None: ...
    def begin_chunk_element_backfill(self, notebook_id: str, *, force: bool = False) -> dict[str, object]: ...
    def resume_chunk_element_backfill_batch(self, notebook_id: str, *, batch_size: int = 2000) -> dict[str, object]: ...
    def mark_chunk_element_backfill_failed(self, notebook_id: str, failure_code: str) -> None: ...
    def chunk_elements_indexed(self, notebook_id: str) -> bool: ...
    # 测试观察点:整表清空 / 单页重建反向索引,用例用来构造「回填进行到一半」的状态测续跑
    def clear_source_index(self, notebook_id: str) -> int: ...
    # 测试观察点:整表清空 / 单页重建反向索引,用例用来构造「回填进行到一半」的状态测续跑
    def backfill_source_index_batch(self, notebook_id: str, last_id: str, batch_size: int) -> tuple[int, int, str]: ...
    def mark_source_index_backfilled(self, notebook_id: str) -> None: ...
    # Repeated explicitly because the frozen protocol-coverage contract
    # enumerates this concrete compatibility port's own dictionary.
    def sweep_orphan_assets(
        self,
        notebook_id: str,
        *,
        min_age_seconds: float = 0.0,
        waive_grace_if_no_tables: bool = False,
    ) -> dict[str, object]: ...


#: Agentic Memory P3 (B-Profile, T7) — bounded read size and the two
#: thresholds the deterministic inference job applies to what
#: ``AskStateStorePort.recent_user_ask_languages`` returns. Registered here,
#: module-level and beside the port they describe, the same placement as
#: ``RETRIEVAL_EXPERIENCE_BATCH_RUNS``/``AGENT_OBSERVATION_RING_MAX`` beside
#: their own ports rather than inside ``search_profile_job.py``: these
#: numbers describe the SHAPE of the read (how many rows, how sure a
#: majority has to be before the job trusts it), which is a property of the
#: read itself, not of whichever caller happens to invoke it.
#:
#: ``SAMPLE_LIMIT`` bounds the read; ``MIN_SAMPLES`` is the floor below which
#: the job writes nothing at all (a person's first few questions are not
#: enough evidence either way); ``MAJORITY_RATIO`` is how dominant one
#: language's share of the FULL bounded sample has to be before the job
#: calls it a "明确多数" rather than a toss-up it should stay silent about —
#: "other" counts in the denominator (it is real, sampled evidence that this
#: person's recent questions were not all clearly one language) but can never
#: itself be the winning candidate (``search_profile_job._WRITABLE_LANGUAGES``
#: is the closed ``("zh", "en")`` tuple the job may ever write). T9 fix round:
#: this docstring previously said "non-'other' sample", which described a
#: denominator the code has never actually computed — deliberately keeping
#: the full sample here means "other" rows dilute a real language's apparent
#: majority instead of being silently excluded from the count, the more
#: conservative of the two readings (see :func:`app.services.search_profile.
#: classify_ask_language`'s own docstring for the flip side of this same
#: choice, and ``test_search_profile_job.py`` for the boundary case this
#: keeps distinguishable from the excluded-denominator alternative).
#:
#: Exact values are registered in ``docs/product-and-api*.md`` only; these
#: names are the protocol boundary, not a deployment knob a config file
#: could raise (same registration rule as ``AGENT_OBSERVATION_RING_MAX``
#: above).
SEARCH_PROFILE_LANGUAGE_SAMPLE_LIMIT = 30
SEARCH_PROFILE_LANGUAGE_MIN_SAMPLES = 10
SEARCH_PROFILE_LANGUAGE_MAJORITY_RATIO = 0.7


# --- Task 22: Ask/answer/conversation/job/trace persistence ----------------
@runtime_checkable
class AskStateStorePort(Protocol):
    """The raw Ask durable-state store contract (Task 22).

    Identity is explicit — ``user_id`` comes from the caller and the store
    never reads the request ContextVar. Synchronous and streaming Ask both use
    ``begin_durable_job``, which opens ONE write transaction that creates or
    touches the conversation, mutates
    ``payload.conversation_id`` at the same point as baseline and inserts the
    running job row. Their engines then use ``prepare_turn_for_job``: it locks
    that exact conversation parent and accepts only the exact running job,
    returning ``None`` instead of invoking the legacy missing-parent fallback.
    Conversation-lifecycle operations lock the parent before non-locking job
    existence/status checks; final save is the only path that holds a job lock
    while acquiring the parent, so bulk deletion/cleanup must never take a
    job-row lock while holding the parent.
    ``finish_job`` performs only the terminal job-row
    transaction and returns its conversation id — the failed/cancelled empty-
    conversation cleanup stays a LATER ``cleanup_empty_conversation``
    transaction, orchestrated by the caller.  The raw ``append_trace`` raises
    on persistence failure; the fail-open log-and-continue policy stays with
    the facade coordinator (error_policies.json: append_ask_trace).
    """

    def prepare_turn(
        self,
        notebook_id: str,
        requested_conversation_id: str | None,
        question: str,
        user_id: str,
    ) -> PreparedAskTurn: ...
    def prepare_turn_for_job(
        self,
        job_id: str,
        notebook_id: str,
        conversation_id: str | None,
        user_id: str,
    ) -> PreparedAskTurn | None: ...
    def begin_durable_job(
        self,
        notebook_id: str,
        payload: AskRequest,
        mode: str,
        user_id: str,
        *,
        submitted_via: StoredSubmittedVia = "",
        output: StoredAskOutput = "answer",
        memory_access: bool = True,
    ) -> tuple[str, str]: ...
    def begin_or_attach_durable_job(
        self,
        notebook_id: str,
        payload: AskRequest,
        mode: str,
        user_id: str,
        *,
        submitted_via: StoredSubmittedVia = "",
        memory_access: bool = True,
    ) -> tuple[str, str, bool]: ...
    def find_job_for_client_request(
        self, user_id: str, client_request_id: str,
    ) -> dict | None: ...
    def ask_job_origin(self, job_id: str) -> dict | None: ...
    def ask_job_progress(self, job_id: str) -> dict | None: ...
    def append_trace(
        self,
        notebook_id: str,
        job_id: str,
        step: dict,
        user_id: str,
    ) -> None: ...
    def save_answer(
        self,
        notebook_id: str,
        conversation_id: str,
        question: str,
        response: AskResponse,
        user_id: str,
    ) -> str: ...
    def save_answer_for_job(
        self,
        job_id: str,
        notebook_id: str,
        conversation_id: str,
        question: str,
        response: AskResponse,
        user_id: str,
    ) -> str | None: ...
    def cancel_running_job(self, job_id: str, user_id: str) -> dict: ...
    def finish_job(
        self,
        job_id: str,
        status: str,
        *,
        answer_id: str = "",
        error: str = "",
    ) -> str | None: ...
    def cleanup_empty_conversation(self, conversation_id: str) -> None: ...
    # The notebook of an answer when ``owned_by`` is its author (the creator of
    # its conversation), else None (no conversation / no creator / someone
    # else's / unknown id). ``owned_by`` is required: there is deliberately no
    # variant that skips the author check. Behind
    # ``NotebookSharingService.user_owns_answer``.
    def answer_notebook_id(self, answer_id: str, *, owned_by: str) -> str | None: ...
    def answer_memory_source(self, answer_id: str) -> dict[str, Any]: ...
    # ``db=None``: the store reads on its own connection (a caller outside any
    # transaction that checked ownership via ``conversation_user_history``).
    def conversation_history(
        self, db: object | None, conversation_id: str, limit: int = 5
    ) -> str: ...
    # PR-C (T2) — the reasoning-followup rewrite's ONE read of prior turns.
    # Language-blind by construction: it returns the SAME text as
    # ``_conversation_histories(db, conversation_id, limit)[1]`` — the
    # member's own question lines, oldest -> newest, never an answer
    # ``conclusion`` and never a citation. Owns its own connection (no caller
    # ``db`` parameter) because, unlike ``conversation_history`` above, its
    # callers are outside any existing write transaction.
    #
    # Ownership predicate is byte-for-byte ``ensure_conversation``'s
    # continuation check (``id = ? AND notebook_id = ? AND created_by = ?`` /
    # the ``%s`` twin) — the conversation must belong to BOTH
    # ``notebook_id`` and ``user_id``. A mismatch on either, or a
    # ``conversation_id`` that does not exist, returns ``""`` and never
    # raises: this is a best-effort context read for a 422 gate, not an
    # existence check the caller should fail on.
    def conversation_user_history(
        self, notebook_id: str, conversation_id: str, user_id: str, limit: int = 5
    ) -> str: ...
    @staticmethod
    def read_trace(db: object, job_id: str) -> list: ...
    def ask_job_detail(self, job_id: str) -> dict: ...
    def ask_answer_detail(self, answer_id: str) -> dict | None: ...
    def guarded_ask_detail(
        self, job_id: str, *, actor_id: str, reader_id: str | None
    ) -> ContextManager[dict]: ...
    def get_conversation(self, conversation_id: str) -> ConversationDetail: ...
    def rename_conversation(self, conversation_id: str, title: str) -> None: ...
    def delete_conversation(self, conversation_id: str) -> None: ...
    def bulk_delete_conversations(
        self, notebook_id: str, older_than_days: int, user_id: str
    ) -> ConversationBulkDeleteResult: ...
    def submit_feedback(self, answer_id: str, payload: FeedbackRequest) -> FeedbackResponse: ...
    def recent_user_ask_traces(
        self,
        notebook_id: str,
        user_id: str,
        *,
        job_limit: int,
        step_limit: int,
    ) -> list[dict]: ...
    # ⚠ Agentic Memory P1 (T5) — the ONE read that crosses from "this notebook"
    # into "this member's own use of it", and therefore the one place in this
    # port where the ``user_id`` argument is a PRIVACY BOUNDARY rather than an
    # audit attribution.
    #
    # Both statements behind it carry ``created_by = ?`` IN THE SQL TEXT, the
    # trace statement included even though its job ids were already narrowed by
    # the first one: a redundant predicate costs nothing on an indexed column,
    # while a Python-side filter is one refactor away from being dropped by
    # someone who cannot see why it was there. ``memory_items.created_by`` is
    # the same rule for the same reason.
    # ``backend/tests/test_agent_profile_isolation_guard.py`` pins that
    # statically, in both backends.
    #
    # Bounded by BOTH arguments (most recent ``job_limit`` asks, at most
    # ``step_limit`` trace rows across them) and PROJECTED through
    # ``project_trace_step``: what comes back is the member's own question text
    # plus, per step, the action type / human summary / duration / one count.
    # Never an answer body, never Memory content, never evidence text.
    #
    # The member's GLOBAL asks that touched this notebook (a ``global_ask_jobs``
    # row whose ``resolved_notebook_ids`` contains it) are part of "this
    # member's own use of it" and are sampled too, under the same two bounds
    # and the same projection; that arm carries ``user_id = ?`` in its SQL text
    # (the global table's actor column), which the same guard pins.
    def recent_completed_ask_runs(
        self, *, job_limit: int, step_limit: int, notebook_id: str | None = None
    ) -> list[dict]: ...
    # ⚠ Agentic Memory P2 (T5) — the read on this port with NO ``user_id``,
    # and the only one. It feeds the retrieval-experience library: what that
    # library learns is "in this shape of question, this retrieval action pays
    # off", a statement about tactics that would be worthless if it could only
    # be drawn from one person's runs.
    #
    # ⚠ ``notebook_id`` (Agentic Memory P2, per-notebook partitioning) is the
    # PARTITION the caller is distilling for, not a tenancy check: ``None``
    # samples the whole deployment (the global partition's chain), a string
    # adds ``notebook_id = ?``/``= %s`` to the job statement so one library's
    # chain sees only its own runs. Global (cross-library) reasoning runs are
    # filed under the global partition ONLY: the ``None`` read samples them
    # alongside notebook runs, a partitioned read never does -- a federated
    # run's tactics describe no single library. Both callers are the same
    # distillation worker, and NEITHER of them gets a ``user_id`` — narrowing to a library
    # is a product decision about whose advice this is, narrowing to a person
    # is the thing this read must never be able to do. What comes back is
    # byte-identical in shape either way, because the projection below is
    # unchanged by the predicate.
    #
    # It therefore CANNOT borrow the safety argument of the two reads above,
    # and must not be mistaken for a relative of them. Theirs is a predicate in
    # the SQL text that decides WHOSE material a per-member product may quote.
    # This one's safety is the PROJECTION: the rows come back through
    # ``project_run_row``/``project_run_step``, which keep an opaque run id, a
    # closed-vocabulary engine mode, per step an action type / one count / one
    # duration, and — from the ``intent`` step alone — a situation made of
    # bools, small ints and closed enum values. No question, no summary, no
    # ``created_by``, no ``notebook_id``, no timestamp. That holds with the
    # partition predicate exactly as it held without one: the predicate picks
    # which runs are counted, it never widens what survives of a run. Nothing
    # that comes out of here can identify a person or a topic.
    #
    # ⚠ It must never appear in ANY of the agent-profile chains' port
    # allowlists. Both of those chains are defined by what they may NOT reach —
    # the base chain by "no member's usage at all", the overlay chain by "no
    # member's usage but its own owner's" — and a read with no user predicate
    # violates both by construction. ``test_agent_profile_isolation_guard.py``
    # pins that as a reverse guard (``GLOBAL_TRACE_READ_METHODS``).
    #
    # Bounded by BOTH arguments (``job_limit`` most-recent completed asks,
    # ``step_limit`` trace rows across them), exactly like
    # ``recent_user_ask_traces``, and for the same reason: one exhaustive
    # reasoning ask can carry a hundred steps.
    def recent_user_report_traces(
        self,
        notebook_id: str,
        user_id: str,
        *,
        report_limit: int,
        attempt_limit: int,
    ) -> list[dict]: ...
    # ⚠ Agentic Memory P2 (T4) — the SECOND read in this port whose
    # ``user_id`` argument is a PRIVACY BOUNDARY. It lives here, on
    # ``AskStateStorePort``, even though its SQL selects from ``reports`` — a
    # table this port otherwise has no business with — for exactly one
    # reason: this port already carries the ``created_by = ?``/``= %s``
    # static-guard wiring (``test_agent_profile_isolation_guard.py``'s
    # ``TRACE_READ_METHODS`` × the two ``ask_state_store.py`` files), and
    # ``test_the_base_allowlist_never_collides_with_ask_state_port_methods``
    # (Agentic Memory P1) already asserts this port's method-name set never
    # intersects the BASE chain's allowlist. Adding a ``report_store`` seat
    # instead would need a new port attribute, a new base-collision guard and
    # a new ``_STORE_PATHS`` entry — three more places this isolation could
    # be left unfinished on.
    #
    # ⚠ Attribution asymmetry, REGISTERED (Agentic Memory P2 plan, T4 拍板
    # 2/主 agent 裁决 Q5): a report's ``created_by`` is its ORIGINAL creator,
    # not necessarily the member whose retrieval this run is summarising — in
    # a shared notebook any writable member can (re)trigger generation of a
    # report someone else created (see
    # the report completed-observer's own actor projection). The
    # direction is deliberately the SAFE one: a member who reruns someone
    # else's report triggers their OWN overlay refresh (via
    # ``note_report_completed`` → ``bump_signal``) but that report never
    # enters the trigger's own sample here (its ``created_by`` is the
    # original author's id), so the refresh can legitimately come back empty
    # (``no_usage_sample`` — a normal terminal outcome, never an error)
    # rather than summarise a report the caller did not create. The
    # alternative (a ``reports.last_run_by`` column) is a new migration and a
    # new usage-data surface; P2 explicitly declined it.
    #
    # ⚠ Only ``status = 'done'`` reports are eligible — a failed or cancelled
    # report cannot say how this member searched, mirroring
    # ``note_report_completed``'s own gate (only fires on ``report_done``).
    #
    # ⚠ THIS SAMPLE CARRIES NO ZERO-HIT SIGNAL, ON PURPOSE (P2-T4 fix round,
    # spec review P1). The original design read ``attempted[j].new == 0`` as
    # "this direction came back empty" and folded it into ``usage_gaps``'
    # evidence. That reading does not hold, for four independent reasons —
    # all four have to be false for it to work, and each one alone is fatal:
    #
    #   * ``new`` counts KNOWLEDGE OBJECTS newly added to the run's SHARED
    #     candidate pool, not results for that direction. A direction that
    #     returned plenty of material already collected by an earlier
    #     direction scores 0.
    #   * a report seeds the pool with the SECTION QUESTION before running
    #     the confirmed directions, so overlapping directions score 0 by
    #     construction — which is most of them, since the directions of one
    #     section are by design about one topic.
    #   * a notebook with no knowledge graph scores 0 for EVERY direction,
    #     always: there are no KG objects to add.
    #   * chunk and element hits — the bulk of what most retrieval returns —
    #     are not counted by ``new`` at all.
    #
    # Reading it as "empty" would therefore write "this library has nothing
    # on X" into a member's PRIVATE, model-authored notes on the strength of
    # a counter that measures something else. Zero-hit evidence
    # (``zero_hit_steps`` / ``usage_gaps`` / ``empty_search_summaries``) is
    # consequently ASK-ONLY, exactly as it was before P2-T4; what this
    # sample feeds is ``retrieval_notes`` — HOW this member phrases their
    # research directions — which needs the wording, not an outcome.
    #
    # ⚠ ``failed: true`` is kept, but ONLY as a count of directions whose
    # execution errored. It is not a retrieval outcome either (a retrieval
    # that threw is not one that ran and found nothing); it exists so the
    # rendered sample can say how much of a report's direction list is
    # missing wording rather than silently listing fewer directions.
    #
    # Bounded by BOTH arguments (``report_limit`` most-recent ``done``
    # reports, ``attempt_limit`` attempt rows across them) and PROJECTED
    # through ``project_report_row``/``project_report_attempt``: what comes
    # back is the member's own report question plus, per confirmed
    # direction, that direction's own wording and whether it errored. Never
    # section markdown, never citations, never evidence text —
    # ``sections_json`` also carries full section prose per entry, so the SQL
    # does the ``$[*].attempted`` projection itself rather than pulling the
    # whole blob into Python.
    #
    # ⚠ ``attempt_limit`` truncation is NOT distinguishable from "this
    # report had no directions" in what comes back — the rows simply are not
    # there. The renderer must therefore never turn an empty ``attempts``
    # list into an assertion about the report (see
    # ``agent_profile_job.render_usage_block``); with the shipped defaults a
    # full sample overruns the cap routinely, so this is the common case,
    # not an edge one.

    def recent_user_ask_languages(
        self, user_id: str, *, limit: int
    ) -> list[dict]: ...
    # ⚠ Agentic Memory P3 (B-Profile, T7) — the THIRD read on this port whose
    # ``user_id`` argument is a PRIVACY BOUNDARY, and the narrowest
    # projection of the three. Every row it returns is EXACTLY
    # ``{"language": "zh" | "en" | "other"}`` — a closed three-value bucket
    # computed FROM the question text INSIDE the store (both backends call
    # ``app.services.search_profile.classify_ask_language`` on the row
    # before it leaves the SQL boundary), never the question text itself.
    # ``recent_user_ask_traces``/``recent_user_report_traces`` above both
    # cross this port's boundary carrying real question/direction wording —
    # safe there because their consumer (the private overlay block) renders
    # it back to the very same person who wrote it. This method feeds a
    # deterministic, ZERO-LLM inference job whose entire reason to exist is
    # to never see that text at all, anywhere outside the store, so the
    # classification happens on the near side of the read rather than the
    # far side.
    #
    # ⚠ Deliberately UNSCOPED BY NOTEBOOK — the SQL carries
    # ``created_by = ?``/``= %s`` and nothing else, unlike its two siblings
    # above which also take a ``notebook_id``. Their per-(notebook, user)
    # narrowing exists because what they write is a per-notebook overlay
    # block; a person's own spoken/written language does not change by
    # notebook, and narrowing this read to one notebook would only shrink
    # the sample for no privacy benefit — the isolation this method needs is
    # "this person, nobody else", which the ``created_by`` predicate alone
    # already gives it.
    #
    # ⚠ Reads ONLY ``status = 'done'`` jobs, mirroring
    # ``recent_completed_ask_runs``/``recent_user_report_traces`` above —
    # the trigger that drives this job (``note_ask_completed``) only fires
    # on an ask's successful-delivery path (see
    # ``AskExecutionCoordinator.start``'s ``worker()``), so a statement that
    # also matched cancelled/failed rows would disagree with what actually
    # produces a sample.
    #
    # Bounded by ``limit`` (``SEARCH_PROFILE_LANGUAGE_SAMPLE_LIMIT`` at the
    # call site): the ``limit`` most recent asks by
    # ``created_at DESC, id DESC`` — newest evidence of how a person
    # currently writes, not their oldest.
    #
    # ⚠ Both backends' ``ask_state_store.py`` pin this method into
    # ``TRACE_READ_METHODS`` (``test_agent_profile_isolation_guard.py``),
    # which statically scans its SQL text for the same ``created_by``
    # predicate token the two siblings above use — even though this method
    # belongs to NEITHER chain that guard file's layer one/two classify (it
    # feeds ``search_profile_job.py``, a module those two layers never scan
    # at all). Only layer three's "does the SQL literally carry the
    # predicate" check applies here, and it is exactly the check this method
    # needs: a Python-side filter reading ``row["created_by"] == user_id``
    # after an unscoped SELECT would look identical in every test that does
    # not specifically assert the predicate is IN THE SQL TEXT.


# Memory write/revision values are storage-neutral domain types.  The port
# remains consumer-owned and has no dependency on a concrete repository.
from app.models.memory import (  # noqa: E402
    MemoryRevision,
    MemoryWrite,
    SuggestionWriteResult,
)


@runtime_checkable
class MemoryStorePort(Protocol):
    def create_agent_profile(
        self, owner_id: str, name: str, description: str
    ) -> AgentProfile: ...
    def list_agent_profiles(
        self, owner_id: str, offset: int = 0, limit: int = 100,
        *, include_deleted: bool = False,
    ) -> list[AgentProfile]: ...
    def update_agent_profile(
        self, profile_id: str, owner_id: str, fields: Mapping[str, Any]
    ) -> AgentProfile: ...
    def delete_agent_profile(self, profile_id: str, owner_id: str) -> None: ...
    def create_agent_token(
        self, token_id: str, owner_id: str, agent_profile_id: str,
        token_hash: str, scopes: Sequence[str], default_notebook_id: str,
        notebook_ids: Sequence[str], expires_at: str | None,
        token_plain: str | None = None, allow_answer_links: bool = False,
    ) -> AgentTokenSummary: ...
    def list_agent_tokens(
        self, owner_id: str, offset: int = 0, limit: int = 100
    ) -> list[AgentTokenSummary]: ...
    def revoke_agent_token(
        self, token_id: str, owner_id: str
    ) -> AgentTokenSummary: ...
    # (revoked, plaintext) of the owner's own token; None = absent or foreign.
    def agent_token_secret(
        self, token_id: str, owner_id: str
    ) -> tuple[bool, str | None] | None: ...
    def update_agent_token_access(
        self, token_id: str, owner_id: str, scopes: Sequence[str],
        default_notebook_id: str, notebook_ids: Sequence[str],
        expires_at: str | None, expected: AgentTokenAccess | None = None,
        *, allow_answer_links: bool,
    ) -> AgentTokenSummary: ...
    def agent_token_auth_row(self, token_id: str) -> dict[str, Any] | None: ...
    def touch_agent_token(
        self, token_id: str, used_at: str, touch_before: str
    ) -> None: ...
    # 测试观察点:直写 Memory 行的构造点
    def insert_memory(self, write: MemoryWrite) -> MemoryRecord: ...
    def create_candidate_with_initial_revision(
        self, write: MemoryWrite, changed_by: str, reason: str
    ) -> MemoryRecord: ...
    def create_answer_with_initial_revision(
        self, write: MemoryWrite, changed_by: str, reason: str
    ) -> MemoryRecord: ...
    # Auto memory suggestions (design §4.2 step 8): one write transaction that
    # re-checks access, switch and claim under locks; raises
    # ``memory_suggest_contracts.SuggestionRevoked`` with nothing written.
    def create_suggestions_with_initial_revision(
        self, *, notebook_id: str, owner_id: str, claim_token: str,
        writes: Sequence[MemoryWrite], proposed_fingerprints: Sequence[str], now: str,
    ) -> SuggestionWriteResult: ...
    # §5.3 row 1: CAS the open suggestion bound to the answer to confirmed;
    # None = nothing to adopt (nothing written).
    def adopt_suggestion_from_answer(
        self, notebook_id: str, user_id: str, answer_id: str, *,
        fields: Mapping[str, Any], changed_by: str, reason: str,
    ) -> MemoryRecord | None: ...
    # §5.3 row 2 / D16: replace a dismissed suggestion with a plain save.
    def replace_rejected_suggestion_with_answer(
        self, write: MemoryWrite, changed_by: str, reason: str
    ) -> MemoryRecord: ...
    def memory_for_user(
        self,
        memory_id: str,
        user_id: str,
        *,
        live_only: bool = True,
        delete_window_now: Any = None,
    ) -> MemoryRecord: ...
    # 删除窗口期的两个本人记忆出口（导出、转移）读这些：窗口判定、单条读不到时
    # 的准确原因、按 id 分页的可转移 id 与其后剩余条数、一次只放一个的转移认领。
    def delete_window_state(
        self, notebook_id: str, user_id: str, *, now: Any
    ) -> str | None: ...
    def delete_window_failure(
        self, notebook_id: str, user_id: str, *, now: Any
    ) -> str | None: ...
    def delete_window_transferable_ids(
        self, notebook_id: str, user_id: str, *, now: Any,
        after: str | None = None, limit: int | None = None,
    ) -> list[str]: ...
    def delete_window_transferable_count(
        self, notebook_id: str, user_id: str, *, now: Any, after: str | None = None
    ) -> int: ...
    def delete_window_transfer_claim(
        self, notebook_id: str, user_id: str
    ) -> ContextManager[bool]: ...
    def memory_row_exists(self, memory_id: str) -> bool: ...
    def transition(
        self, memory_id: str, user_id: str, expected: set[str], target: str
    ) -> MemoryRecord: ...
    def list_memories(
        self, user_id: str, *, notebook_id: str | None, status: str | None,
        origin: str | None, query: str, offset: int, limit: int,
    ) -> PaginatedMemories: ...
    # Unadopted system suggestions are not links (design §5.3).
    def answer_memory_links(
        self, notebook_id: str, user_id: str, answer_ids: Sequence[str]
    ) -> dict[str, str]: ...
    # One read: {"links": <as answer_memory_links>, "states": {answer_id:
    # {memory_id, status, suggested}} with drafts included}.
    def answer_memory_link_rows(
        self, notebook_id: str, user_id: str, answer_ids: Sequence[str]
    ) -> dict[str, dict]: ...
    def memory_by_answer(self, user_id: str, answer_id: str) -> MemoryRecord | None: ...
    def memory_by_agent_request(
        self, user_id: str, notebook_id: str, agent_profile_id: str | None,
        client_request_id: str,
    ) -> MemoryRecord | None: ...
    def agent_profile_belongs_to(self, agent_profile_id: str, user_id: str) -> bool: ...
    # 测试观察点:直写 Memory 行的构造点
    def update_fields(
        self, memory_id: str, user_id: str, fields: Mapping[str, Any]
    ) -> MemoryRecord: ...
    def update_with_revision(
        self, memory_id: str, user_id: str, fields: Mapping[str, Any], *,
        expected: set[str], changed_by: str, reason: str,
    ) -> MemoryRecord: ...
    def transition_with_revision(
        self, memory_id: str, user_id: str, expected: set[str], target: str, *,
        fields: Mapping[str, Any] | None, changed_by: str, reason: str,
        resync_children: bool = False,
    ) -> MemoryRecord: ...
    def delete_memory(self, memory_id: str, user_id: str) -> None: ...
    def delete_memory_if_unchanged(
        self, memory_id: str, user_id: str, expected_revision: int | None
    ) -> bool: ...
    def bulk_delete_memories(
        self, user_id: str, memory_ids: Sequence[str]
    ) -> int: ...
    def delete_open_suggestions(
        self, user_id: str, memory_ids: Sequence[str]
    ) -> list[str]: ...
    # 测试观察点:修订历史观察点(生产不读修订列表)
    def revisions_for_user(
        self, memory_id: str, user_id: str
    ) -> list[MemoryRevision]: ...
    def embedding_revision(
        self, memory_id: str, item: MemoryRecord
    ) -> int | None: ...
    def replace_embedding(
        self, memory_id: str, expected_revision: int, model: str,
        vector: Sequence[float],
    ) -> bool: ...
    def mark_embedding_failed(
        self, memory_id: str, expected_revision: int, error: str
    ) -> bool: ...
    def memory_retrieval_rows(
        self, user_id: str, notebook_id: str, statuses: Sequence[str], query: str,
        *, lexical_limit: int, vector_limit: int,
        phrase_queries: Sequence[str] = (),
    ) -> list[dict[str, Any]]: ...
    def create_copy_with_initial_revision(
        self,
        write: MemoryWrite,
        source_memory_id: str,
        changed_by: str,
        reason: str,
        expected_source_revision: "int | None",
    ) -> MemoryRecord: ...
    def lock_promotion_memory_on(
        self,
        db: object,
        memory_id: str,
        candidate_notebook_id: str,
        *,
        require_live: bool = False,
    ) -> MemoryRecord: ...


class ReportSourceQueryPort(Protocol):
    """Bounded report corpus statistics and source-identity projection."""

    def report_source_rows(
        self, notebook_id: str, *, representative_limit: int = 20,
        distribution_limit: int = 32,
    ) -> dict[str, Any]: ...

    def report_source_identity_rows(
        self, source_ids: Sequence[str]
    ) -> list[dict[str, Any]]: ...


class ContentOverviewMemoryStorePort(Protocol):
    def notebook_content_overview(
        self, user_id: str, notebook_id: str, limit: int = 3
    ) -> dict[str, Any]: ...


class ContentOverviewKnowhowStorePort(Protocol):
    def knowhow_table_health_inputs(
        self, notebook_id: str
    ) -> list[dict[str, Any]]: ...


class NotebookTooLargeToCopyError(ValueError):
    """A notebook's copyable-row bound was exceeded at snapshot time. Lives here
    (neutral contract layer) so snapshot_copy_rows can raise it from the store
    without importing a service, while the service/route catch it (route → 409).
    Subclasses ValueError so callers catching ValueError keep working."""


@dataclass(frozen=True)
class CopyRowsOutcome:
    """What ``SharingStorePort.iter_copy_rows`` decided about the KG of the rows
    it streamed, in the same transaction: ``starts_dirty`` -- the Memory-aware
    statement set was used (the notebook holds a Memory source or is dirty), so
    a notebook built from these rows must start marked for a KG rebuild;
    ``clusters_dropped`` -- the notebook itself was dirty, so no cluster row was
    streamed; ``concept_seed_version`` -- the concept seed space of the
    notebook's published merge, the space the streamed cluster rows were built
    in (``None`` when no cluster row was streamed because they were dropped).
    The snapshot read tags its root row with the same decisions
    (``_copy_starts_dirty`` / ``_copy_concept_seed_version``); the streaming
    read reports them here instead."""

    starts_dirty: bool
    clusters_dropped: bool
    concept_seed_version: "int | None"


#: ``iter_copy_rows``'s per-table consumer: the table name and a lazy iterator
#: of row pages, to be consumed before the call returns.
CopyTableConsumer = Callable[[str, Iterator[list[dict]]], None]


class CopyRowsNotConsumedError(RuntimeError):
    """An ``iter_copy_rows`` consumer returned without reading every page of
    its table: the pages hold a cursor that must not outlive the store's
    connection (``app.repositories.copy_stream``)."""


@runtime_checkable
class SharingStorePort(Protocol):
    def owner_if_can_edit(self, notebook_id: str, user_id: str) -> str | None: ...
    def owner_if_can_admin(self, notebook_id: str, user_id: str) -> str | None: ...
    def collab_pulse_wanted(self, notebook_id: str, user_id: str) -> bool: ...
    def insert_activity(self, activity: Mapping) -> None: ...
    def list_recent_activity(self, notebook_id: str, limit: int) -> list[dict]: ...
    def purge_expired_activity(self, cutoff: str) -> int: ...
    def bind_insert_row(self, insert_row: Callable) -> None: ...
    @staticmethod
    def insert_row_values(db: object, table: str, data: dict) -> None: ...
    def user_can_access_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    def user_can_admin_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    def user_can_edit_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    def notebook_access_level(
        self, notebook_id: str, user_id: str
    ) -> NotebookAccess | None: ...
    def user_can_read_notebook(self, notebook_id: str, user_id: str) -> bool: ...
    # 镜像标记的读/写(SQLite v79 / PostgreSQL 0059)。读侧喂目标端写入围栏;
    # 写侧只有跨环境导入器用——它走 repository 层,刻意绕过服务层围栏。
    def notebook_sync_origin(self, notebook_id: str) -> str: ...
    def set_notebook_sync_origin(self, notebook_id: str, origin: str) -> None: ...
    def is_member(self, notebook_id: str, user_id: str) -> bool: ...
    def add_member(self, notebook_id: str, user_id: str) -> None: ...
    def remove_member(self, notebook_id: str, user_id: str) -> None: ...
    def list_members(self, notebook_id: str) -> list: ...
    # The copy closure streamed for an export: the snapshot's statement set
    # (same Memory-aware choice), paged, in one read transaction, without the
    # copy-size bounds. ``on_table`` is called once per closure table in
    # snapshot order; tables in ``skip_tables`` get an empty page iterator and
    # are not read. Raises ``KeyError`` for a missing or deleting notebook.
    def iter_copy_rows(
        self,
        notebook_id: str,
        *,
        on_table: CopyTableConsumer,
        skip_tables: frozenset[str] = frozenset(),
    ) -> CopyRowsOutcome: ...
    # A notebook import (``app.services.notebook_transfer.import_``) writes behind
    # the hidden sentinel ``status='importing'`` with ``sync_origin=''`` (the sync
    # importer's mirrors carry the same status with a non-empty origin, and no
    # method below ever touches them). ``updated_at`` is the heartbeat;
    # ``touch_import``/``publish_import``/``compensate_import`` answer ``False``
    # once the row is no longer this import's sentinel. ``validate_import`` raises
    # ``RuntimeError`` when a table's rows differ from what the import wrote or a
    # reference leaves the notebook; ``stale_import_ids`` lists sentinels whose
    # heartbeat stopped (the delete job store's ``request_delete_from_import``
    # reaps them). ``import_table_columns``: each table's column names here.
    def insert_import_sentinel(
        self, row: dict, *, starts_dirty: bool, concept_seed_version: "int | None" = None
    ) -> None: ...
    def touch_import(self, notebook_id: str) -> bool: ...
    def import_table_columns(self, tables: Sequence[str]) -> dict[str, frozenset[str]]: ...
    def validate_import(self, notebook_id: str, written: Mapping[str, int]) -> None: ...
    def publish_import(self, notebook_id: str, status: str) -> bool: ...
    def compensate_import(self, notebook_id: str) -> bool: ...
    def stale_import_ids(self, *, older_than_seconds: float) -> list[str]: ...


class LastGroupAdminError(RuntimeError):
    """把一个群组的最后一名组管理员降级/移除了。

    住在这一层(后端中性契约层)的理由与 `NotebookTooLargeToCopyError` 同款:两个
    `GroupStore` 都要在自己的写事务里抛它,而路由要 catch 它并映射成 409 —— store
    不能 import service/api,路由不能 import 某一个后端。
    """


class GroupOwnerProtectedError(RuntimeError):
    """An operation tried to demote, remove, or self-remove the current owner."""


class GroupOwnerRequiredError(RuntimeError):
    """A transaction-time recheck found that the actor is no longer owner."""


class GroupOwnerTransferTargetError(RuntimeError):
    """The requested new owner is not a current member of this group."""


class GroupGrantAlreadyExists(RuntimeError):
    """同一本笔记本上,同一个主体已经有一条授权边(UNIQUE 冲突)。

    刻意做成明确失败而不是幂等复用:两条边的 `role` 可以不同,静默返回既有行会让
    「我改成了管理」与「库里其实还是只读」这两件事在响应上长得一模一样。
    """


class GroupNotFoundError(RuntimeError):
    """写事务在**真正落库之前**复核时发现群组已不存在。

    路由层的前置检查(「这个组在不在」)与写入之间永远有一个窗口:并发的删组请求可
    以恰好落在中间。少了这条,SQLite 侧会撞 `group_members.group_id` 的外键约束抛
    `IntegrityError`(用户看到 500),PG 侧则在 `FOR UPDATE` 拿不到行之后继续往下走。
    store 在同一事务里复核并抛它,路由统一映射成 404。
    """


class NotebookNotFoundError(RuntimeError):
    """写事务在**真正落库之前**复核时发现笔记本已不存在(codex #519 R7 P2)。

    `GroupNotFoundError` 的**同类兄弟**,只是换了另一个外键父行:能力守卫
    (`require_notebook_capability("notebook:manage")`)与写事务之间同样有一个窗口,
    并发的删库请求可以恰好落在中间。少了这条复核,`INSERT INTO notebook_share_requests`
    会撞 `notebook_id` 的外键——SQLite 抛 `IntegrityError`、PG 抛 `ForeignKeyViolation`,
    两边都是未处理异常 → 用户拿到 **500**,而正确答案是 404。

    ⚠ 它复核的是**外键父行的存在性**,不是权限。权限那条轴由
    `NotebookManageRequiredError` 承担(判据见 `api/deps.py` 的裁决 P2-8:只有写
    `notebook_grants` 这类「授予他人访问权」的路径才做事务内权限复检)。两者不可互相
    替代:一个已经被删掉的库上,发起人的管理权判定本来就没有意义。

    路由映射成 **404**,与能力守卫拒绝时同一个状态码口径(不泄露存在性)。
    """


class NotebookIsPublicLibrary(RuntimeError):
    """点名共享(分享编辑 P1)的写事务在锁住笔记本行后发现它是公共知识库
    (`tier='base'`):公共库对所有人只读,不加编辑者。路由 → 409。"""


class CollaboratorTargetInvalid(RuntimeError):
    """要加成编辑者的人不存在、未启用,或就是库主本人。路由 → 400/404。"""


class NotebookHasEditors(RuntimeError):
    """发布为公共知识库(`set_tier('base')`)时这本库还有编辑者:判定写在那条
    UPDATE 自己的 `NOT EXISTS` 里(PD-8),与授予编辑者的 `FOR SHARE` 串行。
    路由 → 409「请先移除这本笔记本的编辑者」。"""


class NotebookDeletingAbortsMaintenanceError(RuntimeError):
    """一个 in-process KG 维护 pass（relink/unified rebuild）在下一个检查点
    读到 ``notebooks.status == 'deleting'`` ——批 3·W1 PR-3 §4.2 选项 A、
    §T-3.3 时序步骤 3。

    退出通道是既有的 ``except Exception: settle(..., "failed")``
    （`services/kg/maintenance_jobs.py` 的 `run_notebook_relink_job` /
    `run_unified_kg_rebuild_job`），不新开一条通道——这正是选项 A（检查点）
    相对选项 B（主动 abort 需要新建注册表）更便宜的地方。落点三处：
    `knowledge_lifecycle.py` 的 `relink_notebook_kg` 逐源循环、
    `rebuild_unified_kg` 的阶段边界 `_unified_rebuild_stage`（10 个阶段边界共用一处改动）、
    T-5a 的 `_drain_graph_rows_before_reset` 逐批检查点。

    第三个检查点（`buildkg-`/`rebuildkg-` 的批循环）不用这个类——那条路径走
    既有的 `KgExtractionRunControl.abort()` / `KgBuildAborted`。T-5a 的排水
    落点位于 `delete_notebook_kg` 内,而 rebuildkg- 恰好经它进入删除相位:
    `_run_notebook_kg_job` 在调用点就地把本异常翻译成与批循环检查点同形的
    `KgBuildFailure("notebook_deleting", …)` / `KgBuildAborted`,保证同一个
    用户动作在删除相位与批循环相位拿到同一份文案;其余调用方
    (maintenance facade / 离线脚本)沿用本类原有的 settle("failed") 通道。"""


class NotebookAlreadyDeletingError(RuntimeError):
    """删除 tombstone 的 CAS UPDATE 撞见该行已经处于 ``'copying'`` 或
    ``'deleting'`` ——不是「没找到」，是「找到了但不能再次转移」（批 3·W1 PR-3
    §T-2）。

    CAS 谓词是 ``status NOT IN ('copying','deleting')``（复用
    ``access_sql.NOTEBOOK_LIVE_SQL``，与 T-1 单点收敛同源），rowcount≠1 时
    需要区分两种原因：行根本不存在（`KeyError`，路由映射 404）、行存在但已经
    在 copying/deleting（本异常，路由映射 409）。`sweep_stale_copies` 误吞
    `deleting` 库的既有缺口正是没有这条区分（摸底 5）。"""

    def __init__(self, notebook_id: str) -> None:
        super().__init__(notebook_id)
        self.notebook_id = notebook_id


class NotebookPendingDeleteError(NotebookAlreadyDeletingError):
    """删除请求撞见这本库**已经在删除窗口里**（``status='pending_delete'``，
    ``app.domain.notebook_delete_grace``）：路由映射 409
    ``{"code": "notebook_pending_delete", "delete_after"}``，让主人的第二次点击
    看到「已安排删除、何时永久删除」，而不是笼统的「正在删除」。

    是 ``NotebookAlreadyDeletingError`` 的子类：所有只认父类的既有调用方（离线
    脚本、测试）行为不变。"""

    def __init__(self, notebook_id: str, delete_after: str) -> None:
        super().__init__(notebook_id)
        self.delete_after = delete_after


class NotebookDeleteDueError(RuntimeError):
    """撤销删除来得太晚：截止时刻已过（扫尾还没推进也算），或者这本库已经进入
    ``'deleting'``。路由映射 409 ``{"code": "notebook_delete_due"}``。"""

    def __init__(self, notebook_id: str) -> None:
        super().__init__(notebook_id)
        self.notebook_id = notebook_id


class DeleteWindowClosedError(KeyError):
    """导出 / 转移本人记忆时，这本库的删除窗口已经关闭（到期未推进，或已在
    ``'deleting'``、成员行还没被删）。路由映射 404
    ``{"code": "delete_window_closed"}``；删库阶段 3 删掉成员行之后自然退化为
    普通 404。``KeyError`` 的子类：没单独识别它的调用方仍按「不存在」处理。"""


class DeleteWindowTransferInProgressError(RuntimeError):
    """同一个人从同一本库发起的窗口转移已经在进行（另一个标签页、或上一页还没
    跑完）。两次同时跑会把同一条记忆复制两份，所以一次只放一个；路由映射 409
    ``{"code": "transfer_in_progress"}``。"""

    def __init__(self, notebook_id: str) -> None:
        super().__init__(notebook_id)
        self.notebook_id = notebook_id


class NotInDeleteWindowError(RuntimeError):
    """窗口转移端点用在了不在删除窗口里的笔记本上（存活的库照常用记忆页的转移）。
    路由映射 409 ``{"code": "notebook_not_pending_delete"}``。"""

    def __init__(self, notebook_id: str) -> None:
        super().__init__(notebook_id)
        self.notebook_id = notebook_id


class StaleLeaseFinalizeError(RuntimeError):
    """codex #659 R14 P2：phase 5 finalize 事务内的租栅撞见 rowcount=0 且作业
    行仍在——``cleanup_job_on`` 的 ``DELETE FROM notebook_delete_jobs WHERE
    id=? AND lease_token=?`` 没删到任何行，但那一行本身并未消失（另一个更
    晚的 worker 已经拿到新租、正在或已经接手这份作业），说明本次调用持有的
    是一个已经被偷走的旧租。

    这不是「作业行已经不存在」（那种情况是良性 no-op：某个更早的胜出者已经
    把 notebooks 行和这份作业的全部记账一起提交掉了，见 ``cleanup_job_on``
    自己的判别逻辑），而是「行还在、但已经换了主人」——finalize 绝不能在
    这种状态下继续提交。抛出本异常，让调用方 ``with self.database.
    write(...) as db:`` 的事务块整体回滚：本次 finalize 事务里已经暂存的
    ``DELETE FROM notebooks`` 等全部撤销，真正的持有者稍后会用自己的租重新
    走一遍完整的 finalize。"""

    def __init__(self, job_id: str) -> None:
        super().__init__(
            f"notebook delete job {job_id}: finalize fenced out — a new "
            f"owner already holds this job's lease"
        )
        self.job_id = job_id


class GroupAdminRequiredError(RuntimeError):
    """写事务在落库前复核时发现请求者已不是目标群组的组管理员。

    与 `GroupNotFoundError` 同源:授权边的双重条件在路由层查过一次,但「被移出组」
    与「被降级」都可以发生在那次查询与写入之间。真正承重的是写事务里的这一次复核。
    """


class GroupMembershipRequiredError(RuntimeError):
    """写事务在落库前复核时发现请求者已不是目标群组的**成员**(群组知识共享 P2-T3)。

    与 `GroupAdminRequiredError` 同源、只是轴更低一档:提交共享申请只要求是组成员(任意
    role),不要求组管理员。路由层查过一次「你在不在这个组里」,但「被移出组」可以发生在
    那次查询与写入之间——少了事务内这一次复核,一个刚被移出组的人仍能落一条**非成员**的
    待审批申请,而组管理员的审核队列里会出现一个已经不属于本组的人。

    路由把它映射成 **404**(与路由自己那次前置检查逐字同一个响应):群组维度的「看不见」
    口径是 404,非成员与「组不存在」不可区分。
    """


class GroupAdminShouldShareDirectlyError(RuntimeError):
    """提交共享申请的人**是目标组的组管理员**——他不该走审批流(codex #519 R8 P2)。

    审批流覆盖的是**另一半**入口:对库有管理权、但对目标组只是**普通成员**的人没有直接
    发边的权限,只能申请。组管理员分享进自己管理的组**永远走 `POST /notebooks/{id}/grants`、
    不经这张表**(设计 §4 决策 9,v49/v50 迁移的 docstring 也逐字写着这一条)。此前
    store 与路由的判据都只是「有没有成员行」,于是组管理员也能建出一条 pending 申请、
    再自己批准自己——**契约早就写明了,只是实现没兑现**。

    放行判据是**正向精确匹配** `role == 'member'`:组管理员与任何未知取值(含正向 shadow
    停车写进去的哨兵串)一律落进本异常,方向是 fail closed。

    路由映射成 **403** 并给一句**可操作**的说明(「直接共享给它即可」)。⚠ 这里刻意
    **不**套群组维度那套 404 遮蔽:他是这个组的管理员,组的存在性对他根本不是秘密,回一句
    「群组不存在」只会让他去查一个没有问题的组。
    """


class NotebookManageRequiredError(RuntimeError):
    """写事务在落库前复核时发现**发起人**已不再对这本笔记本拥有管理权。

    能力守卫(`require_notebook_capability("notebook:manage")`)与写事务之间永远有一个
    窗口,库主可以在中间撤掉发起人的管理边。**这个窗口不是每个写端点都要堵**——判据见
    `api/deps.py` 里「授予他人访问权的写入必须事务内复检」那条裁决:内容写入在窗口内落库
    只是普通竞态,而**创建持久授权状态**的写入会把访问权授予他人、效力超出发起人自身权限
    的存续,必须在同一写事务内复检并锁住发起人的笔记本侧权限。

    路由映射成 **403**:能走到这一步说明他刚刚还有管理权,库的存在性对他不是秘密。
    """


class ShareRequesterUnauthorizedError(RuntimeError):
    """批准时发现**申请人**已不再对那本笔记本拥有管理权(群组知识共享 P2-T3)。

    场景:Bob 经 `group_admins` 边对库 N 有管理权 → 提交「把 N 共享给 G1」的申请 →
    库主 Alice 撤掉 Bob 的管理边 → G1 的组管理员批准 → N 的读权发给整个 G1。Bob 早已
    失权、库主从未同意,而一条**活的**授权边就这样落库了。

    ⚠ 这条**推翻**了 codex #519 R2 那轮登记的「approve 不复检申请人当前 manage 权是刻意
    设计(异步审批语义)」(R4 裁决变更)。理由是本仓库最反复钉的那条原则:**授权在生效
    时刻实时判定、绝不缓存**——挂载边不是授权凭证、撤销即时生效;P1-T3b 也正是按它裁的
    公开报告页(创建时合法 ≠ 持续有效,创建者失去读权链接即 404)。审批把一次陈旧的检查
    兑现成一条活授权边,与这条原则正相反。而且批准这一刻**没有任何一方**在验「申请人现在
    还有没有权把它交出去」:组管理员验的是「我的组要不要这个库」,库主根本不在回路里。

    路由映射成 **409** 并给出可读原因,而不是静默失败——组管理员要看得懂为什么批不动。
    申请行**刻意保留**(不自动删):审计价值大于清理,组管理员可以自行驳回。

    `reject_share_request` **不做**这条复检:驳回是终止、不产生任何授权,失权申请人的
    申请当然可以被驳回。
    """


class ShareRequestAlreadyPendingError(RuntimeError):
    """同一 (笔记本, 群组) 上**别人**已经有一条待审批申请(群组知识共享 P2-T3)。

    幂等只对**同一个申请者**成立(codex #519 R3):一本库可以有多个管理权持有者(owner +
    组管理员),两个人先后对同一个组提交时,第二个人撞上
    `uq_share_requests_one_pending`。把第一个人的行原样返回给他,会让他的界面报成功、
    而 `list_my_share_requests` 里查不到、也撤不掉,那个组对他还永远显示「可申请」——
    一个说不通的三方矛盾。所以按申请者收窄:不是本人的就明确冲突。

    路由映射成 **409**,文案只说「已有一条待审批的申请」,**不点名申请者**——谁提的是
    别人的事,冲突本身已经足够解释为什么这次没提交成功。
    """


class ShareRequestNotPendingError(RuntimeError):
    """撤回一条**已被决定**(approved/rejected)的共享申请(群组知识共享 P2-T3)。

    撤回(`DELETE /notebooks/{id}/share-requests/{rid}`)只在 `status='pending'` 时允许:
    已审批/已驳回的申请是一个既成的决定,撤回它没有意义。store 在写事务内按**精确**
    状态匹配判定(`status == 'pending'` 才删),否则抛它,路由映射成 409。与
    `GroupNotFoundError` 分开:「这条申请不存在」是 404,「它在但已决定」是 409,两者
    对用户是完全不同的两件事。
    """


class ShareRequestNotebookNotLiveError(RuntimeError):
    """批准时申请仍 pending,但它那本笔记本不存活(`NOTEBOOK_LIVE_SQL` 之外)。

    实际只会遇到 `deleting`:库主刚发起删库,删除作业还没把这条申请级联掉,审核队列里它
    仍然在列。`copying` / `importing` 的库都是新建的,拷贝不复制申请表、同步不导入申请
    表,所以那两种状态上不会有现存申请——判据仍按 `NOTEBOOK_LIVE_SQL` 写,不单挑 deleting。

    不写授权边:那本库对任何读者都已不可见,批出去的边只会被删库级联清掉。申请行保留,
    删除完成时它随库一起消失(理论上删除若被回退、库回到可用状态,同一条申请照常能批)。

    路由映射成 **409** 而不是 404:申请**确实存在**、此刻就显示在组管理员的审核队列里,
    回「不存在或已被处理」与他眼前看到的相矛盾;「申请在、但当前状态不允许兑现」正是
    本文件 `ShareRequesterUnauthorizedError` 那一类 409 的形状。``status`` 用来挑文案。
    """

    def __init__(self, notebook_id: str, status: str) -> None:
        super().__init__(notebook_id)
        self.notebook_id = notebook_id
        self.status = status


@runtime_checkable
class GroupStorePort(FeatureGroupStorePort, Protocol):
    """群组 / 组成员 / 笔记本授权边的行持久化面。

    **不含任何授权判定谓词**:「谁能读这个 notebook」的唯一定义点仍是
    `repositories/*/access_sql.py`,本 store 只做 CRUD 与按主体 id 的直查。
    策略(谁能建哪一类组、双重条件的授权边创建)全在 `app/api/group_routes.py`。
    """

    def create_group(
        self,
        *,
        name: str,
        kind: str,
        description: str,
        created_by: str,
        is_public: bool = False,
    ) -> dict: ...
    def ensure_default_public_group(
        self, *, name: str, description: str = ""
    ) -> dict | None: ...
    def get_group(self, group_id: str, *, user_id: str = "") -> "dict | None": ...
    def user_group_role(self, group_id: str, user_id: str) -> "str | None": ...
    def list_groups_for_user(self, user_id: str) -> list[dict]: ...
    def list_all_groups(self, *, user_id: str = "") -> list[dict]: ...
    def list_members(self, group_id: str) -> list[dict]: ...
    def update_group(
        self,
        group_id: str,
        *,
        name: "str | None" = None,
        description: "str | None" = None,
    ) -> bool: ...
    def transfer_group_owner(
        self,
        group_id: str,
        *,
        new_owner_id: str,
        actor_id: str,
        actor_is_system_admin: bool = False,
    ) -> dict:
        """Atomically transfer owner to an existing member and promote them.

        ``created_by`` is never touched. The old owner remains an admin. The
        transaction locks/rechecks the group root so concurrent transfer,
        member removal, and role changes cannot leave an owner outside the
        membership set.
        """
        ...
    def delete_group(
        self,
        group_id: str,
        *,
        actor_id: "str | None" = None,
        actor_is_system_admin: bool = False,
    ) -> bool:
        """Delete the aggregate, transactionally rechecking owner when supplied."""
        ...
    def upsert_member(
        self, group_id: str, user_id: str, *, role: str, added_by: str
    ) -> str: ...
    def remove_member(self, group_id: str, user_id: str) -> bool: ...
    def get_invite_state(
        self,
        group_id: str,
        *,
        actor_id: str,
        actor_is_system_admin: bool = False,
    ) -> dict: ...
    def issue_invite(
        self,
        group_id: str,
        *,
        token: str,
        actor_id: str,
        actor_is_system_admin: bool = False,
        rotate: bool = False,
    ) -> dict:
        """Issue/reuse a link under the group root lock.

        The store rechecks that the actor is still a group admin in the same
        transaction that publishes the bearer capability. ``rotate`` replaces
        an existing token atomically; otherwise an existing token is reused.
        """
        ...
    def revoke_invite(
        self,
        group_id: str,
        *,
        actor_id: str,
        actor_is_system_admin: bool = False,
    ) -> bool: ...
    def join_by_invite(self, token: str, *, user_id: str) -> "dict | None":
        """Atomically resolve a live token and add ``user_id`` as a member.

        Existing membership is preserved byte-for-byte, making repeated link
        visits idempotent and preventing a link from demoting an administrator.
        ``None`` deliberately conflates unknown, revoked, and deleted links.
        """
        ...
    def find_user_by_username(self, username: str) -> "dict | None": ...
    def find_user_by_id(self, user_id: str) -> "dict | None": ...
    def list_grants(self, notebook_id: str) -> list[dict]: ...
    def create_grant(
        self,
        notebook_id: str,
        *,
        principal_type: str,
        principal_id: str,
        role: str,
        created_by: str,
        admin_user_id: str,
    ) -> dict:
        """插入一条群组授权边,并在**同一个写事务**里复核双重条件的群组那一半。

        ``admin_user_id`` 是发起者。store 在事务内复核「``principal_id`` 这个组还
        在」且「发起者仍是它的组管理员」,不成立分别抛 `GroupNotFoundError` /
        `GroupAdminRequiredError`。路由层那次前置查询只用来给出友好文案,**授权
        判定以这一次为准**——两次查询之间,组可以被删、发起者可以被移出或降级。

        **两个外键父行都要在同一写事务内复核**(与 `create_share_request` 同一条契约):
        笔记本已被并发删掉抛 `NotebookNotFoundError`(路由 → 404)。PG 侧不复核就是
        `notebook_grants.notebook_id` 的 `ForeignKeyViolation` → 500;SQLite 侧本来就
        不会 500(权限复核的两半都查不到 → `NotebookManageRequiredError`),补它是为了
        两个后端答同一句话(codex #519 R7 存疑项收口)。
        """
        ...
    def delete_grant(self, notebook_id: str, grant_id: str) -> bool: ...
    def list_group_shared_notebooks(
        self, group_id: str, *, include_admin_only: bool = True
    ) -> list[dict]: ...
    def delete_group_grants_for_notebook(
        self, group_id: str, notebook_id: str
    ) -> int: ...

    # --- 点名共享(分享编辑 P1):principal_type='user' 的授权边 ------------
    # `list_grants` / `delete_grant` 不再碰 user 行(只归库主在点名共享里管);两组
    # 端点合起来覆盖表内每一行(集合相等守卫在 API 层)。
    def list_user_grants(self, notebook_id: str) -> list[dict]: ...
    def list_editor_names(self, notebook_id: str) -> list[dict]: ...
    def user_grant_role(self, notebook_id: str, user_id: str) -> "str | None": ...
    def list_user_grants_for_owner(self, owner_id: str) -> list[dict]: ...
    def set_user_editor_grant(
        self, notebook_id: str, *, owner_id: str, target_user_id: str
    ) -> dict:
        """单写事务设编辑者:锁住存活且归 `owner_id` 的笔记本行(否则
        `NotebookNotFoundError`),公共库 `NotebookIsPublicLibrary`,目标无效
        `CollaboratorTargetInvalid`;返回 ``{grant, previous_role, changed}``,
        ``changed=False`` 表示本来就是编辑者(幂等,不该再发通知)。"""
        ...
    def delete_user_grant(self, notebook_id: str, user_id: str) -> bool: ...

    # --- 成员贡献审批流(群组知识共享 P2-T3) -----------------------------
    def create_share_request(
        self, notebook_id: str, *, group_id: str, requested_by: str
    ) -> dict:
        """新建一条共享申请;撞 `uq_share_requests_one_pending` 时**按申请者收窄**地幂等:
        既有 pending 是**本人**提的就原样返回(刷新页面重复提交是常见操作),是别人提的
        则抛 `ShareRequestAlreadyPendingError`(路由 → 409)——把别人的行返回给他会让
        「界面报成功、自查列表里没有、也撤不掉」三件事同时成立(codex #519 R3)。

        **两个外键父行都要在同一写事务内复核**:组已被并发删掉抛 `GroupNotFoundError`,
        笔记本已被并发删掉抛 `NotebookNotFoundError`(codex #519 R7 P2)——只复核其中一个
        等于把另一个的 FK 违例留成 500。`requested_by` 已不是该组成员抛
        `GroupMembershipRequiredError`——三条复核都在**同一写事务内**,路由层那次前置
        查询与写入之间的窗口足够让组被删、让库被删、让人被移出组(codex #519 R2 P2-1)。

        ``requested_by`` 必须是目标组的**普通成员**(`role == 'member'` 正向精确匹配):
        组管理员分享进自己管理的组永远走 `create_grant`、不经这张表,所以他落进
        `GroupAdminShouldShareDirectlyError`(路由 → 403 + 可操作说明)。这条同样是
        **事务内**判据而不只是路由前置检查——中间那个窗口足够让一个普通成员被提升成组
        管理员(codex #519 R8 P2)。

        冲突恢复期间那条 pending 又被决定/撤回时**重试一次插入**(此时部分唯一索引的
        谓词已不再覆盖它),绝不让原始的 DB 唯一违例冒成 500(codex #519 R3)。"""
        ...
    def list_pending_share_requests(self, group_id: str) -> list[dict]:
        """某个组的**待审批**申请清单(组管理员的审核队列)。`status='pending'` 精确匹配。"""
        ...
    def list_my_share_requests(
        self, notebook_id: str, *, requested_by: str
    ) -> list[dict]:
        """请求者本人对某本库发起过的全部申请(弹窗里回显「待审批 / 已驳回」)。"""
        ...
    def list_pending_share_requests_by_requester(
        self, requested_by: str
    ) -> list[dict]:
        """**我发起的、仍待审批的**申请,跨笔记本、不带 notebook 维度收窄(codex #519 R11)。

        与上面那条的区别是**授权轴**:那条按笔记本列(消费它的端点挂 `notebook:manage`),
        这条唯一的谓词是 `requested_by` —— 与撤回端点逐字相同的判据。裁决 P2-7 让撤回不要求
        笔记本管理权(否则失权申请人的申请既批不了也撤不掉),但申请人失权后就打不开那本
        笔记本、也就拿不到申请 id,那个口子形同虚设。只回 `status='pending'`(正向精确匹配)。
        """
        ...
    def approve_share_request(
        self,
        group_id: str,
        request_id: str,
        *,
        decided_by: str,
        decided_by_is_system_admin: bool = False,
    ) -> "dict | None":
        """批准:**同一写事务**内复核申请仍 pending + 组在 + `decided_by` 仍有审批资格
        + **`requested_by` 仍对该库有管理权** + 写 `(group, viewer)` 授权边(已共享则幂等
        复用)+ 状态置 approved、写 `decided_by`/`decided_at`。申请不存在或已被决定返回
        `None`(路由 → 404);申请仍 pending 但那本库不存活(`NOTEBOOK_LIVE_SQL` 之外,实际
        只有删除中)抛 `ShareRequestNotebookNotLiveError`(路由 → 409,不写边、申请保留);
        `decided_by` 已不是该组组管理员抛 `GroupAdminRequiredError`
        (路由 → 403);`requested_by` 已失去管理权抛 `ShareRequesterUnauthorizedError`
        (路由 → 409,申请行保留)。

        ``decided_by_is_system_admin`` 由**路由**传入,不在 store 里读 `users.role` 判定
        (store 不做身份解析)。它承载的是 `_require_group_admin` 的系统管理员运维旁路:
        系统管理员不必是组成员也能审批,所以事务内的复核判据是「本人是该组组管理员 **或**
        路由已证明他是系统管理员」。
        """
        ...
    def reject_share_request(
        self,
        group_id: str,
        request_id: str,
        *,
        decided_by: str,
        decided_by_is_system_admin: bool = False,
    ) -> "dict | None":
        """驳回:状态置 rejected + `decided_by`/`decided_at`。申请不存在或已被决定返回
        `None`。不写任何授权边。审批资格复核与旁路参数同 `approve_share_request`——驳回
        同样是组管理员对本组的决定,同一个 TOCTOU 窗口。"""
        ...
    def delete_share_request(
        self, notebook_id: str, request_id: str, requester_id: str
    ) -> str:
        """撤回:仅**申请者本人**、仅 `status='pending'` 可删。返回 `"deleted"`;不存在、
        不属于这本库、或不是本人提交的都返回 `"not_found"`(不泄露存在性);已决定抛
        `ShareRequestNotPendingError`。`requester_id` 不可省——能力守卫证明不了「这条申请
        是他提的」(codex #519 R1 P1)。"""
        ...


@runtime_checkable
class GovernanceStorePort(Protocol):
    @staticmethod
    def conflict_relation_count(
        connection: object, notebook_id: str, *, max_rows: int | None = None
    ) -> int: ...
    @staticmethod
    def conflict_relation_rows(
        connection: object, notebook_id: str, *, max_rows: int | None = None
    ) -> list[dict]: ...
    @staticmethod
    def promotion_candidate_identity(
        connection: object,
        candidate_id: str,
    ) -> dict[str, Any] | None: ...
    @staticmethod
    def delete_clusters(connection: object, notebook_id: str, object_type: str) -> None: ...
    @staticmethod
    def delete_pending_merges(connection: object, notebook_id: str, *, lock_ids: Sequence[str] = ()) -> None: ...
    def insert_clusters(self, connection: object, notebook_id: str, object_type: str, rows: object, now: str, *, concept_seed_version: int | None = None, concept_seed_override: frozenset = frozenset()) -> None: ...
    def insert_merge_candidate(self, connection: object, notebook_id: str, a: str, b: str, score: float, now: str, *, seed_version: int, id_prefix: str = "mc") -> None: ...
    @staticmethod
    def insert_pending_merge_rows(connection: object, rows: object, *, seed_version: int) -> None: ...
    @staticmethod
    def decided_seed_pairs_from(connection: object, notebook_id: str, *, seed_version: int | None) -> dict[frozenset, str]: ...
    @staticmethod
    def merge_decision_rows(
        connection: object, notebook_id: str, *, seed_version: int,
        include_pending: bool = False,
    ) -> list[dict]:
        """The decided rows (confirmed / rejected / deferred) minted in one
        concept seed space, ``[{id, key_a, key_b, status}]`` in id order —
        decision keys derived as in ``decided_seed_pairs_from``."""
        ...
    def apply_v1_decision_translation(
        self,
        connection: object,
        notebook_id: str,
        pairs: dict[str, list[tuple[str, str]]],
        expected: dict[str, tuple[str, str, str | None]],
        now: str,
        *,
        seed_version: int = 1,
    ) -> tuple[int, list[str]]:
        """Persist the recompute of v1 decisions into seed space 2 in the
        caller's transaction: per still-matching v1 row, the first pair in
        place, one inserted row per further pair. Returns (growth of the
        confirmed / rejected row count, translated row ids). With
        ``seed_version=2``, the same for the v2 rows a new override key moved
        (a ``None`` expected status is not checked)."""
        ...
    @staticmethod
    def drop_superseded_decisions(
        connection: object, notebook_id: str, pairs: Sequence[tuple[str, str]],
    ) -> tuple[int, int]:
        """One effective decision per seed pair of ``pairs`` (seed space 2) in
        the caller's transaction: rows weaker than the pair's strongest status
        (``kg_merge_seed.DECISION_STRENGTH``) are deleted. Returns (rows
        deleted, confirmed / rejected rows among them)."""
        ...
    # 测试观察点:整库候选对读取,有界版按它对照;用例也借它断言生产不再整库扫描
    @staticmethod
    def merge_candidate_pairs(db: object, notebook_id: str, statuses: object) -> list[Any]: ...
    @staticmethod
    def merge_candidate_pairs_for_canonicals(
        db: object, notebook_id: str, statuses: object, canonical_ids: object
    ) -> list[Any]: ...
    @staticmethod
    def merge_candidate_states_for_seeds(
        db: object, notebook_id: str, statuses: object, seeds: object
    ) -> list[dict[str, str]]:
        """Candidates with either side's EFFECTIVE seed in ``seeds`` (KG analysis
        F4's read-side status; effective seed = ``seed_x``, or the canonical id
        minus ``K-`` when empty — `decided_seed_pairs_from`'s derivation),
        ``{id, canonical_a, canonical_b, status, seed_a, seed_b, updated_at}`` in
        ``id`` order. Driven by this notebook's candidate slice
        (``idx_candidates_nb_status`` is the only index); the seed list only
        filters it, bound through ``id_binding``."""
    @staticmethod
    def pending_merge_names(
        connection: object, notebook_id: str, canonical_ids: Sequence[str]
    ) -> dict[str, str]:
        """``{canonical_id: canonical_name}`` of the published concept
        clusters among ``canonical_ids`` (one statement per call, one bounded
        point lookup per id, the first member row in member order); an id no
        published cluster row carries is absent. The caller batches."""
        ...
    @staticmethod
    def own_memory_duplicate_seed_rows(
        connection: object, notebook_id: str, object_type: str, viewer_id: str
    ) -> list[dict]:
        """Pass 1 of the owner's duplicate groups: ``viewer_id``'s own Memory
        objects of ``object_type`` in this notebook whose evidence cites only
        her own Memory sources there (the pairs ``merge_objects_in_transaction``
        lets her merge) -- live ones, and deprecated ones still carrying a merge
        record. Thin: ``{id, status, name}`` (plus ``payload`` for a procedure)
        in the order and ``name`` reading of ``duplicate_seed_rows``; the
        evidence test runs in the statement. Driven by her Memory sources;
        ``""`` returns nothing."""
        ...
    @staticmethod
    def own_memory_duplicate_member_rows(
        connection: object, notebook_id: str, object_ids: Sequence[str]
    ) -> dict[str, dict]:
        """Pass 2: ``{id: payload}`` for ids pass 1 returned, one statement with
        the ids bound through ``id_binding``."""
        ...
    @staticmethod
    def valid_object_ids(db: object, object_ids: object, *, exclude_memory_derived: bool = False) -> set[str]: ...
    @staticmethod
    def published_concept_seed_space(
        connection: object, notebook_id: str, *, override_keys: bool = True
    ) -> tuple[int, frozenset]:
        """``(concept seed version, override keys)`` of the notebook's
        published merge (no ``unified_kg_state`` row = ``CONCEPT_SEED_VERSION``,
        no override in space 1; ``override_keys=False`` reads the version
        alone), in the caller's transaction."""
        ...
    @staticmethod
    def sweep_orphan_clusters_page(
        db: object,
        notebook_id: str,
        after_object_type: str,
        after_member_object_id: str,
        limit: int,
    ) -> tuple[list[Any], int]:
        """One keyset batch of the orphan-cluster sweep: scan ``≤ limit``
        cluster rows after the ``(after_object_type, after_member_object_id)``
        cursor, delete whichever of them are orphans.

        Returns ``(page_rows, deleted_count)``. ``page_rows`` are the SCANNED
        keys in ``(object_type, member_object_id)`` order — the batch bound is
        on scanned rows, so the cursor advances over rows the batch did not
        delete, and ``deleted_count == 0`` must not be read as "sweep done"
        (a short page is what ends it)."""
        ...
    @staticmethod
    def incremental_cluster_rows(
        db: object, notebook_id: str, object_type: str
    ) -> list[Any]: ...
    @staticmethod
    def update_edge_review(
        connection: object, notebook_id: str, relation_id: str, status: str,
        *, actor_id: str | None = None,
    ) -> str:
        """Set ``review_status``, return the PREVIOUS value (R3 T-A3 P1-2) —
        callers use it to decide whether the review-queue count memos can
        carry-forward (verified<->pending) or must invalidate (either side
        'rejected'). Raises ``KeyError`` if the relation is not found in the
        notebook — or is derived from a Memory that is not ``actor_id``'s
        (M1: same answer as a missing id); allowed-status validation/error behavior is backend-specific
        and unchanged by this contract."""
        ...


@runtime_checkable
class IndexProjectionStorePort(Protocol):
    def bind_runtime_callbacks(
        self,
        *,
        connect: Callable,
        in_batches: Callable,
        ent_chunk_map: Callable,
        mention_extra_edges: Callable,
        vector_matrix: Callable,
    ) -> None: ...
    def version_signal(self, notebook_id: str) -> tuple[int, int, tuple, int]: ...
    def version_facts(self, notebook_id: str) -> list[Any]: ...
    def pipeline_identity(self, notebook_id: str) -> tuple[str, str]: ...
    def graph_rows(
        self,
        notebook_id: str,
        source_ids: Sequence[str] | None,
        *,
        synonym_edges: Any = None,
        as_arrays: bool = False,
    ) -> Any: ...
    def source_subgraph_signature(
        self, notebook_id: str, source_ids: Sequence[str], *,
        with_navigation: bool = False,
    ) -> tuple:
        """The scope's generation signature; with ``with_navigation`` the pair
        ``(signature, ((source_id, navigation_version), ...))`` -- the
        in-process snapshot cache's key. The navigation half is never folded
        into the signature, which on-disk partition manifests compare
        byte for byte (``source_subgraph_projection``)."""
        ...
    def source_subgraph_rows(
        self,
        notebook_id: str,
        source_ids: Sequence[str],
        limits: Mapping[str, int],
    ) -> Mapping[str, Any]: ...
    def source_graph_partition_rows(
        self, notebook_id: str, source_id: str
    ) -> Mapping[str, Any]: ...
    def embedding_matrix(
        self,
        notebook_id: str,
        table: str,
        id_column: str,
        object_ids: Sequence[str] | None = None,
    ) -> Any: ...
    def embedding_row_count(self, notebook_id: str, table: str) -> int:
        """Whole-notebook embedding row count — the upper bound the offline
        build's paged ANN feed sizes ``init_index(max_elements=...)`` with
        before it knows how many rows survive decoding."""
        ...
    def embedding_pages(
        self,
        notebook_id: str,
        table: str,
        id_column: str,
        page_rows: int = ...,
    ) -> Iterable[Any]:
        """Whole-notebook vectors as bounded ``(ids, matrix)`` pages —
        ``embedding_matrix(object_ids=None)`` without its one whole-notebook
        matrix. Concatenating the pages is element-identical to that call
        (same keyset scan, same ``build_matrix`` semantics carried across
        pages); the offline build consumes it so a page can be dropped the
        instant hnswlib has copied it.

        A LAZY generator on both backends. Consume it exactly once, by
        iteration — ``len()``, indexing or a second pass is a bug. It acquires
        and RELEASES a connection per page rather than holding one across its
        whole consumption, because its consumer builds an hnsw index between
        pages."""
        ...
    def chunk_sources_for_ids(
        self, notebook_id: str, chunk_ids: Sequence[str]
    ) -> dict[str, str]: ...
    def source_ids(self, notebook_id: str) -> list[str]: ...
    def visible_source_ids(
        self, notebook_id: str, source_ids: list[str]
    ) -> list[str]: ...


@runtime_checkable
class KnowhowStorePort(Protocol):
    def list_knowhow_tables(self, notebook_id: str) -> list[dict]: ...
    # Metadata only (id, hidden_source_id): no cell content, unlike the listing above.
    def knowhow_table_sources(self, notebook_id: str) -> list[dict]: ...
    def knowhow_enumeration_catalog(
        self, notebook_id: str, *, limit: int = 8, query: str = ""
    ) -> dict:
        """Return bounded table metadata plus aggregate collection coverage.

        The table list is capped by ``limit`` and never hydrates cells, code
        attachments, projection health, or source payloads.  Aggregate counts
        and sequence sums cover the whole notebook so callers can distinguish a
        complete selected table from a partial multi-table batch.  When
        ``query`` names a table, matching titles are placed first so an explicit
        target remains reachable even beyond the bounded catalog window.
        """
        ...
    def enumerate_knowhow_rows(
        self,
        notebook_id: str,
        *,
        table_ids: Sequence[str],
        cursor: Mapping[str, object] | None = None,
        page_size: int = 25,
        column_ids: Sequence[str] | None = None,
    ) -> dict:
        """Return one complete-set retrieval page without editor hydration.

        ``table_ids`` is required, deduplicated by the adapter, and hard
        capped at 8; ``column_ids`` is optional and capped at 8.  The default
        physical-row page is 25 and requests clamp to 50.  Results advance by
        the stable ``table_id, position, id`` cursor and expose per-table
        ``mutation_seq`` plus history-backed ``enumeration_seq`` catalog values
        so a service can reject concurrent content/row-identity edits without
        changing the projector's existing mutation-sequence semantics.
        """
        ...
    def get_knowhow_table(self, table_id: str) -> dict: ...
    def knowhow_table_id_by_title(self, notebook_id: str, title: str) -> str:
        """The id of the table named exactly ``title`` in ``notebook_id``, or
        ``""`` when none matches — a bounded point lookup on
        ``(notebook_id, title)``, never the health-aggregated
        ``list_knowhow_tables`` scan (row counts, projection status, cell
        activity, code inputs for every table in the notebook) that a title
        lookup has no use for.

        When more than one table shares the derived title (a user is free to
        rename tables to collide), the tie-break is the same one
        ``list_knowhow_tables`` already produces by construction — creation
        order (``created_at``, then ``id``) — so callers that used to take
        the first match out of the health-aggregated list see byte-identical
        results from this cheaper path.
        """
        ...
    def knowhow_table_columns(self, table_id: str) -> list[dict]:
        """A table's columns alone — ``id``/``name``/``role``/``position`` —
        never its rows or cells. Raises ``KeyError`` if the table is gone (the
        same contract ``get_knowhow_table`` uses), so a caller that only needs
        "does this table still exist, and what are its columns" (command
        catalog's apply, resolving a remembered target) never has to pay for a
        full row/cell hydrate just to find out.
        """
        ...
    def knowhow_table_title(self, table_id: str) -> str:
        """A table's current ``title`` alone. Raises ``KeyError`` if the
        table is gone, same contract as ``knowhow_table_columns``.

        Exists for the same reason ``knowhow_table_columns`` does: a caller
        that resolved a target table through a REMEMBERED id (command
        catalog's ``applied_table_id`` fast path) cannot assume the title it
        would DERIVE today still matches — the source's canonical title can
        drift mid-job (async paper-metadata backfill) or the table can have
        been renamed by hand between two calls — and must not pay for a full
        ``get_knowhow_table`` row/cell hydrate just to read one column.
        """
        ...
    def knowhow_table_notebook_id(self, table_id: str) -> str:
        """A table's owning ``notebook_id`` alone. Raises ``KeyError`` if the
        table is gone, same contract as ``knowhow_table_title``.

        Exists for command catalog's R20 (codex PR #412 review round 20)
        cross-notebook membership check on an INHERITED apply target
        (``_inherit_applied_table``): that check used to be a title
        round-trip (``knowhow_table_id_by_title(notebook_id, title) ==
        candidate_table_id``), but a table's title is not unique — when the
        candidate had been renamed to collide with an EARLIER, unrelated
        table in the same notebook, the by-title lookup's documented
        creation-order tie-break resolves to that earlier table instead, and
        a target that in fact still belongs to this notebook gets rejected.
        Reading the row's own ``notebook_id`` column directly sidesteps title
        collisions entirely.
        """
        ...
    def knowhow_anchor_existing_values(
        self, column_id: str, values: Sequence[str]
    ) -> set[str]:
        """Which of `values` already have a row in `column_id`'s anchor
        column — bounded to `values` (callers pass at most a page's worth),
        and indexed on `column_id` alone via the same normalized-anchor
        expression index the guarded-write anchor-membership check already
        relies on (migration 21 / PostgreSQL 0005). Never touches
        `knowhow_rows`: `column_id` already scopes to exactly one table, so
        this costs one indexed IN-lookup regardless of how many OTHER rows
        that table holds.
        """
        ...
    def create_knowhow_table(
        self, notebook_id: str, title: str, description: str, columns: list[dict],
        created_by: str = "",
        actor: str = "",
        origin: str = "user",
    ) -> str: ...
    def create_knowhow_table_with_rows(
        self,
        notebook_id: str,
        title: str,
        description: str,
        columns: list[dict],
        rows: Sequence[Sequence[str]],
        created_by: str = "",
        actor: str = "",
        origin: str = "user",
    ) -> str: ...
    def update_knowhow_cell(
        self, row_id: str, column_id: str, content_md: str,
        require_assets: Sequence[str] = (),
        actor: str = "",
        origin: str = "user",
    ) -> int: ...
    def update_knowhow_table_meta(
        self,
        table_id: str,
        title: str | None = None,
        description: str | None = None,
        actor: str = "",
        origin: str = "user",
    ) -> None: ...
    def set_knowhow_anchor_column(
        self, table_id: str, column_id: str | None,
        actor: str = "",
        origin: str = "user",
    ) -> str | None: ...
    def add_knowhow_column(
        self, table_id: str, name: str, kind: str, position: int | None = None,
        actor: str = "",
        origin: str = "user",
    ) -> str: ...
    def rename_knowhow_column(
        self, column_id: str, name: str, actor: str = "", origin: str = "user"
    ) -> None: ...
    def set_knowhow_column_kind(
        self, column_id: str, kind: str, actor: str = "", origin: str = "user"
    ) -> None: ...
    def delete_knowhow_column(
        self, column_id: str, actor: str = "", origin: str = "user"
    ) -> None: ...
    def add_knowhow_row(
        self, table_id: str, cells: dict[str, str], position: int | None = None,
        actor: str = "",
        origin: str = "user",
    ) -> str: ...
    def append_knowhow_rows(
        self, table_id: str, rows: Sequence[dict[str, str]],
        actor: str = "",
        origin: str = "user",
    ) -> list[str]: ...
    def append_knowhow_rows_skipping_existing_anchors(
        self,
        table_id: str,
        anchor_column_id: str,
        rows: Sequence[dict[str, str]],
        actor: str = "",
        origin: str = "user",
    ) -> dict:
        """``append_knowhow_rows``, but anchor-membership de-duplication and
        the insert share ONE write transaction — the membership check
        (js-trim normalized, same expression ``knowhow_anchor_existing_values``
        uses) is re-run under this method's own lock instead of trusting a
        caller's earlier, separately-locked read. Closes the window where an
        ordinary knowhow row/cell edit (not covered by the command catalog's
        own apply lock) lands between a caller's pre-read and a would-be
        separate append, double-inserting a command.

        Returns ``{"row_ids": {anchor_value: row_id}, "skipped_anchor_values":
        set[str]}`` keyed by NORMALIZED anchor value: for each input row, if
        its (js-trim normalized) value at ``anchor_column_id`` already has a
        row in this table OR was already claimed earlier in THIS batch, it is
        skipped (recorded in ``skipped_anchor_values``); a blank/missing
        anchor value has nothing to collide with and is always inserted.
        ``anchor_column_id`` must currently be ``table_id``'s anchor column
        (``role == 'anchor'``), re-verified under this same lock; raises
        ``ValueError`` if it is not. Empty ``rows`` and skip-everything
        batches are silent no-ops — no transaction opens (former) or nothing
        is recorded (latter), mirroring ``append_knowhow_rows``'s own
        empty-batch convention.
        """
        ...
    def delete_knowhow_row(
        self, row_id: str, actor: str = "", origin: str = "user"
    ) -> None: ...
    def delete_knowhow_table(self, table_id: str) -> dict: ...
    def set_knowhow_hidden_source(self, table_id: str, source_id: str, *, connection: object | None = None) -> None: ...
    def bump_knowhow_mutation_seq(self, table_id: str) -> int: ...
    def update_knowhow_cells(
        self, row_ids: list[str], column_id: str, content_md: str,
        require_assets: Sequence[str] = (),
        actor: str = "",
        origin: str = "user",
    ) -> int | None: ...
    def update_knowhow_cells_bulk_guarded(
        self, notebook_id: str, updates: list[tuple[str, str, str, str, str]],
        actor: str = "",
        origin: str = "user",
    ) -> dict[str, list[tuple[str, str]]]: ...
    def update_knowhow_cells_guarded_atomic(
        self,
        notebook_id: str,
        updates: list[tuple[str, str, str, str, str]],
        require_assets: Sequence[str] = (),
        anchor_column_id: str | None = None,
        expected_anchor: Sequence[str] | None = None,
        actor: str = "",
        origin: str = "user",
    ) -> dict[str, object]: ...
    def validate_cell_target(self, row_id: str, column_id: str) -> None: ...
    def upsert_knowhow_cell_code(
        self, row_id: str, column_id: str, code_text: str, language: str,
        updated_by: str, cell_content_hash: str,
        actor: str = "",
        origin: str = "user",
    ) -> str: ...
    def get_knowhow_cell_code(self, row_id: str, column_id: str) -> dict | None: ...
    def delete_knowhow_cell_code(
        self, row_id: str, column_id: str, actor: str = "", origin: str = "user"
    ) -> None: ...
    def list_knowhow_cell_code(self, table_id: str) -> list[dict]: ...
    def get_knowhow_row_location(self, row_id: str) -> dict | None: ...
    def insert_notebook_asset(self, notebook_id: str, filename: str, mime: str, size: int, created_by: str, source_id: str | None = None) -> str: ...
    def get_notebook_asset(self, asset_id: str) -> dict | None: ...
    # 测试观察点:来源资产行观察点(生产走 delete_source_asset_rows)
    def source_asset_ids(self, source_id: str) -> list[str]: ...
    def delete_source_asset_rows(self, source_id: str) -> list[dict]: ...


@runtime_checkable
class KnowhowTransferStorePort(Protocol):
    def snapshot_table(self, table_id: str) -> dict: ...
    def insert_transfer(
        self,
        payload: dict,
        expected_counts: dict,
        *,
        new_id: Callable[[str], str] | None = None,
        now: Callable[[], str] | None = None,
        actor: str = "",
        note: str = "",
    ) -> None: ...
    def delete_table_if_unchanged(
        self, table_id: str, expected_fingerprint: str | None
    ) -> bool: ...


@runtime_checkable
class QueryStorePort(Protocol):
    @staticmethod
    def count_rows(db: object, table: str, column: str, value: str) -> int: ...
    @staticmethod
    def knowledge_type_count_rows(
        db: object, notebook_id: str, statuses: tuple[str, ...],
        *, viewer_id: str | None = None,
    ) -> list[dict]: ...
    @staticmethod
    def knowledge_type_count_rows_for_sources(
        db: object,
        notebook_id: str,
        source_ids: list[str],
        statuses: tuple[str, ...],
    ) -> list[dict]:
        """``[{object_type, c}]`` for objects owned by the GIVEN sources.

        Generic by design: the collection catalog passes
        ``SourceStorePort.memory_source_ids`` to subtract private Memory from
        the enumeration denominator, and that single definition of "which
        sources are Memory" stays in one place instead of being re-spelled as
        a join predicate here.  Bounded and index-assisted on
        ``knowledge_objects(source_id)``; the id list is batched by the
        adapter.
        """
        ...
    @staticmethod
    def knowledge_type_count_rows_excluding_memory(
        db: object, notebook_id: str, statuses: tuple[str, ...]
    ) -> list[dict]:
        """``[{object_type, c}]`` for the notebook, MINUS the objects owned by
        its private Memory synthetic sources — the exclusion evaluated INSIDE
        the statement.

        Deliberately not expressible as ``knowledge_type_count_rows`` minus
        ``knowledge_type_count_rows_for_sources(memory_source_ids)``: that
        arithmetic reads three times with no shared snapshot (PostgreSQL runs
        each at READ COMMITTED), so a Memory created or deleted between them
        makes the subtrahend describe a different library than the minuend, and
        the shared-base understanding then carries a number derived from one
        member's private Memory.  The generic ``…_for_sources`` variant stays
        for the enumeration denominator, whose caller genuinely holds an
        arbitrary id list.

        Same cost class as ``knowledge_type_count_rows`` plus one primary-key
        probe into ``sources`` per counted row; not served from the counts
        memo, which knows nothing about sources.
        """
        ...
    @staticmethod
    def top_concept_names(
        db: object,
        notebook_id: str,
        statuses: tuple[str, ...],
        limit: int,
    ) -> list[tuple[str, int]]:
        """``[(canonical concept name, member count)]``, most-supported first.

        The one place a caller can learn WHAT this library's recurring concepts
        are called without hydrating objects: names are not a column on
        ``knowledge_objects`` (they live inside ``payload`` JSON), so the only
        materialized spelling is ``concept_clusters.canonical_name``.  Restricted
        to ``object_type='concept'`` for the reason ``largest_clusters`` is — a
        whole claim sentence is not a name — and the name is taken as
        ``MIN(NULLIF(canonical_name,''))`` because one ``canonical_id`` is not
        guaranteed to carry one spelling and a bare ``MIN()`` lets an empty
        string hijack the row.

        Objects owned by the notebook's private Memory synthetic sources are
        excluded BY THE STATEMENT ITSELF — a confirmed Memory is owner-private,
        and this result feeds a NOTEBOOK-SHARED prompt block, so a concept that
        exists only inside one member's Memory must not become part of what
        every member's agent "knows" about the library.  ⚠ The exclusion used
        to be an ``exclude_source_ids`` list the caller read separately and
        passed in; that read happens at a different instant than this query
        runs, and the window between them leaks CONCEPT NAMES — the one input
        here that is not a count — into a block every member reads.  There is
        no parameter for it any more, so there is no way to call this without
        the exclusion.

        Output is bounded by ``limit`` and ordered ``members DESC, name ASC`` so
        two runs over an unchanged library produce the same list.  ⚠ Bounded
        OUTPUT is not a cheap query: like ``UnifiedKgStorePort.largest_clusters``
        (same shape) the LIMIT truncates the result, not the scan — the
        notebook's ``concept_clusters`` rows are grouped in full.  This is
        deliberately NOT a request-path read; its only caller is the background
        understanding-consolidation chain, which runs at most once per threshold
        batch of source changes, i.e. strictly less often than the community
        precompute that already runs ``largest_clusters`` on every KG rebuild of
        the same notebook.
        """
        ...
    @staticmethod
    def knowhow_knowledge_type_rows(
        db: object, notebook_id: str, statuses: tuple[str, ...]
    ) -> list[dict]: ...
    def invalidate_knowledge_counts(self, notebook_id: str) -> None: ...
    def list_user_usage(self) -> list[dict[str, Any]]: ...
    def list_user_notebooks(self, user_id: str) -> list[dict[str, Any]]: ...
    def notebook_exists_for_owner(self, notebook_id: str, user_id: str) -> bool: ...
    def list_user_activity(
        self,
        user_id: str,
        *,
        activity_type: str | None = None,
        include_inaccessible_questions: bool = False,
        notebook_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        before_ts: str | None = None,
        before_id: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]: ...
    def notebook_analytics(self, notebook_id: str, *, viewer_id: str | None = None) -> NotebookAnalytics: ...
    def pending_actions_projection_rows(self, user_id: str) -> dict: ...
    def pending_delete_notices(
        self, user_id: str, *, now: Any, notebook_id: str | None = None
    ) -> list[dict[str, Any]]: ...
    def load_notebook_scale_facts(self, notebook_id: str) -> NotebookScaleFacts: ...
    def warm_open_path_caches(
        self, progress: Callable[[int, int], None] | None = None
    ) -> int: ...


@runtime_checkable
class ReportStorePort(ReportRepository, Protocol):
    def row_to_dict(self, row: object, *, full: bool) -> dict: ...


# Agentic Memory P1 (T2): the agent's per-notebook "understanding" — a
# handful of named text blocks plus one consolidation-chain status row per
# (notebook, owner). See ``docs/superpowers/specs/2026-08-18-agentic-memory-
# design.md`` §5 for the product shape; this store is deliberately consumer-
# free as of T2 (no route, no injection, no job wires to it yet).

AGENT_PROFILE_HISTORY_MAX = 20  # ring cap for agent_notebook_profile.history_json;
# the oldest before/after entry drops once a block accumulates more edits
# than this. Written by write_block/clear_block inside the SAME write
# transaction as the value change, as the transaction's LAST step.

AGENT_PROFILE_JOB_TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})

#: ``sweep_stale_on_start``'s fixed ``failure_reason``. ⚠ USER-FACING TEXT: it
#: reaches the screen through the understanding panel's job status, so it lives
#: here as one named constant rather than as a literal inside each backend's
#: SQL. Two copies of a Chinese sentence embedded in two SQL strings drift
#: silently — the panel would then show a different wording depending on which
#: backend the deployment runs, and neither copy is greppable from the UI side.
AGENT_PROFILE_RESTART_FAILURE_MESSAGE = "服务重启，整理未完成"

#: The consolidation job's own terminal ``failure_reason`` wordings (T4). ⚠ ALL
#: USER-FACING: they reach the screen through the same job-status field as the
#: sweep message above, so they live here as named constants for the same
#: reason — one greppable home per sentence, never a literal buried in a
#: service branch. Wording is deliberately about the ACTION the user asked for
#: ("整理"), never about the internal chain, workload or model plumbing.
AGENT_PROFILE_MODEL_UNAVAILABLE_MESSAGE = "模型未配置，无法整理"
AGENT_PROFILE_MALFORMED_MESSAGE = "整理结果不可用，已保留原有理解"
AGENT_PROFILE_INTERNAL_FAILURE_MESSAGE = "整理时出错，请稍后重试"
AGENT_PROFILE_INTERRUPTED_MESSAGE = "服务中断，整理未完成"
AGENT_PROFILE_SUBMISSION_FAILED_MESSAGE = "整理任务未能启动，请稍后重试"


def append_profile_history(
    history: list,
    before: object,
    after: str,
    origin: str,
    actor: str,
    at: str,
    revision: int,
) -> list:
    """Append one before/after entry to a block's history ring and keep it
    bounded at ``AGENT_PROFILE_HISTORY_MAX`` — the OLDEST entry drops first.

    ⚠ SINGLE SOURCE OF TRUTH for both backends. This is pure list arithmetic
    with no SQL in it, so the two stores share it instead of each carrying an
    identical private copy: the ring's DIRECTION (keep the newest, drop the
    oldest) is exactly the kind of detail a copy can invert while every
    existing test stays green — a store that kept the oldest 20 entries still
    returns 20 entries of the right shape. One implementation makes that
    class of divergence unrepresentable rather than merely tested-for.
    """
    entry = {
        "before": before,
        "after": after,
        "origin": origin,
        "actor": actor,
        "at": at,
        "revision": revision,
    }
    updated = [*history, entry]
    if len(updated) > AGENT_PROFILE_HISTORY_MAX:
        updated = updated[-AGENT_PROFILE_HISTORY_MAX:]
    return updated


#: How many of the member's most recent asks in ONE notebook the overlay chain
#: samples, and the hard ceiling on trace rows read across all of them. Two
#: numbers rather than one because they bound different things: a member can
#: have thousands of asks (so the ask count must be capped), and ONE exhaustive
#: reasoning ask can carry a hundred trace steps (so the step total must be
#: capped independently — 40 asks × "however many steps each happens to have"
#: is not a bound).
AGENT_PROFILE_TRACE_SAMPLE = 40
AGENT_PROFILE_TRACE_STEP_LIMIT = 600

#: Agentic Memory P2 (T4) mirror of the pair above, for the OTHER usage
#: sample the overlay chain reads: a member's own recently COMPLETED deep
#: reports in this notebook. Both numbers are smaller than the ask pair —
#: a report persists at most one ``attempted`` row per CONFIRMED retrieval
#: direction (never per model action, never per section-writing step), so
#: even an ``exhaustive``-depth report carries far fewer rows than one
#: exhaustive reasoning ask's trace.
AGENT_PROFILE_REPORT_SAMPLE = 10
AGENT_PROFILE_REPORT_ATTEMPT_LIMIT = 200

#: ``project_trace_step``, ``project_run_step`` and their shared narrowing
#: helpers/vocabularies (``clip_trace_text``, ``_step_detail_mapping``,
#: ``_bounded_id_list``, ``closed_value``, ``_list_len``, the ``SITUATION_*``
#: tuples) moved to ``app.domain.retrieval_experience`` (2026-08-23):
#: ``project_run_step`` is consumed both by repository adapters
#: (``ask_state_store.py``, both backends) and by
#: ``app.services.retrieval_experience_projection``, and repositories may not
#: import services. ``clip_trace_text``/``closed_value`` are imported back
#: here by name because the four ``project_*_row``/``project_report_attempt``
#: functions below stay in this module and reuse the same two budgets — see
#: that module's own docstring for the full argument.


def project_run_row(job_id: object, mode: object) -> dict:
    """One sampled completed ask, for the GLOBAL experience library.

    Agentic Memory P2 (T5). Compare ``project_ask_row`` directly: that one
    keeps the member's own question, their job status and a timestamp, because
    its product is readable only by that member. This one keeps an OPAQUE run
    id and a closed-vocabulary engine mode, and nothing else — no question, no
    ``created_by``, no ``notebook_id``, no timestamp.

    The run id is bookkeeping, not content: it is what lets one entry's
    provenance list de-duplicate runs it has already counted, which is why the
    distillation needs no cursor table. It never reaches a prompt (see
    ``ObservedRun`` in ``retrieval_experience_projection.py``) and it is never
    stored beside anything that would say whose run it was.
    """
    return {
        "run_id": str(job_id or ""),
        "mode": closed_value(mode, SITUATION_ASK_MODES),
        "steps": [],
    }


def project_ask_row(
    job_id: object, question: object, status: object, created_at: object
) -> dict:
    """One sampled ask, narrowed the same way and in the same one place.

    The question is the member's OWN question — the single most useful input
    the overlay has (``retrieval_notes`` is about how this person searches this
    library) — and it is also the only free text in the sample, so it is
    clipped here rather than at each call site.
    """
    return {
        "job_id": str(job_id or ""),
        "question": clip_trace_text(question),
        "status": str(status or ""),
        "created_at": str(created_at or ""),
        "steps": [],
    }


def _sample_recency_key(created_at: object) -> tuple:
    """Newest-first sort key over the two instant spellings the samples mix:
    ``ask_jobs.created_at`` (an ISO string on SQLite, a ``datetime`` rendered
    to ISO on PostgreSQL) and ``global_ask_jobs.created_at`` (ISO text with an
    offset on both). Parsed instants sort by absolute time; an unparsable one
    sorts last, never raises."""
    from datetime import datetime, timezone

    text = str(created_at or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return (0, 0.0)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (1, parsed.timestamp())


def merge_sampled_rows(rows: list, *, limit: int, created_at_of, id_of) -> list:
    """Newest-first merge of already-bounded samples from two tables, cut to
    ``limit``. Both arms were each limited to ``limit`` in SQL, so the merged
    head is exactly the ``limit`` newest rows across both."""
    ordered = sorted(
        rows,
        key=lambda row: (_sample_recency_key(created_at_of(row)), str(id_of(row))),
        reverse=True,
    )
    return ordered[: max(1, int(limit))]


def cap_sampled_steps(rows: list, *, step_limit: int, key: str = "steps") -> list:
    """Enforce one total step budget newest-first, in place: rows arrive
    newest first, so what falls off is the OLDEST row's tail -- the same
    property the single-table ``ORDER BY … LIMIT step_limit`` gave."""
    remaining = max(1, int(step_limit))
    for row in rows:
        steps = list(row.get(key) or [])
        row[key] = steps[:remaining] if remaining > 0 else []
        remaining -= len(row[key])
    return rows


def project_report_row(report_id: object, question: object, created_at: object) -> dict:
    """One sampled deep report, narrowed the same way as ``project_ask_row``.

    Agentic Memory P2 (T4). The report's own question is the same kind of
    input as an ask's own question — the member's own words about their own
    run, the single most useful free text the overlay can see — so it is kept
    and clipped through the same ``clip_trace_text`` budget. ``attempts``
    starts empty; the caller fills it from the report's persisted
    ``sections_json[i].attempted`` rows via ``project_report_attempt``.
    """
    return {
        "report_id": str(report_id or ""),
        "question": clip_trace_text(question),
        "created_at": str(created_at or ""),
        "attempts": [],
    }


def project_report_attempt(query: object, failed: object) -> dict:
    """One projected ``attempted`` row from a report's ``sections_json``.

    Agentic Memory P2 (T4). ``sections_json[i].attempted`` entries are
    ``{"query": str, "new": int, "tries": int, "failed"?: bool}``. Two of
    those four are kept, and WHICH two changed in the T4 fix round:

    * ``query`` — the direction's own wording, clipped through the same
      ``clip_trace_text`` budget as an ask's question. This is what the
      sample is FOR: ``retrieval_notes`` is a note about how this member
      phrases research, and a direction they confirmed is their phrasing.
      It is their own text about their own run, and the block it feeds is
      readable only by them — the same disclosure ``project_ask_row`` makes
      for the ask question.
    * ``failed`` — whether executing that direction errored. A count, not
      an outcome (see the port docstring).

    ``new`` is deliberately DROPPED. It counts knowledge objects newly added
    to the run's shared candidate pool, which is not the same thing as "this
    direction found something" — the port docstring enumerates the four
    independent ways that reading breaks. Keeping the field "just in case"
    would leave the wrong number one refactor away from being read as an
    outcome again.

    ``query``/``failed`` arrive in different native shapes depending on
    which backend's SQL produced them — SQLite's ``json_extract`` hands back
    ``str``/``None`` and degrades a JSON boolean to ``0``/``1``, PostgreSQL's
    ``->>`` text extraction hands back ``str``/``None`` — and this is the ONE
    place both are reconciled into the same ``{str, bool}`` pair, so a caller
    downstream (``summarize_usage``) never has to know which backend
    answered. Anything unrecognisable degrades to ``""``/``False`` rather
    than raising — the same tolerance ``project_trace_step`` has for a
    corrupt row shape.
    """
    if isinstance(failed, bool):
        f = failed
    elif isinstance(failed, int):
        f = bool(failed)
    elif isinstance(failed, str):
        f = failed.strip().lower() == "true"
    else:
        f = False
    return {"query": clip_trace_text(query), "failed": f}


@dataclass(frozen=True)
class AgentProfileClaim:
    """What a winning ``claim`` hands its run: the threshold snapshot AND the
    GENERATION token that proves which incarnation of the row it holds.

    Two values, one object, on purpose. They are an ``int`` and a ``str``, so a
    tuple would be positional and a caller passing them on in the wrong order
    would type-check, run, and silently settle the wrong generation with the
    wrong count — which is the exact failure class this token exists to close
    (Agentic Memory P2, the registered R4 ABA).
    """

    pending_signal: int
    token: str


#: ``settle``'s three outcomes. Two of them mean "the CAS did not land", and
#: telling them apart is the whole point of the tri-state: the caller's
#: revoked-overlay wipe must fire for one and MUST NOT fire for the other.
AGENT_PROFILE_SETTLED = "settled"
#: The job row is gone. Only member removal deletes it (``clear_job_rows``), so
#: any block this run wrote is revoked private data and gets wiped.
AGENT_PROFILE_SETTLE_GONE = "gone"
#: The row is there but belongs to a LATER claim (a different ``claim_token``,
#: or it already reached a terminal status). This run is void — and wiping here
#: would delete the blocks the NEW generation may have just written, which is
#: strictly worse than the ABA it would be trying to fix.
AGENT_PROFILE_SETTLE_SUPERSEDED = "superseded"
AgentProfileSettleOutcome = Literal["settled", "gone", "superseded"]


class AgentProfileClaimSuperseded(RuntimeError):
    """``write_block``'s ``claim_token`` no longer matches the chain's job row:
    this worker's claim was superseded (the row was deleted and recreated, or
    a later claim took the slot) while the run was in flight — typically
    inside its minutes-long model call.

    Deliberately NOT an ``AgentProfileRevisionConflict``. That one means "a
    concurrent writer changed this block", and the caller answers it by
    skipping that one label and keeping the rest of the run. This one means
    "the entire run is void", and a caller that lumped the two together would
    keep writing the remaining pre-removal blocks after the first one was
    refused."""

    def __init__(self, notebook_id: str, owner_id: str) -> None:
        super().__init__(
            "agent profile claim superseded: "
            f"{notebook_id}/{owner_id or '(base)'}"
        )
        self.notebook_id = notebook_id
        self.owner_id = owner_id


class AgentProfileRevisionConflict(RuntimeError):
    """``write_block``/``clear_block``'s ``expected_revision`` no longer
    matches the row's stored ``revision`` — a concurrent edit (another user,
    or the consolidation job) landed first, or (``expected_revision=0``) a
    concurrent writer already created the row. Mirrors the
    ``memory_revisions`` lesson: optimistic concurrency is a revision
    counter, never a timestamp — SQLite's second-granularity clock makes a
    timestamp CAS falsely agree on rapid successive edits. The caller
    re-reads the current block and either re-applies or surfaces a 409; this
    store never blind-overwrites."""

    def __init__(self, notebook_id: str, owner_id: str, label: str) -> None:
        super().__init__(
            "agent profile block revision conflict: "
            f"{notebook_id}/{owner_id or '(base)'}/{label}"
        )
        self.notebook_id = notebook_id
        self.owner_id = owner_id
        self.label = label


@runtime_checkable
class AgentProfileStorePort(Protocol):
    """Durable state for the agent's per-notebook "understanding":
    ``agent_notebook_profile`` (the blocks themselves) and
    ``agent_profile_jobs`` (one consolidation-chain status row per
    (notebook, owner), doubling as the threshold counter).

    Every read here is bounded on purpose. A block read is a primary-key-
    prefix query over at most TEN rows — the five app-layer labels for the
    shared base layer plus the same five for the one caller's overlay, which
    is exactly what ``read_blocks``' ``owner_id IN ('', ?)`` predicate spans —
    never a scan. A job read is a single primary-key
    point query. ``owner_id=''`` is the notebook's shared base layer; a
    non-empty ``owner_id`` is that one member's private overlay, and the
    ``owner_id`` predicate in ``read_blocks`` is baked into the SQL text
    itself — it is a privacy boundary, not a filter a caller could
    accidentally omit or apply after the fact in Python. Nothing in this
    store ever hands back another user's overlay row.
    """

    # ------------------------------------------------------------- blocks
    def read_blocks(self, notebook_id: str, owner_id: str) -> list[dict]: ...
    def read_block(
        self, notebook_id: str, owner_id: str, label: str
    ) -> dict | None: ...
    def write_block(
        self,
        notebook_id: str,
        owner_id: str,
        label: str,
        *,
        value: str,
        evidence: Sequence[Mapping[str, Any]],
        expected_revision: int,
        origin: str,
        actor: str,
        claim_token: str = "",
    ) -> dict:
        """Upsert one block inside a single write transaction: the
        value/evidence change and the ``revision`` optimistic-concurrency
        bump happen together, and the LAST step of that same transaction
        appends a bounded before/after entry to ``history_json`` (ring
        capped at ``AGENT_PROFILE_HISTORY_MAX``, oldest dropped first).

        ``expected_revision=0`` means "no row yet, this write creates it";
        any other value is compared against the stored ``revision`` and
        raises ``AgentProfileRevisionConflict`` on mismatch (including
        "someone else's write created the row first").

        A non-empty ``claim_token`` additionally requires — inside that SAME
        write transaction — that the chain's ``agent_profile_jobs`` row still
        carries this token, raising ``AgentProfileClaimSuperseded`` otherwise.
        That is what turns the consolidation job's pre-write "is the row still
        there?" probe from best-effort into atomic: the probe closes the
        minutes-long model call, and this closes the microseconds between the
        probe and the write, including the ABA case where the row was deleted
        and recreated in between (a bare existence check passes there; a
        generation check cannot).

        The default ``""`` means "no generation asserted" and is the user-facing
        edit path: a person editing their own block through the API holds no
        claim, and requiring one would make the token a second, wrong kind of
        lock."""
        ...
    def clear_block(
        self,
        notebook_id: str,
        owner_id: str,
        label: str,
        *,
        expected_revision: int,
        actor: str,
    ) -> dict:
        """Blank a block's value (and evidence) while KEEPING the row and its
        history — the opposite of ``clear_all``. Same CAS and same
        same-transaction history append as ``write_block``; raises
        ``KeyError`` if the block was never written (nothing to clear)."""
        ...
    def clear_all(self, notebook_id: str, owner_ids: Iterable[str]) -> int:
        """Delete every block row of these (notebook, owner) scopes outright —
        the "start this chain's understanding over" reset, not a per-block
        clear. Returns the row count deleted. No CAS: this is a full-scope
        wipe, not a single block's optimistic-concurrency edit.

        ``owner_ids`` is a collection (one element for one chain; a bare
        string is refused): removing N members at once is one write
        transaction, not N, and one member is the same delete with N=1."""
        ...

    # --------------------------------------------------------------- jobs
    def job_row(self, notebook_id: str, owner_id: str) -> dict | None: ...
    def bump_signal(self, notebook_id: str, owner_id: str, delta: int = 1) -> int:
        """Zero-scan primary-key upsert: increments (or creates at) this
        chain's ``pending_signal`` threshold counter and returns the new
        count. The row is created with ``status='idle'`` on first touch.

        ``delta`` must be non-negative (``ValueError`` otherwise). This
        counter is a monotone accumulator whose only legitimate decrement is
        ``settle(consumed=...)``, which is CAS'd on the chain being claimed;
        a negative bump would be an uncontrolled decrement racing whatever
        run is in flight."""
        ...
    def claim(self, notebook_id: str, owner_id: str) -> "AgentProfileClaim | None":
        """Take this chain's single-flight slot, returning the
        ``pending_signal`` SNAPSHOT observed at the moment of the claim plus a
        freshly minted generation token, or ``None`` when the slot was already
        taken.

        The row is created first if it does not exist (``INSERT OR IGNORE`` /
        ``ON CONFLICT DO NOTHING``), so a chain that was never signalled is
        claimable — that is what a manual "rebuild now" is, and it must not
        have to fake a threshold bump to get a slot. The CAS then moves
        ``status`` to ``'running'`` only when it was not already
        ``queued``/``running``, decided on the UPDATE's own rowcount and never
        on a prior read: two callers racing this method can never both get an
        int back.

        The same UPDATE resets the PREVIOUS run's leftovers
        (``failure_reason``, ``diagnostic``, ``blocks_written``,
        ``finished_at``) and stamps ``started_at``. Without that reset a
        successful run would keep displaying the last failure's reason.

        The snapshot is half the point of the return value: the run that holds
        the slot passes it back as ``settle(consumed=...)``, so signals that
        arrive WHILE it runs survive into the next round instead of being
        zeroed by a run that never saw them.

        The token is the other half. Every claim mints a NEW one and stamps it
        on the row, so "the row I claimed" and "the row that is here now" become
        distinguishable even when the second one has the same primary key: a
        member removed and re-added gets a row that is byte-identical in
        (notebook_id, owner_id) and starts over at ``runs=0``, which is why
        neither the key nor the run counter could serve as a generation. The
        holder passes the token to ``settle`` and ``write_block``, and both
        refuse to act on a row that no longer carries it.
        """
        ...
    def settle(
        self,
        notebook_id: str,
        owner_id: str,
        status: str,
        *,
        failure_reason: str = "",
        diagnostic: str = "",
        blocks_written: int = 0,
        consumed: int,
        claim_token: str,
    ) -> "AgentProfileSettleOutcome":
        """Move a claimed chain to a terminal status (``done``/``failed``/
        ``cancelled``), stamping ``finished_at`` and incrementing ``runs``.

        ``consumed`` is subtracted from ``pending_signal``, floored at zero
        (``max(0, pending_signal - consumed)``). EVERY terminal path passes the
        snapshot ``claim`` handed it — success, failure and interruption alike.
        That consumes exactly the signal the run was handed and LEAVES anything
        that arrived mid-run, so the next threshold check still sees those
        changes.

        Failure deliberately consumes too, and the reason is cost, not
        bookkeeping: a chain that keeps its signal on failure re-fires on the
        very next source change, so a provider returning malformed output would
        bill one model call per upload for as long as it stays broken. Charging
        the batch caps the chain at one call per threshold batch no matter what
        the provider does; a transient failure is picked up by the next batch of
        changes, or immediately by T6's manual rebuild. The one exception is a
        claim that never produced a run at all (a submit that raised before any
        worker existed): nothing looked at those signals, so that path passes
        ``0``.

        CAS'd on ``status IN ('queued','running')`` AND on ``claim_token``
        matching the caller's, so a settle racing a second settle for the same
        chain can only land once, and a settle from a SUPERSEDED claim cannot
        land at all.

        The three outcomes are the reason this is not a bool. ``"settled"`` is
        the CAS landing. When it does not land, the store re-reads the row
        INSIDE THE SAME TRANSACTION and reports ``"gone"`` (no row — only
        member removal deletes it) or ``"superseded"`` (a row is there, but it
        belongs to a later claim or already reached a terminal status). The
        caller acts on those two in opposite directions: ``"gone"`` triggers
        the revoked-overlay wipe, ``"superseded"`` must never — the newer
        generation may already have written blocks, and wiping them would be a
        worse bug than the ABA the token closes. A single ``False`` cannot
        carry that distinction, which is exactly how P1 ended up wiping on the
        wrong branch."""
        ...
    def sweep_stale_on_start(self) -> int:
        """Startup crash recovery: every ``queued``/``running`` row (there is
        no cross-process liveness for this in-process job) is force-settled
        to ``failed`` with ``AGENT_PROFILE_RESTART_FAILURE_MESSAGE``. Returns
        the row count swept.

        ``queued`` is defensive-only in P1: nothing writes that status today
        (``claim`` goes straight to ``running``). It stays in every CAS
        predicate and in this sweep so that a future queue-then-run split
        cannot leave rows that no guard recognises; T6/T7 deliberately do not
        render a queued state."""
        ...
    def clear_job_rows(self, notebook_id: str, owner_ids: Iterable[str]) -> int:
        """Delete these chains' status/threshold rows outright — the job-table
        counterpart of ``clear_all`` for the block rows (same ``owner_ids``
        contract: one write transaction for any number of owners).

        Agentic Memory P1 (T5 repair round). A removed member's overlay
        JOB row is exactly as much "unreadable data about a notebook they can
        no longer open" as the block rows ``clear_all`` already discards —
        it carries a ``pending_signal`` counter derived from that person's
        own activity, and a stale ``running``/``failed`` status would
        otherwise survive their removal and greet them with someone else's
        (or their own, stale) job state if they are ever re-added. Returns
        the row count deleted (at most one per owner — the primary key is
        ``(notebook_id, owner_id)``)."""
        ...


# ---------------------------------------------------------------------------
# Agentic Memory P2 (A / T5): the retrieval-strategy experience library,
# partitioned by notebook since SQLite v79 / PostgreSQL 0059 — one partition
# per notebook, plus the ``''`` global partition that predates the hop and
# still serves as every new library's cold-start fallback.
# ---------------------------------------------------------------------------

#: Hard ceiling on how many experience entries the GLOBAL partition
#: (``notebook_id = ''``) keeps. When it grows past this, the distillation run
#: evicts ascending by ``(adopted, support, updated_at)`` — unused entries
#: first, then thinly supported ones, and only then by age.
#:
#: The number is small on purpose and is a QUALITY bound, not a storage one.
#: Every read of this table is a bounded scan over one partition, and the
#: injection side scores every row it got back against the current situation in
#: memory; a library of tens of thousands of entries would not make the advice
#: better, it would make the top-k a lottery among near duplicates while
#: costing a scan on a hot path.
RETRIEVAL_EXPERIENCE_MAX_ENTRIES = 300

#: The same ceiling for ONE notebook's partition (``notebook_id`` non-empty).
#: Smaller than the global one because a single library's entries are drawn
#: from a single library's traffic: the shapes of question it sees are fewer,
#: so a bigger cap would buy near duplicates rather than coverage.
#:
#: ⚠ The TABLE total is therefore no longer bounded by one constant — it is
#: ``RETRIEVAL_EXPERIENCE_MAX_ENTRIES + this × (notebooks with traffic)``. That
#: is registered, not overlooked (design doc Sec 3): every read still narrows
#: to ONE partition through the v79 index, so no reader's cost grows with the
#: number of notebooks; only the table's disk footprint does.
#:
#: A protocol constant rather than an env knob, mirroring the global ceiling
#: above: ``scripts/merge_dbs.py`` trims a merged database to the same two
#: numbers offline, where no deployment configuration is loaded at all.
RETRIEVAL_EXPERIENCE_NOTEBOOK_MAX_ENTRIES = 100

#: How many opaque run ids ONE entry retains as provenance. This set is what
#: makes distillation idempotent: a run id already listed does not increment
#: ``support`` again, so re-reading an overlapping batch cannot inflate the
#: evidence behind an entry.
#:
#: ⚠ Its relationship with ``RETRIEVAL_EXPERIENCE_BATCH_RUNS`` is an
#: INVARIANT, not a coincidence: one batch must never carry more runs than one
#: entry can remember, or the ids evicted from the tail come back in the next
#: overlapping batch and get counted a second time. Pinned by
#: ``test_retrieval_experience_job.py``.
RETRIEVAL_EXPERIENCE_PROVENANCE_MAX = 60

#: How many completed asks ONE distillation batch reads. Bounded twice, like
#: the agent-profile trace sample: this count, and the step ceiling below (one
#: exhaustive reasoning ask can carry a hundred trace steps, so "N asks" alone
#: is not a bound).
RETRIEVAL_EXPERIENCE_BATCH_RUNS = 40
RETRIEVAL_EXPERIENCE_BATCH_STEPS = 600

#: Longest rationale accepted from the distillation model. Entries ride into a
#: bounded prompt block on the injection side, and a rationale is one sentence
#: of advice about how to search — not an explanation. Over-length is a
#: REJECTION of that one entry rather than a silent clip: a truncated sentence
#: of advice reads as confident and complete while having lost its qualifier.
RETRIEVAL_EXPERIENCE_RATIONALE_MAX_CHARS = 160


class RetrievalExperienceStorePort(Protocol):
    """Durable rows for ``retrieval_experiences`` — Agentic Memory P2's
    retrieval-strategy experience library, PARTITIONED BY NOTEBOOK since
    SQLite v79 / PostgreSQL 0059.

    ``notebook_id`` is a PARTITION KEY, not a tenancy column in the sense the
    rest of this file uses the word. ``''`` is the global partition (every row
    written before v79, and everything the deployment-wide distillation chain
    writes); a non-empty value is one notebook's own partition, shared by ALL
    of that notebook's members. There is still no ``created_by`` and no
    ``owner_id``: an entry belongs to a library, never to a person.

    ⚠ The safety argument is therefore still not "a predicate in the SQL
    text". Partitioning narrows who can see an entry, but what makes an entry
    safe to see at all is STRUCTURAL and lives one layer up, in what may become
    a row: the distillation input is projected to ``RunObservation`` — a frozen
    dataclass whose every field is an ``int``, a ``bool`` or a closed
    ``Literal``, with no free-text field anywhere in its reachable shape — so
    the model that writes ``rationale`` has never seen a question, an answer, a
    document title or an id. The partition id is passed to the store as a
    parameter and never reaches that projection. See
    ``app/services/retrieval_experience_projection.py`` and the privacy guard
    ``backend/tests/test_retrieval_experience_privacy_guard.py``.

    Every read here is bounded by construction: a primary-key point lookup, or
    a scan over ONE partition, whose row count is hard-capped at
    ``RETRIEVAL_EXPERIENCE_MAX_ENTRIES`` (global) or
    ``RETRIEVAL_EXPERIENCE_NOTEBOOK_MAX_ENTRIES`` (a notebook's own). The
    injection side scores the rows it got back in memory rather than asking the
    database to rank them — the situation similarity is a set overlap over
    closed enum values, which no index can answer.
    """

    def read_partition(self, notebook_id: str, limit: int) -> list[dict]:
        """ONE partition's entries, ordered by ``id``.

        ``notebook_id=""`` reads the global partition, and reads NOTHING else:
        a partitioned read is an equality predicate, never a prefix or a
        union. A caller that wants "this notebook's entries, then the global
        ones as a fallback" makes two calls and merges them itself, so the
        precedence between the two is decided where the product rule lives
        rather than buried in a store method.

        The ``limit`` bounds what comes BACK; the distillation's own eviction
        bounds how big a partition ever gets. ``ORDER BY id`` (the content
        hash) rather than by any counter — the caller ranks in memory, and a
        stable order makes two reads over an unchanged partition
        byte-identical, which is what lets the injection side memoise the
        result.

        ⚠ ``notebook_id`` must BE a string. ``None`` raises ``TypeError``
        rather than being read as the global partition: ``""`` is a real
        partition — the shared one — so coercing a lost id would silently
        serve one library's advice to another instead of failing. Same rule in
        ``evict_to_limit``; ``count`` is the one registered exception.
        """
        ...
    # 测试观察点:按 id 读一条检索经验的观察点
    def read_experience(self, experience_id: str) -> dict | None: ...
    def upsert_experience(
        self,
        experience_id: str,
        *,
        situation: Mapping[str, Any],
        action: str,
        polarity: str,
        rationale: str,
        provenance: Sequence[str],
        provenance_max: int,
        replace_conclusion: bool,
        notebook_id: str = "",
    ) -> dict:
        """Create or merge ONE entry, keyed by its content-addressed id.

        ⚠ ``experience_id`` is computed by the CALLER (from ``situation``,
        ``action`` and the PARTITION, via
        ``retrieval_experience_projection.experience_id``) and is never
        re-derived here. It is passed in rather than computed inside so the
        hash function has exactly one definition — the same one the injection
        side and the merge tool reason about.

        ⚠ ``notebook_id`` is written only on the INSERT branch, and the merge
        branch never UPDATEs it — but it does READ it, and a disagreement is
        an error. The id the caller computed already encodes the partition, so
        "this id exists, in a different partition" can only mean the caller
        derived the id and the column from different values. Both backends
        therefore raise ``ValueError("retrieval experience partition
        mismatch")`` before any statement mutates a row, and the surrounding
        write transaction rolls back, so a refused call leaves the table
        byte-identical. The column is read off the SELECT the merge branch
        already issues, so the check costs no extra round trip.

        The message carries no id on purpose: a content-addressed key is the
        hash of a situation fingerprint, and an exception string is a reported
        surface. What it does carry is enough — "these two inputs disagree" is
        a caller bug, and the caller knows which entry it was writing.

        ``situation`` is serialised here rather than by the caller, with sorted
        keys, so both backends store the same canonical text and a row read
        back re-canonicalises to the identical hash input. PostgreSQL stores it
        as ``jsonb``, which does not preserve key order or whitespace; sorting
        on the way in is what keeps "the id can be re-verified from the row"
        true on both backends.

        ⚠ ``provenance`` is NEWEST-FIRST: the only caller
        (``retrieval_experience_job.py``) builds it by absorbing rows from a
        query ordered ``created_at DESC``. Both backends reverse it, ONCE, at
        the top of this method, before it touches any trailing-slice logic —
        every truncation below assumes the tail of a list is the newest entry,
        and a caller-order mismatch there is exactly the bug this reversal
        closes (see either backend's docstring for the failure shape).

        Merge semantics, all inside ONE write transaction:

        * ``support`` grows by the number of ``provenance`` run ids that the
          stored provenance list does not ALREADY contain. That de-duplication
          is the whole reason distillation needs no cursor table: re-reading an
          overlapping batch of runs cannot inflate an entry's evidence.
        * the retained provenance list keeps the newest ``provenance_max``
          ids — genuinely, now: this is the sentence the reversal above exists
          to make true. Without it, an overlapping sequence of batches could
          evict runs from the MIDDLE of an entry's history instead of its
          oldest end, while still reporting a correct ``support`` count.
        * ``replace_conclusion`` decides whether the model's new
          ``polarity``/``rationale`` overwrite the stored ones (a Mem0-style
          UPDATE) or only the counters move (an ADD that landed on an entry
          that already existed).
        * ``updated_at`` moves ONLY when something actually changed. An
          otherwise-empty merge must not refresh the timestamp, because
          ``updated_at`` is the last tie-break of the eviction ordering — an
          entry that keeps being re-observed with no new runs and no new
          conclusion would otherwise be immortal.
        """
        ...

    def note_adopted(self, experience_ids: Sequence[str], delta: int = 1) -> int:
        """Increment ``adopted`` for the entries a run actually acted on.

        No consumer in T5 — the injection side (T6) is the only caller there
        will ever be. It ships with the store rather than later because
        ``adopted`` is the FIRST key of the eviction ordering: without a writer
        the column is constantly zero, and eviction silently degrades to
        ``(support, updated_at)``, which is a different policy from the one the
        migration documents. Returns the row count updated.
        """
        ...

    def evict_to_limit(self, max_entries: int, notebook_id: str = "") -> int:
        """Trim ONE partition to ``max_entries`` rows, ascending by
        ``(adopted, support, updated_at, id)``; returns the row count deleted.

        ⚠ Both the count and the delete are confined to ``notebook_id``. A
        whole-table trim would be a data-loss bug now rather than a policy
        choice: a busy notebook's partition would evict the global partition's
        entries (or another notebook's) purely for having been written later,
        and the caller — which just distilled ONE partition — has no evidence
        about any other.

        ``id`` is the final tie-break so the deletion is deterministic even
        when three entries were written in the same second by the same batch
        (SQLite's clock is second-granular — the ``memory_revisions`` lesson).
        Without it, "which of the tied entries survived" would differ between
        two runs over identical data, and between the two backends.

        ⚠ ``notebook_id`` must BE a string; ``None`` raises ``TypeError``.
        The rule matters more here than anywhere else in this port — a lost id
        coerced to ``""`` would not merely read the wrong partition, it would
        DELETE from the shared one.
        """
        ...

    def count(self, notebook_id: str | None = None) -> int:
        """Row count — for ONE partition, or (``None``) for the whole table.

        ⚠ This is the ONE method on this port where ``None`` is a legal
        argument rather than a ``TypeError``, and the asymmetry with
        ``read_partition``/``evict_to_limit`` is deliberate rather than an
        oversight. Those two ACT on a partition, so there is no such thing as
        "all of them at once" for them to mean — ``None`` there can only be a
        lost id, and coercing it to ``""`` aims a read or a delete at the
        shared library. Counting, by contrast, has a real whole-table question
        behind it (storage footprint, which no single partition answers), and
        ``None`` is the natural spelling of "no partition asked for" while
        ``""`` keeps meaning the global partition. Adding a second method name
        for it would make two spellings of one question instead.

        The two are different questions and both have a caller: a partition's
        count is what an eviction policy and an operator-facing "what has this
        library learned" reading are about, while the table total is what a
        storage-footprint check is about. ``None`` rather than a second method
        name because "no partition asked for" is exactly the absent-argument
        case, and ``""`` already means the global partition.
        """
        ...

    def version_signal(
        self, notebook_id: str
    ) -> tuple[tuple[int, int, str], tuple[int, int, str]]:
        """The injection side's memo key for ONE run, as
        ``(this partition's signal, the global partition's signal)``. Each
        signal is ``(mutation revision, row count, newest updated_at)``.

        Agentic Memory P2 (T6). One cheap aggregate lets a run decide whether
        the library it already scored is still the library on disk, instead of
        re-hydrating a few hundred rows and re-parsing their JSON on every
        single run. All three components are load-bearing — see either
        backend's implementation for which change each one catches, and for
        why an ``adopted`` bump is deliberately invisible to them.

        **Scoped to the two partitions a run can actually read** (2026-09-22,
        PR-3). Before the injection gate defaulted on, this was one unscoped
        ``COUNT(*) + MAX(updated_at)`` over the whole table and one revision
        counter for the whole store. Both stopped being affordable at the same
        moment: the table is no longer one bounded number of rows (it is 300
        for the global partition plus up to 100 per notebook with traffic),
        a single whole-store signal made ANY notebook's distillation
        invalidate EVERY notebook's cached snapshot, and — the part worth
        being precise about — this is **not** a once-per-run call. It is
        once per injection consumer per reflect turn: the passive block once
        at planning, then ``_zero_hit_nudge_for`` and ``_consultable_rows``
        each time the reflect loop reaches them, i.e. up to the run's step
        ceiling (50 at ``exhaustive``).

        The predicate is ``notebook_id IN (<partition>, '')``. Both backends
        use the ``(notebook_id, id)`` index ``read_partition`` already
        requires to LOCATE the two partitions' rows; ``MAX(updated_at)`` is
        not in that index, so the rows are still visited to compute it. That
        is the point of the scoping rather than a defeat of it: the visited
        set goes from the whole table to at most ~400 rows (300 + 100) no
        matter how many notebooks the deployment has.

        Returning the two halves SEPARATELY rather than one combined signal is
        what lets the caller memoise each layer on its own: the global layer is
        read by every run in the process, so folding it into a per-notebook
        signal would make switching notebooks — not writing anything — throw
        that shared snapshot away on every single run. ``notebook_id=""`` is
        the global partition itself, so both halves are then the same signal.

        Cross-process writes stay covered exactly as before: the revision is
        process-local, and the two DB-derived components are what another
        worker's write moves.
        """
        ...


# ---------------------------------------------------------------------------
# Agentic Memory P3 (T2): the per-(notebook, owner) log of short lines an
# external Agent writes via the ``add_observation`` MCP tool (T3). Feeds T4's
# per-member overlay consolidation as UNTRUSTED input only — never the
# answer/report path itself. See ``agent_observations`` in ``_migration_55``
# (SQLite) / ``0033_agent_observations.sql`` (PostgreSQL) for the schema
# rationale this port's contract continues.
# ---------------------------------------------------------------------------

#: Hard ceiling on how many observation rows ONE ``(notebook_id, owner_id)``
#: pair keeps. ``append_observation`` evicts down to this bound, oldest-first
#: by absolute instant then ``id`` (see its docstring's point 2b for the
#: exact per-backend ``ORDER BY``), in the SAME write transaction as the
#: insert that may have just pushed the group over it. The TABLE total is not
#: capped by this constant — it grows with notebooks × members — only each
#: group's own ring is. Exact value is registered in
#: ``docs/product-and-api*.md`` only; this name is the protocol boundary, not
#: a deployment knob a config file could raise.
AGENT_OBSERVATION_RING_MAX = 200

#: How many of the newest rows a single ``recent_observations``/
#: ``list_observations`` read pulls back by default. Independent of the ring
#: bound above — a caller is free to ask for fewer than the ring holds, and
#: nothing here requires the two constants to move together.
AGENT_OBSERVATION_SAMPLE_MAX = 20

#: ``agent_observations.kind`` — the two kinds of row this ONE table carries.
#: ``NOTE`` is what an Agent wrote about this notebook through
#: ``add_observation``; ``CALL`` is the system's own ledger of one tool call
#: that reached this notebook. They are separated at BOTH ends and neither
#: separation is optional:
#:
#: * every write evicts within its OWN kind (see ``append_observation`` /
#:   ``append_call``) — call accounting is written once per tool call and
#:   would otherwise evict notes a member accumulated over weeks;
#: * ``recent_observations`` — the consolidation job's read — pins
#:   ``kind='note'`` in SQL, so call accounting cannot reach the model even
#:   if a future caller forgets it exists.
AGENT_OBSERVATION_KIND_NOTE = "note"
AGENT_OBSERVATION_KIND_CALL = "call"

#: Ring bound for ``kind='call'`` rows, held SEPARATELY from
#: ``AGENT_OBSERVATION_RING_MAX`` above. Same shape, different number's right
#: to move: a member's own notes and the call ledger answer different
#: questions and are written at wildly different rates, so tying them to one
#: constant would mean tuning either one against the other's cost.
AGENT_CALL_RING_MAX = 200

#: Default read width for ``list_calls``. Mirrors
#: ``AGENT_OBSERVATION_SAMPLE_MAX``'s role for notes, and is likewise
#: independent of the ring above.
AGENT_CALL_SAMPLE_MAX = 20


def project_call_row(
    call_id: object,
    agent_profile_id: object,
    capability: object,
    created_at: object,
) -> dict:
    """The ONLY shape a caller of ``list_calls`` ever sees:
    ``{"id", "agent_profile_id", "capability", "created_at"}``.

    ``capability`` is the stored ``text`` column read back under the name it
    actually carries for a ``kind='call'`` row: the CAPABILITY SCOPE the tool
    was admitted under (``"ask:execute"``, ``"knowledge:read"``, …), not the
    tool's own name. That is a deliberate, registered coarsening — see
    ``append_call``'s docstring for why the scope (which the single choke
    point already receives) is recorded instead of a tool name (which it
    would have to be told, at every one of ~17 call sites, and which a
    newly added tool could silently forget to pass).

    ``owner_id`` is absent for the same reason it is absent from
    ``project_observation_row``: the caller supplied it as the query
    parameter, so projecting it back is a redundant copy of a value no
    reader needs.
    """
    return {
        "id": str(call_id or ""),
        "agent_profile_id": str(agent_profile_id or ""),
        "capability": str(capability or ""),
        "created_at": str(created_at or ""),
    }


def project_observation_row(
    observation_id: object,
    agent_profile_id: object,
    text: object,
    created_at: object,
) -> dict:
    """The ONLY shape a caller of ``recent_observations``/``list_observations``
    ever sees: ``{"id", "agent_profile_id", "text", "created_at"}``.

    ⚠ ``owner_id`` is deliberately NOT one of the four fields, even though it
    is the column both read methods filter by. Every consumer of these rows —
    T4's untrusted overlay-consolidation prompt, T5's "my observations" API —
    already knows whose scope it asked for, because it is the caller who
    supplied ``owner_id`` as the query parameter in the first place.
    Projecting it back into the row would be a second, redundant copy of a
    value no reader needs, and one more field an accidental ``**row`` forward
    could leak into a response shape that was never audited for it.

    Both backends call this with already-normalised field values — SQLite's
    ``created_at`` comes back as ISO text as stored; PostgreSQL's is coerced
    through ``iso_timestamp`` first — so this function itself stays free of
    any per-backend timestamp handling.
    """
    return {
        "id": str(observation_id or ""),
        "agent_profile_id": str(agent_profile_id or ""),
        "text": str(text or ""),
        "created_at": str(created_at or ""),
    }


class AgentObservationStorePort(Protocol):
    """Durable rows for ``agent_observations`` — Agentic Memory P3's
    append-only per-(notebook, owner) log of short lines an external Agent
    writes about how it used this notebook.

    Every read here is bounded by construction: both read methods take an
    explicit ``limit`` and are always further bounded by
    ``AGENT_OBSERVATION_RING_MAX`` — the group they scan can never hold more
    rows than that, because ``append_observation`` evicts down to it on every
    write. That bound is what makes the reads and the eviction DELETE cheap
    to POINT AT — ``idx_agent_observations_scope`` (``notebook_id, owner_id,
    created_at, id``) lets both land on this ONE group's rows directly
    instead of scanning past every OTHER ``(notebook_id, owner_id)`` group in
    the table, which is not bounded by this ring (it grows with notebooks ×
    members). T2's quality review measured the difference on a 100k-row
    table: the eviction DELETE went from ~9.5ms to ~1.1ms, and
    ``recent_observations``/``list_observations`` from ~3.2ms to ~0.07ms,
    with the index in place — see the migration's own comment for the exact
    numbers this cost call is registered against.
    """

    def append_observation(
        self,
        notebook_id: str,
        owner_id: str,
        agent_profile_id: str,
        *,
        text: str,
        client_request_id: str,
    ) -> tuple[str, bool]:
        """Append one observation; return ``(observation_id, deduplicated)``.

        1. Idempotent on ``(notebook_id, owner_id, agent_profile_id,
           client_request_id)`` — the same four columns
           ``idx_agent_observations_request`` covers — decided inside the
           SAME write transaction as the insert it may replace. ⚠
           ``agent_profile_id`` MUST be part of that key: two different
           Agents that each happen to mint the client-side request id
           ``"obs-1"`` are two different observations, not one. A caller that
           lands on an existing row gets that row's id back with
           ``deduplicated=True`` and writes nothing new.

        2. ``created_at`` is written as an ISO timestamp and ONLY an ISO
           timestamp — never the empty string. The column is deliberately
           excluded from ``POSTGRES_EMPTY_TIME_SENTINELS``: SQLite would
           accept ``''`` with no local symptom, and forward shadow would then
           hand that empty string to a PostgreSQL ``timestamptz`` and poison
           the whole replication direction (the
           ``notebook_share_requests.decided_at`` lesson). There is no
           parameter on this method that could produce an empty value — the
           timestamp comes from the store's own clock seam, never from the
           caller — and that is deliberate, not incidental.

        2b. The SAME write transaction's LAST step evicts this
            ``(notebook_id, owner_id)`` group down to
            ``AGENT_OBSERVATION_RING_MAX`` rows, oldest-first by absolute
            instant descending then ``id`` descending — i.e. it deletes every
            row NOT among the newest ``AGENT_OBSERVATION_RING_MAX`` under
            that ordering. ``created_at`` comes from the shared ``now`` seam
            (``repository_facade``'s ``datetime.now().astimezone().
            isoformat(timespec="microseconds")``) on both backends, so it is
            MICROSECOND-granular, not second-granular — same-instant ties are
            possible but rare, not a routine occurrence this ordering has to
            paper over. ``id`` (a random uuid, not an insertion-order column)
            is still the tie-break, for a different reason than clock
            resolution: it is the one thing BOTH backends can compare
            identically without either adding an auto-incrementing sequence
            column PostgreSQL has no ``rowid`` equivalent for (this table is
            not in ``POSTGRES_ROWID_ORDINAL_TABLES``) or leaving the outcome
            of a genuine tie backend-dependent. SQLite additionally compares
            by ``julianday(created_at)`` before the raw text — mirroring
            ``conversations``' own ``CONVERSATION_ANSWERS_ORDER_DESC``
            precedent — so a legacy naive-UTC row and a newer offset-aware
            row are compared by the instant they represent, not by which one
            happens to sort first as text; PostgreSQL's ``timestamptz``
            already normalises that away at storage time. Both backends use
            this SAME effective ordering and each carries its own regression
            pinning it — the two must never independently decide which rows
            survive a tie.
        """
        ...

    def recent_observations(
        self, notebook_id: str, owner_id: str, *, limit: int
    ) -> list[dict]:
        """The newest ``limit`` rows for exactly one ``(notebook_id,
        owner_id)`` scope, ordered newest-instant-first then ``id``
        descending — the SAME ordering ``append_observation``'s eviction
        step uses (see its docstring's point 2b for the exact per-backend
        ``ORDER BY``), so "recent" means the same thing on both sides of
        this port: nothing this method can return is a row the eviction
        would have already dropped.

        3. ``owner_id`` is baked into the SQL text as a literal ``owner_id =
        ?`` / ``owner_id = %s`` equality predicate — a privacy boundary, not
        a filter a caller could omit or apply after the fact in Python. Every
        row projects through ``project_observation_row``, which deliberately
        does NOT include ``owner_id`` in its output — see that function's
        docstring for why.

        This is T4's read: the untrusted-overlay-consolidation sample calls
        it with ``limit=AGENT_OBSERVATION_SAMPLE_MAX``.

        6. ``kind='note'`` is baked into the SQL text exactly like
        ``owner_id`` is, and for the same class of reason: this read feeds a
        model prompt, and the call ledger (``kind='call'``) is the system's
        own bookkeeping, not something an Agent said. Making it a predicate
        the query cannot omit means no future caller can accidentally widen
        the prompt's input by passing an argument.
        """
        ...

    def list_observations(
        self, notebook_id: str, owner_id: str, *, limit: int
    ) -> list[dict]:
        """Byte-identical to ``recent_observations`` in ordering, filtering
        and projection — the SAME query under a second name.

        Kept as a genuinely separate port method, rather than having T5's
        HTTP route call ``recent_observations`` directly, because the two
        call sites answer different questions that only happen to share an
        implementation today: T4 asks "what should the consolidation job
        read", T5's "my observations" panel asks "what should this member
        see". Naming the panel's read after the consolidation job's use case
        would make a future divergence between them (the panel growing
        pagination, say) look like it required auditing T4's call sites too,
        when it would not.

        That foreseen divergence has since happened on the OTHER axis and is
        worth naming: both reads still pin ``kind='note'``, but the panel
        additionally has ``list_calls`` beside it, while the consolidation
        job has — and must have — no such second read.
        """
        ...

    def append_call(
        self,
        notebook_id: str,
        owner_id: str,
        agent_profile_id: str,
        *,
        capability: str,
    ) -> str:
        """Record ONE tool call that reached this notebook; return its id.

        The ``kind='call'`` twin of ``append_observation``, and deliberately
        NOT the same method with a flag — four properties differ, and each
        of them is load-bearing:

        1. **No idempotency key.** ``client_request_id`` is written NULL, so
           a call row never participates in
           ``idx_agent_observations_request``'s partial unique surface. Two
           identical calls a second apart ARE two calls; folding them onto
           one row would be a lie about what happened. (This is also why the
           partial index has to stay partial: the call ledger is the one
           writer that legitimately carries no request id — see
           ``append_observation``'s guard, which fails loud on an EMPTY
           string precisely because an empty string is not NULL and WOULD
           collide.)

        2. **Eviction is per kind.** The same write transaction evicts this
           ``(notebook_id, owner_id, kind='call')`` group down to
           ``AGENT_CALL_RING_MAX`` — never touching ``kind='note'`` rows. A
           shared ring would let one burst of retrieval evict every note a
           member accumulated, which is the whole reason the kinds are
           separated rather than merged into one log.

        3. **``capability`` is a CAPABILITY SCOPE, not a tool name.** The
           value stored is the scope string the call was admitted under
           (``"ask:execute"``, ``"knowledge:read"``, ``"sources:write"``,
           …). The single choke point every notebook-scoped MCP tool already
           passes through receives that scope as an argument it must supply
           to be admitted at all, so recording it CANNOT be forgotten by a
           newly added tool — whereas a tool name would have to be threaded
           through ~17 call sites, each of which is one edit away from
           silently logging nothing. The registered cost of that choice:
           two tools admitted under the same scope are indistinguishable in
           the ledger (``search(include="formal")`` and
           ``list_knowhow_tables`` both read back as ``knowledge:read``).

        4. **Failure is never the caller's problem.** This ledger is
           bookkeeping about a call, not part of it. The caller records
           on a best-effort basis: a write that fails must never turn a tool
           call that already passed authorization into an error the Agent
           sees.

        ``created_at`` comes from the store's own clock seam and is an ISO
        timestamp, never the empty string — same contract, and same reason,
        as ``append_observation``'s point 2.
        """
        ...

    def list_calls(
        self, notebook_id: str, owner_id: str, *, limit: int
    ) -> list[dict]:
        """The newest ``limit`` ``kind='call'`` rows for one ``(notebook_id,
        owner_id)`` scope, newest-instant-first then ``id`` descending — the
        same ordering, the same ``owner_id`` equality predicate as a privacy
        boundary, and the same "nothing returned here is a row eviction
        would already have dropped" property as ``recent_observations``.

        Rows project through ``project_call_row``, NOT
        ``project_observation_row``: a call row's ``text`` column is a
        capability scope, and handing it to a reader under the key ``text``
        would invite it to be rendered as if an Agent had written it.
        """
        ...

    def clear_observations(
        self,
        notebook_id: str,
        owner_ids: Iterable[str],
        *,
        agent_profile_id: str = "",
        kind: str = "",
    ) -> int:
        """Delete observations for these ``(notebook_id, owner_id)`` scopes.
        Returns the row count deleted. ``owner_ids`` is a collection (a bare
        string is refused); any number of owners is one write transaction.

        4. ``agent_profile_id=""`` (the default) clears EVERY observation in
        scope, regardless of which Agent wrote it. A non-empty value narrows
        the delete to that one Agent's rows only, leaving every other Agent's
        observations in the same scope untouched. Both forms already carry a
        confirmed scope by construction: ``notebook_id``/``owner_id`` come
        from the caller's own authenticated server-side identity, never from
        request input a caller could spoof.

        5. ``kind=""`` (the default) clears BOTH kinds. That default is what
        every pre-existing caller means and must keep meaning: the member
        removal cleanup (``notebook_sharing``) is removing this member's
        entire footprint in this notebook, and a default that silently
        spared the call ledger would leave rows behind at exactly the moment
        the member lost access. A non-empty value narrows to that one kind —
        the panel's "clear the call log but keep what my Agents wrote".
        """
        ...
