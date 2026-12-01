"""Owner-private Memory lifecycle orchestration over typed repository ports."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence, cast

from app.core.event_logging import EventLogger
from app.domain.agent_tools import (
    AGENT_OWNER_ONLY_TIERS,
    AGENT_SCOPES,
    AgentAccessDenied,
    capability_tier,
)
from app.domain.notebook_delete_grace import (
    DELETE_WINDOW_CLOSED_CODE,
    DELETE_WINDOW_TRANSFER_PAGE_SIZE,
    MEMORY_NOT_READABLE_CODE,
    WINDOW_CLOSED,
    WINDOW_LIVE,
    utc_instant,
)
from app.models.identity import (
    AgentPrincipal,
    AgentProfile,
    AgentTokenAccess,
    AgentTokenIssued,
    AgentTokenSummary,
)
from app.domain.memory_suggest_contracts import (
    LIFECYCLE_SUGGESTION_CREATED,
    LIFECYCLE_SUGGESTION_EXPIRED,
)
from app.models.memory import (
    MemberExitCompletion,
    MemberExitCounts,
    MemberExitOutcome,
    MemoryWrite,
    MemoryRecord,
    MemoryUpdate,
    PaginatedMemories,
    SuggestionWriteResult,
)
from app.repositories.identity_errors import (
    AgentAnswerLinksNeedAskError,
    AgentOwnerOnlyTierError,
    AgentTokenInactiveError,
    AgentTokenSecretUnavailableError,
)
from app.repositories.agent_notebooks import AgentNotebookStore
from app.repositories.ports import (
    AskStateStorePort,
    DeleteWindowClosedError,
    DeleteWindowTransferInProgressError,
    MemoryStorePort,
    MemorySuggestStorePort,
    NotebookAccessRepository,
    NotInDeleteWindowError,
)
from app.services.embedding import Embedder
from app.core.memory_inputs import (
    normalize_client_request_id,
    normalize_content,
    normalize_evidence_refs,
    normalize_reason,
    normalize_tags,
    normalize_task_context,
    normalize_title,
)


@dataclass(frozen=True)
class MemoryEmbeddingJob:
    item: MemoryRecord
    revision: int


_AGENT_TOKEN_RE = re.compile(r"^snm_([^.]+)\.(.+)$")
_TOKEN_TOUCH_SECONDS = 300
# Page width of a Memory purge (member exit): how many Memory rows one page
# resolves, detaches and deletes together. A page size, not a cap — the purge
# walks every claimed id. Matches ``bulk_delete_memories``' own 200-id bound.
_PURGE_PAGE = 200
# Page width of the Markdown export's keyset read. The whole export is read
# in ONE snapshot transaction (so a concurrent purge cannot truncate it) and
# held in memory while it is sent; this bounds each statement's result, not
# the export's size.
_EXPORT_PAGE = 200
_ORIGIN_LABELS = {"ask_answer": "问答保存", "external_agent": "Agent 提议"}
# The export's type of an ADOPTED system suggestion (design §9.2): where it
# came from does not change with adoption. Unadopted ones are never exported.
_ADOPTED_SUGGESTION_LABEL = "系统建议（已采纳）"
_STATUS_LABELS = {
    "candidate": "候选（尚未确认）",
    "confirmed": "已确认",
    "rejected": "已拒绝",
    "deprecated": "已弃用",
}


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _is_expired(expires_at: str | None, now: str) -> bool:
    if not expires_at:
        return False
    try:
        expiry = _parse_time(expires_at)
        current = _parse_time(now)
    except (TypeError, ValueError):
        return True
    if (
        expiry.tzinfo is None
        or expiry.utcoffset() is None
        or current.tzinfo is None
        or current.utcoffset() is None
    ):
        return True
    return expiry.astimezone(timezone.utc) <= current.astimezone(timezone.utc)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _normalize_expiry(value: str) -> str:
    try:
        parsed = _parse_time(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("expires_at must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("expires_at must include a timezone offset")
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


class _TransferRejected(ValueError):
    """PR review round 8 P2-A: a per-item ``MemoryService.transfer`` rejection
    that carries a machine-readable ``error_code`` alongside its human
    message, so the frontend can route THIS ONE rejection to its own
    branded, non-retryable notice instead of the generic "N 条失败，请稍后
    重试" bucket every other exception ``transfer()``'s outer except handler
    also catches falls into (that generic message is actively wrong here:
    retrying a move blocked on an active promotion proposal can never
    succeed until the proposal is resolved in the approval center).

    A thin ``ValueError`` subclass, not a new taxonomy — every existing
    behavior that treats this as a plain ``ValueError`` (the outer except
    below, ``str(exc)`` for the ``error`` field) keeps working completely
    unchanged; only the new ``error_code`` attribute is additive, read via
    ``getattr(exc, "error_code", None)`` so every OTHER exception type
    that same handler catches naturally yields ``None``."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def _open_suggestion(item: MemoryRecord | None) -> bool:
    """An unadopted system suggestion still waiting for the user (§5.3 row 1)."""
    return item is not None and bool(item.suggested_signal) and item.status == "candidate"


def _dismissed_suggestion(item: MemoryRecord | None) -> bool:
    """A system suggestion the user dismissed or that expired (§5.3 row 2)."""
    return item is not None and bool(item.suggested_signal) and item.status == "rejected"


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _provenance_line(item: MemoryRecord) -> str:
    """One human line saying where a Memory came from, or '' when its
    provenance records nothing presentable."""
    provenance = item.provenance or {}
    parts: list[str] = []
    imported = provenance.get("imported_from")
    if isinstance(imported, dict):
        action = "移动" if imported.get("action") == "move" else "复制"
        parts.append(f"从另一本笔记本{action}而来")
        nested = imported.get("source_provenance")
        provenance = nested if isinstance(nested, dict) else {}
    question = _one_line(provenance.get("question"))
    if question:
        parts.append(f"问答「{question[:200]}」")
    profile = provenance.get("agent_profile")
    if isinstance(profile, dict) and _one_line(profile.get("name")):
        parts.append(f"Agent「{_one_line(profile.get('name'))}」")
    reason = _one_line(provenance.get("reason"))
    if reason:
        parts.append(f"提议原因：{reason[:200]}")
    titles: list[str] = []
    for citation in provenance.get("citations") or []:
        if isinstance(citation, dict):
            title = _one_line(citation.get("source_title") or citation.get("title"))
            if title and title not in titles:
                titles.append(title)
    if titles:
        more = f" 等 {len(titles)} 个来源" if len(titles) > 5 else ""
        parts.append("引用：" + "；".join(titles[:5]) + more)
    return "；".join(parts)


_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# CommonMark HTML block type 1: starts with one of these tags and runs until
# a line containing ANY of their end tags — raw text, not Markdown.
_RAW_HTML_START = re.compile(r"^ {0,3}<(script|pre|style|textarea)(?=[\s>]|$)", re.IGNORECASE)
_RAW_HTML_ENDS = ("</script>", "</pre>", "</style>", "</textarea>")
# CommonMark HTML block type 2: a line starting with ``<!--`` opens a comment
# block that runs until a line containing ``-->``; fences and raw tags inside
# it are comment text.
_COMMENT_BLOCK_START = re.compile(r"^ {0,3}<!--")


def _self_contained_markdown(markdown: str) -> str:
    """``markdown`` closed so that it cannot change how the NEXT export entry
    renders: a code fence left open (```` ``` ```` or ``~~~``, CommonMark: the
    closing fence uses the same character, at least as long, with nothing
    after it) is closed with the matching fence; a raw HTML block left open
    (``<script>``, ``<pre>``, ``<style>``, ``<textarea>`` — CommonMark type 1,
    which runs until a line with one of their end tags) gets its end tag; an
    unterminated HTML comment is terminated — a comment block (a line
    starting with ``<!--``, CommonMark type 2) is scanned for ``-->`` only,
    so a fence or raw tag inside it opens nothing. Nothing else is changed."""
    text = str(markdown or "").rstrip()
    open_fence: str | None = None
    raw_end: str | None = None
    raw_ends: tuple[str, ...] = _RAW_HTML_ENDS
    outside: list[str] = []
    for line in text.split("\n"):
        if raw_end is not None:
            if any(tag in line.lower() for tag in raw_ends):
                raw_end = None
            continue
        match = _FENCE_RE.match(line)
        if open_fence is not None:
            if (
                match is not None
                and match.group(1)[0] == open_fence[0]
                and len(match.group(1)) >= len(open_fence)
                and not match.group(2).strip()
            ):
                open_fence = None
            continue
        if match is not None:
            marker, rest = match.group(1), match.group(2)
            if not (marker[0] == "`" and "`" in rest):  # backtick info strings
                open_fence = marker                      # cannot hold backticks
                continue
        if _COMMENT_BLOCK_START.match(line) is not None:
            if "-->" not in line:
                raw_end, raw_ends = "-->", ("-->",)
            continue
        raw = _RAW_HTML_START.match(line)
        if raw is not None:
            if not any(tag in line.lower() for tag in _RAW_HTML_ENDS):
                raw_end, raw_ends = f"</{raw.group(1).lower()}>", _RAW_HTML_ENDS
            continue
        outside.append(line)
    if raw_end is not None:
        return text + "\n" + raw_end
    if open_fence is not None:
        return text + "\n" + open_fence
    prose = "\n".join(outside)
    if prose.rfind("<!--") > prose.rfind("-->"):
        text += "\n-->"
    return text


def _export_type_label(item: MemoryRecord) -> str:
    if item.suggested_signal:
        return _ADOPTED_SUGGESTION_LABEL
    return _ORIGIN_LABELS.get(item.origin, item.origin)


def _export_section(index: int, item: MemoryRecord) -> str:
    lines = [
        f"\n---\n\n## {index}. {_one_line(item.title) or '（无标题）'}\n",
        f"- 类型：{_export_type_label(item)}",
        f"- 状态：{_STATUS_LABELS.get(item.status, item.status)}",
        f"- 创建时间：{item.created_at}",
        f"- 更新时间：{item.updated_at}",
    ]
    if item.tags:
        lines.append("- 标签：" + "、".join(_one_line(tag) for tag in item.tags))
    provenance = _provenance_line(item)
    if provenance:
        lines.append(f"- 来源：{provenance}")
    return "\n".join(lines) + f"\n\n{_self_contained_markdown(item.content_md)}\n"


class ExitDisclosureRequired(Exception):
    """The acknowledged count differs from what the exit would delete now.

    Nothing was deleted and the membership is unchanged. ``memory_count`` is
    the server-side count at the moment of the check (0 when the caller is
    no longer a member or keeps reading through a grant): the client shows
    it and asks again. HTTP 409 ``exit_disclosure_required``.

    ``memory_count`` is "your memories" -- the one number an acknowledgement
    is compared with; ``suggestion_count`` the unadopted system suggestions
    the exit would delete besides (G10), for the disclosure's extra line."""

    def __init__(self, memory_count: int, suggestion_count: int = 0) -> None:
        super().__init__(
            f"exit would delete {memory_count} Memory items"
            f" and {suggestion_count} suggestions"
        )
        self.memory_count = memory_count
        self.suggestion_count = suggestion_count


class _MemberExitNotFinished(Exception):
    """The purge ran, the exit did not finish: the leaver is still a member,
    ``deleted_memory_count`` of "your memories" and
    ``deleted_suggestion_count`` unadopted suggestions are gone for good
    (counted by the server, this request only) and ``memory_count`` of
    "your memories" remain."""

    def __init__(
        self, deleted_memory_count: int, memory_count: int,
        deleted_suggestion_count: int = 0,
    ) -> None:
        super().__init__(
            f"exit incomplete: {deleted_memory_count} deleted, {memory_count} remain"
        )
        self.deleted_memory_count = deleted_memory_count
        self.memory_count = memory_count
        self.deleted_suggestion_count = deleted_suggestion_count


class MemberExitIncomplete(_MemberExitNotFinished):
    """The acknowledged Memories were deleted (at least one), but Memories
    the leaver did not acknowledge exist now (saved while the purge ran), so
    the membership stays. HTTP 409 ``exit_incomplete``."""


class MemberExitFailed(_MemberExitNotFinished):
    """The purge (or the finish) failed part-way; ``deleted_memory_count``
    may be 0. The leaver is still a member; what was deleted stays deleted
    and a retry, which starts again from the disclosure, continues from
    there. HTTP 503 ``exit_incomplete``."""


class NothingToExport(Exception):
    """The caller has no Memory in this notebook to export (none were ever
    saved, or a purge removed them all before the export's snapshot). HTTP
    404 ``nothing_to_export`` — never an empty file."""


@dataclass(frozen=True)
class MemoryExport:
    """``MemoryService.export_markdown``'s answer: the notebook's name (for
    the file name; read in the export's own snapshot) and the document."""

    title: str
    pieces: Iterator[str]


def _export_instant(delete_after: str, clock_reading: Any) -> str:
    """The deadline as the export header writes it: in the offset of the
    export's own clock reading (the "导出时间" line just above), to the
    minute, so both instants of the header read in one time zone."""
    deadline = utc_instant(delete_after)
    try:
        reading = (
            clock_reading if isinstance(clock_reading, datetime)
            else datetime.fromisoformat(str(clock_reading))
        )
    except ValueError:
        reading = None
    if reading is not None and reading.tzinfo is not None:
        deadline = deadline.astimezone(reading.tzinfo)
    return deadline.strftime("%Y-%m-%d %H:%M")


class _PurgeCleanupFailed(Exception):
    """A purge page's Memory rows were deleted (committed, ``deleted`` of
    them), then removing their derived rows once more failed. The cause is
    chained; callers count ``deleted`` as deleted before they fail."""

    def __init__(self, deleted: int) -> None:
        super().__init__(f"{deleted} Memory rows deleted; derived-row cleanup failed")
        self.deleted = deleted


class MembershipExitPort(Protocol):
    """What the self-exit needs from the sharing service."""

    def forget_member_state(self, notebook_id: str, user_id: str) -> None: ...


class MemoryService:
    def __init__(
        self,
        store: MemoryStorePort,
        ask_state: AskStateStorePort,
        notebooks: NotebookAccessRepository,
        embedder: Embedder,
        event_log: EventLogger,
        new_id,
        now,
        embedding_scheduler: Callable[[Callable[[MemoryEmbeddingJob], MemoryRecord], MemoryEmbeddingJob], Any] | None = None,
        kg_ingest_scheduler: Callable[[Callable[[tuple[str, str]], None], tuple[str, str]], Any] | None = None,
        owner_eligible: Callable[[str], bool] | None = None,
        *,
        membership: MembershipExitPort,
        export_max_bytes: int = 256 * 1024 * 1024,
        memory_suggest_store: MemorySuggestStorePort | None = None,
        suggestion_expiry_days: int = 30,
    ) -> None:
        self.store = store
        # Auto memory suggestions' store (the expiry sweep's
        # ``expire_overdue``); None = not wired, ``expire_suggestions`` is a
        # no-op. ``suggestion_expiry_days`` is
        # ``AUTO_MEMORY_SUGGEST_EXPIRY_DAYS``.
        self.memory_suggest_store = memory_suggest_store
        self.suggestion_expiry_days = int(suggestion_expiry_days)
        # Content cap of one export's in-memory snapshot (``MEMORY_EXPORT_MAX_BYTES``).
        self.export_max_bytes = int(export_max_bytes)
        self.ask_state = ask_state
        self.notebooks = notebooks
        self.embedder = embedder
        self.event_log = event_log
        self.new_id = new_id
        self.now = now
        self.embedding_scheduler = embedding_scheduler or (lambda fn, item: fn(item))
        self.kg_ingest_scheduler = kg_ingest_scheduler or (lambda fn, item: fn(item))
        self.owner_eligible = owner_eligible
        self.promotion_service: Any | None = None
        self.memory_kg: Any | None = None
        # The self-exit (``leave_notebook``) ends a membership after purging
        # the leaver's Memory; required at construction, so no composition can
        # offer that exit without its purge.
        self.membership = membership

    def set_promotion_service(self, service: Any) -> None:
        self.promotion_service = service

    def set_memory_kg_service(self, service: Any) -> None:
        self.memory_kg = service

    def _maybe_schedule_kg(self, item: MemoryRecord, extract_kg: bool) -> None:
        if (
            self.memory_kg is None
            or not extract_kg
            or not self.memory_kg.memory_kg_eligible(item.notebook_id)
        ):
            return
        self.kg_ingest_scheduler(self._kg_ingest_job, (item.id, item.created_by))

    def _kg_ingest_job(self, key: tuple[str, str]) -> None:
        # Task 2's ingest_memory_source emits its own precise memory_kg
        # events (extracted/failed); this job adds no duplicate event.
        memory_id, user_id = key
        try:
            item = self.store.memory_for_user(memory_id, user_id)
            if item.status != "confirmed":
                return  # deprecated/rejected before we ran: nothing created
            # The eligibility gate is re-checked when the job RUNS, not only
            # when it was queued: the notebook may have been published as a
            # public library (or had extraction switched off) while the job
            # waited. M1: a public library never gains a Memory source. Ends
            # cleanly with a content-free event; ingest_memory_source's
            # conditional insert closes the remaining statement-level race.
            if not self.memory_kg.memory_kg_eligible(item.notebook_id):
                self.event_log.emit({
                    "kind": "memory_kg",
                    "notebook_id": item.notebook_id,
                    "memory_id": memory_id,
                    "status": "skipped",
                    "reason": "not_eligible",
                })
                return
            self.memory_kg.ingest_memory_source(
                item.notebook_id, item.id, item.title, item.content_md
            )
        except KeyError:
            # Memory gone/cross-owner, or ingest's documented notebook-
            # not-found guard (raised BEFORE any insert): nothing to clean up.
            return
        # A concurrent deprecate OR a full cross-notebook MOVE can land WHILE
        # the (seconds-long) ingest above runs. deprecate: its own
        # remove_memory_source was a no-op — the derived source did not exist
        # yet — and confirmed->deprecated is one-way, so it can never fire
        # again. move: it tears down that same not-yet-existing source (also
        # a no-op) and then DELETES the memory row outright — so this
        # recheck itself can now raise KeyError instead of merely observing
        # a non-confirmed status. Either way, the source ingest just
        # (re)built above must not survive as an orphan: only a still-
        # confirmed memory means there is genuinely nothing to clean up. This
        # KeyError is NOT the pre-ingest "nothing created yet" case above —
        # ingest already ran — so it must trigger cleanup, not a silent return.
        try:
            # Existence, not read authority over a live notebook: a notebook
            # flipped to deleting mid-ingest must not read as "memory gone"
            # and start a cleanup racing the delete job, which removes it all.
            still_confirmed = (
                self.store.memory_for_user(memory_id, user_id, live_only=False).status
                == "confirmed"
            )
        except KeyError:
            still_confirmed = False
        if not still_confirmed:
            self.memory_kg.remove_memory_source(memory_id)

    @staticmethod
    def _promotion_candidates(item: MemoryRecord) -> list[dict[str, Any]]:
        """Derive review candidates from shareable Memory text, never provenance."""
        candidates: list[dict[str, Any]] = []
        seen_concepts: set[str] = set()
        for raw_tag in item.tags[:8]:
            name = str(raw_tag).strip()
            normalized = name.casefold()
            if name and normalized not in seen_concepts:
                seen_concepts.add(normalized)
                candidates.append(
                    {"object_type": "concept", "payload": {"name": name}}
                )

        candidates.append(
            {
                "object_type": "claim",
                "payload": {
                    "name": item.title.strip() or item.content_md.strip()[:120],
                    "statement": item.content_md.strip(),
                },
            }
        )

        formula_matches = re.findall(
            r"\$\$(.+?)\$\$|\\\[(.+?)\\\]|(?<!\$)\$([^\n$]+)\$(?!\$)",
            item.content_md,
            flags=re.DOTALL,
        )
        formulas = [next(part for part in match if part).strip() for match in formula_matches]
        for index, expression in enumerate(formulas[:4], start=1):
            candidates.append(
                {
                    "object_type": "formula",
                    "payload": {
                        "name": item.title if len(formulas) == 1 else f"{item.title} {index}",
                        "expression": expression,
                    },
                }
            )

        steps = [
            match.group(1).strip()
            for line in item.content_md.splitlines()
            if (match := re.match(r"^\s*(?:\d+[.)]|[-*])\s+(.+?)\s*$", line))
        ]
        if len(steps) >= 2:
            candidates.append(
                {
                    "object_type": "procedure",
                    "payload": {"name": item.title, "steps": steps[:20]},
                }
            )
        return candidates

    def propose_promotion(
        self, memory_id: str, user_id: str, *, target_base_id: str = ""
    ) -> dict:
        item = self.get(memory_id, user_id)
        if item.status != "confirmed":
            raise ValueError("only confirmed Memory can be promoted")
        if item.promotion_state not in {"none", "proposed"}:
            raise ValueError(f"Memory promotion is already {item.promotion_state}")
        if self.promotion_service is None:
            raise RuntimeError("Memory promotion service is not wired")
        return self.promotion_service.propose_memory_promotion(
            item, self._promotion_candidates(item), user_id,
            target_base_id=target_base_id,
        )

    def create_agent_profile(
        self, owner_id: str, name: str, description: str = ""
    ) -> AgentProfile:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("profile name is required")
        return self.store.create_agent_profile(
            owner_id, clean_name, description.strip()
        )

    def list_agent_profiles(
        self, owner_id: str, offset: int = 0, limit: int = 100,
        *, include_deleted: bool = False,
    ) -> list[AgentProfile]:
        return self.store.list_agent_profiles(
            owner_id, offset, limit, include_deleted=include_deleted
        )

    def update_agent_profile(
        self,
        profile_id: str,
        owner_id: str,
        patch: Mapping[str, Any] | Any,
    ) -> AgentProfile:
        values = (
            patch.model_dump(exclude_none=True)
            if hasattr(patch, "model_dump")
            else dict(patch)
        )
        unknown = set(values) - {"name", "description", "status"}
        if unknown:
            raise ValueError(f"unsupported profile fields: {sorted(unknown)}")
        if "name" in values:
            values["name"] = str(values["name"]).strip()
            if not values["name"]:
                raise ValueError("profile name is required")
        if "description" in values:
            values["description"] = str(values["description"]).strip()
        if values.get("status") not in {None, "active", "revoked"}:
            raise ValueError("invalid profile status")
        return self.store.update_agent_profile(profile_id, owner_id, values)

    def delete_agent_profile(self, profile_id: str, owner_id: str) -> None:
        self.store.delete_agent_profile(profile_id, owner_id)

    def _validate_agent_access(
        self,
        owner_id: str,
        scopes: Sequence[str],
        default_notebook_id: str,
        notebook_ids: Sequence[str],
        expires_at: str | None,
        allow_answer_links: bool = False,
    ) -> tuple[list[str], list[str], str | None]:
        """Shared scopes/notebook-allowlist/expiry validation for both
        ``issue_agent_token`` (a fresh token) and ``update_agent_token_access``
        (a whole-object replace of an existing one's access configuration) —
        the same rules apply to a token's access configuration however it was
        reached, so there is exactly one place that can drift."""
        clean_scopes = list(dict.fromkeys(str(scope) for scope in scopes))
        if not clean_scopes:
            raise ValueError("at least one scope is required")
        invalid = set(clean_scopes) - AGENT_SCOPES
        if invalid:
            raise ValueError(f"unsupported agent scopes: {sorted(invalid)}")
        clean_notebooks = list(
            dict.fromkeys(str(notebook_id) for notebook_id in notebook_ids if notebook_id)
        )
        if not clean_notebooks:
            clean_notebooks = [default_notebook_id]
        if not default_notebook_id or default_notebook_id not in clean_notebooks:
            raise ValueError("default notebook must be in notebook allowlist")
        # "May issue answer links" is an add-on to asking and opens no tool of
        # its own, so it is meaningless (and refused) without the ask tier.
        if allow_answer_links and "ask" not in clean_scopes:
            raise AgentAnswerLinksNeedAskError()
        # An empty string means "no expiry" exactly like null; normalizing it
        # here keeps SQLite (which would store '') and PostgreSQL (NULL) alike.
        expires_at = _normalize_expiry(expires_at) if expires_at else None
        for notebook_id in clean_notebooks:
            if not self.notebooks.user_can_read_notebook(notebook_id, owner_id):
                raise PermissionError(notebook_id)
        # Preserve the issue/edit requirement for ``manage`` / ``delete``:
        # their existing-notebook writes need ownership. Creating an owned
        # notebook with ``manage`` does not relax this issuance prerequisite.
        if AGENT_OWNER_ONLY_TIERS.intersection(clean_scopes) and not any(
            self.notebooks.user_can_access_notebook(notebook_id, owner_id)
            for notebook_id in clean_notebooks
        ):
            raise AgentOwnerOnlyTierError()
        return clean_scopes, clean_notebooks, expires_at

    def issue_agent_token(
        self,
        owner_id: str,
        agent_profile_id: str,
        scopes: Sequence[str],
        default_notebook_id: str,
        notebook_ids: Sequence[str],
        expires_at: str | None,
        allow_answer_links: bool = False,
    ) -> AgentTokenIssued:
        clean_scopes, clean_notebooks, expires_at = self._validate_agent_access(
            owner_id,
            scopes,
            default_notebook_id,
            notebook_ids,
            expires_at,
            allow_answer_links,
        )
        token_id = self.new_id("token")
        raw_token = f"snm_{token_id}.{secrets.token_urlsafe(32)}"
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        summary = self.store.create_agent_token(
            token_id,
            owner_id,
            agent_profile_id,
            token_hash,
            clean_scopes,
            default_notebook_id,
            clean_notebooks,
            expires_at,
            token_plain=raw_token,
            allow_answer_links=allow_answer_links,
        )
        return AgentTokenIssued(
            id=summary.id,
            token=raw_token,
            agent_profile_id=summary.agent_profile_id,
            scopes=summary.scopes,
            default_notebook_id=summary.default_notebook_id,
            notebook_ids=summary.notebook_ids,
            expires_at=summary.expires_at,
            created_at=summary.created_at,
            allow_answer_links=summary.allow_answer_links,
        )

    def list_agent_tokens(
        self, owner_id: str, offset: int = 0, limit: int = 100
    ) -> list[AgentTokenSummary]:
        return self.store.list_agent_tokens(owner_id, offset, limit)

    def revoke_agent_token(
        self, owner_id: str, token_id: str
    ) -> AgentTokenSummary:
        return self.store.revoke_agent_token(token_id, owner_id)

    def agent_token_secret(self, owner_id: str, token_id: str) -> str:
        """The stored plaintext of one of ``owner_id``'s own tokens.

        ``KeyError`` when the token does not exist or is someone else's (the
        route answers 404 for both); ``AgentTokenInactiveError("revoked")``
        for a revoked token; ``AgentTokenSecretUnavailableError`` for a token
        issued before plaintext was kept."""
        state = self.store.agent_token_secret(token_id, owner_id)
        if state is None:
            raise KeyError(token_id)
        revoked, token_plain = state
        if revoked:
            raise AgentTokenInactiveError("revoked")
        if not token_plain:
            raise AgentTokenSecretUnavailableError(token_id)
        return token_plain

    def update_agent_token_access(
        self,
        owner_id: str,
        token_id: str,
        scopes: Sequence[str],
        default_notebook_id: str,
        notebook_ids: Sequence[str],
        expires_at: str | None,
        expected: AgentTokenAccess | None = None,
        allow_answer_links: bool = False,
    ) -> AgentTokenSummary:
        clean_scopes, clean_notebooks, expires_at = self._validate_agent_access(
            owner_id,
            scopes,
            default_notebook_id,
            notebook_ids,
            expires_at,
            allow_answer_links,
        )
        return self.store.update_agent_token_access(
            token_id,
            owner_id,
            clean_scopes,
            default_notebook_id,
            clean_notebooks,
            expires_at,
            expected,
            allow_answer_links=allow_answer_links,
        )

    def resolve_agent_token(self, raw_token: str) -> AgentPrincipal | None:
        return self.resolve_agent_token_status(raw_token)[0]

    def resolve_agent_token_status(
        self, raw_token: str
    ) -> tuple[AgentPrincipal | None, str]:
        """Authenticate a raw bearer token and say why it failed.

        The second element is ``""`` on success, else one of
        ``token_invalid`` (malformed, unknown, or a hash mismatch -- the three
        are indistinguishable so a caller learns nothing about which token
        ids exist), ``token_revoked``, ``token_expired``, ``profile_disabled``
        or ``owner_ineligible``. The specific reasons are only ever reported
        after the hash matched, i.e. to a caller holding the real token.
        ``last_used_at`` is touched only on success."""
        match = _AGENT_TOKEN_RE.fullmatch(raw_token or "")
        if match is None:
            return None, "token_invalid"
        token_id = match.group(1)
        row = self.store.agent_token_auth_row(token_id)
        supplied_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        expected_hash = str(row["token_hash"]) if row else "0" * 64
        if not hmac.compare_digest(supplied_hash, expected_hash) or row is None:
            return None, "token_invalid"
        reason = self._auth_row_failure(row, _utc_now())
        if reason:
            return None, reason
        principal = self._principal_of(token_id, row)
        now = _utc_now()
        current = _parse_time(now)
        touch_before = (
            current - timedelta(seconds=_TOKEN_TOUCH_SECONDS)
        ).isoformat().replace("+00:00", "Z")
        self.store.touch_agent_token(token_id, now, touch_before)
        return principal, ""

    def refresh_agent_principal(self, token_id: str) -> AgentPrincipal | None:
        """Refresh live state for an already bearer-authenticated token id.

        This does not authenticate a raw credential. It is only for a transport
        that has already verified and bound the opaque token to its session.
        """
        return self._principal_from_auth_row(
            token_id, self.store.agent_token_auth_row(token_id)
        )

    def _auth_row_failure(self, row: Mapping[str, Any], now: str) -> str:
        """Why an auth row no longer authorizes anything, ``""`` if it does."""
        if row["revoked_at"] is not None:
            return "token_revoked"
        if _is_expired(row["expires_at"], now):
            return "token_expired"
        if row["profile_status"] != "active":
            return "profile_disabled"
        if "owner_status" in row:
            if row["owner_status"] != "active":
                return "owner_ineligible"
        elif self.owner_eligible is not None and not self.owner_eligible(row["owner_id"]):
            return "owner_ineligible"
        return ""

    def _principal_from_auth_row(
        self, token_id: str, row: Mapping[str, Any] | None
    ) -> AgentPrincipal | None:
        if row is None or self._auth_row_failure(row, _utc_now()):
            return None
        return self._principal_of(token_id, row)

    @staticmethod
    def _principal_of(token_id: str, row: Mapping[str, Any]) -> AgentPrincipal:
        """The principal an auth row describes (no liveness check)."""
        return AgentPrincipal(
            profile_id=row["agent_profile_id"],
            profile_name=row["profile_name"],
            owner_id=row["owner_id"],
            owner_display_name=row.get("owner_display_name"),
            owner_role=row.get("owner_role"),
            scopes=[
                str(scope) for scope in json.loads(row["scopes_json"] or "[]")
            ],
            default_notebook_id=row["default_notebook_id"],
            notebook_ids=list(row["notebook_ids"]),
            token_id=token_id,
            allow_answer_links=bool(row.get("allow_answer_links")),
        )

    def create_agent_notebook(
        self, principal: AgentPrincipal, create: Callable[[Any, str], str]
    ) -> str:
        """A new notebook needs token-wide authority, not an existing grant.

        The store locks and reads authority, invokes the row writer, and appends
        the grant in one transaction. The writer must use the supplied connection.
        """
        tier = capability_tier("notebooks:create")

        def authorize(row: Mapping[str, Any] | None) -> None:
            if (
                row is None
                or row["owner_id"] != principal.owner_id
                or row["agent_profile_id"] != principal.profile_id
                or row["revoked_at"] is not None
                or _is_expired(row["expires_at"], _utc_now())
                or row["profile_status"] != "active"
                or row["owner_status"] != "active"
            ):
                raise AgentAccessDenied("inactive")
            if tier not in json.loads(row["scopes_json"] or "[]"):
                raise AgentAccessDenied("scope_missing", tier=tier)

        return cast(AgentNotebookStore, self.store).create_agent_notebook(
            principal.token_id, authorize, create
        )

    def require_agent_access(
        self, principal: AgentPrincipal, scope: str, notebook_id: str
    ) -> None:
        """Live re-check that ``principal`` may exercise capability ``scope``
        on ``notebook_id``; raises ``AgentAccessDenied`` (a
        ``PermissionError``) naming why. ``scope`` is a capability
        (``knowledge:read``, ...), mapped to the tier the token must hold; an
        unknown capability raises ``ValueError``."""
        tier = capability_tier(scope)
        row = self.store.agent_token_auth_row(principal.token_id)
        if (
            row is None
            or row["owner_id"] != principal.owner_id
            or row["agent_profile_id"] != principal.profile_id
            or self._auth_row_failure(row, _utc_now())
        ):
            raise AgentAccessDenied("inactive", notebook_id=notebook_id)
        current_scopes = {
            str(item) for item in json.loads(row["scopes_json"] or "[]")
        }
        if tier not in current_scopes:
            raise AgentAccessDenied(
                "scope_missing", notebook_id=notebook_id, tier=tier
            )
        if notebook_id not in set(row["notebook_ids"]):
            raise AgentAccessDenied("notebook_not_allowed", notebook_id=notebook_id)
        if not self.notebooks.user_can_read_notebook(
            notebook_id, principal.owner_id
        ):
            raise AgentAccessDenied("notebook_unreadable", notebook_id=notebook_id)

    @staticmethod
    def _patch(patch: MemoryUpdate | Mapping[str, Any] | None) -> tuple[dict, str]:
        if patch is None:
            return {}, ""
        if hasattr(patch, "model_dump"):
            values = patch.model_dump(exclude_none=True)
        else:
            values = dict(patch)
        reason = normalize_reason(values.pop("reason", "") or "")
        values.pop("extract_kg", None)
        unknown = set(values) - {"title", "content_md", "tags"}
        if unknown:
            raise ValueError(f"unsupported memory fields: {sorted(unknown)}")
        if "title" in values:
            values["title"] = normalize_title(values["title"])
        if "content_md" in values:
            values["content_md"] = normalize_content(values["content_md"])
        if "tags" in values:
            values["tags"] = normalize_tags(values["tags"])
        return values, reason

    def _require_notebook(self, notebook_id: str, user_id: str) -> None:
        if not self.notebooks.user_can_read_notebook(notebook_id, user_id):
            raise PermissionError(notebook_id)

    def _event(self, kind: str, item: MemoryRecord, **extra: Any) -> None:
        self.event_log.emit(
            {
                "kind": kind,
                "memory_id": item.id,
                "notebook_id": item.notebook_id,
                "owner_id": item.created_by,
                "origin": item.origin,
                "status": item.status,
                **extra,
            }
        )

    def _embed(self, job: MemoryEmbeddingJob) -> MemoryRecord:
        item = job.item
        try:
            vectors = self.embedder.embed_texts([f"{item.title}\n{item.content_md}"])
            if len(vectors) != 1 or len(vectors[0]) != int(self.embedder.dim):
                raise ValueError("embedding dimension mismatch")
            applied = self.store.replace_embedding(
                item.id, job.revision, type(self.embedder).__name__, vectors[0]
            )
            if not applied:
                return item
            self._event(
                "memory_embedding",
                item,
                embedding_status="ready",
                dimension=len(vectors[0]),
            )
            return item
        except Exception as exc:  # best-effort: Memory remains usable as text
            applied = self.store.mark_embedding_failed(
                item.id, job.revision, type(exc).__name__
            )
            if not applied:
                return item
            self._event(
                "memory_embedding",
                item,
                embedding_status="failed",
                error_type=type(exc).__name__,
            )
            return item

    def _schedule_embed(self, item: MemoryRecord) -> MemoryRecord:
        revision = self.store.embedding_revision(item.id, item)
        if revision is None:
            return item
        job = MemoryEmbeddingJob(item=item, revision=revision)
        try:
            self.embedding_scheduler(self._embed, job)
        except Exception as exc:
            applied = self.store.mark_embedding_failed(
                item.id, job.revision, type(exc).__name__
            )
            if applied:
                self._event(
                    "memory_embedding",
                    item,
                    embedding_status="failed",
                    error_type=type(exc).__name__,
                )
        return item

    def create_candidate(
        self,
        notebook_id: str,
        user_id: str,
        agent_profile_id: str | None,
        client_request_id: str,
        title: str,
        content_md: str,
        tags: Sequence[str],
        reason: str,
        task_context: Mapping[str, Any] | None = None,
        evidence_refs: Sequence[Mapping[str, Any]] | None = None,
    ) -> MemoryRecord:
        title = normalize_title(title)
        content_md = normalize_content(content_md)
        tags = normalize_tags(tags)
        reason = normalize_reason(reason)
        client_request_id = normalize_client_request_id(client_request_id)
        task_context = normalize_task_context(task_context)
        evidence_refs = normalize_evidence_refs(evidence_refs)
        self._require_notebook(notebook_id, user_id)
        if agent_profile_id and not self.store.agent_profile_belongs_to(
            agent_profile_id, user_id
        ):
            raise PermissionError(agent_profile_id)
        existing = self.store.memory_by_agent_request(
            user_id, notebook_id, agent_profile_id, client_request_id
        )
        if existing is not None:
            return existing
        now = self.now()
        write = MemoryWrite(
            id=self.new_id("memory"),
            notebook_id=notebook_id,
            created_by=user_id,
            agent_profile_id=agent_profile_id,
            origin="external_agent",
            status="candidate",
            title=title,
            content_md=content_md,
            tags=list(tags),
            created_at=now,
            updated_at=now,
            provenance={
                "client_request_id": client_request_id,
                "reason": reason,
                "task_context": task_context,
                "evidence_refs": evidence_refs,
            },
        )
        item = self.store.create_candidate_with_initial_revision(
            write, user_id, "created"
        )
        if item.id != write.id:
            return item
        self._event("memory_lifecycle", item, action="candidate_created")
        return item

    def create_suggestions(
        self,
        *,
        notebook_id: str,
        owner_id: str,
        claim_token: str,
        writes: Sequence[MemoryWrite],
        proposed_fingerprints: Sequence[str],
        declined_fingerprints: Sequence[str] = (),
        declined_expires_at: str | None = None,
        now: str | None = None,
    ) -> SuggestionWriteResult:
        """Write one run's system suggestions (design §4.2 step 8): the
        store's single write transaction re-checks read access, the owner's
        switch and the run's claim, writes the ``proposed`` fingerprints, the
        ``declined`` negative cache (expiring ``declined_expires_at``) and
        each candidate with its provenance and ``suggested`` revision.
        ``SuggestionRevoked`` propagates unchanged (nothing was written; the
        job abandons the whole batch); malformed ``writes`` raise
        ``ValueError``. One content-free ``memory_lifecycle`` event
        (``suggestion_created``, with the signal) per created row. A draft
        gets no vector and no KG extraction: both happen at adoption
        (``_after_adoption``)."""
        result = self.store.create_suggestions_with_initial_revision(
            notebook_id=notebook_id,
            owner_id=owner_id,
            claim_token=claim_token,
            writes=list(writes),
            proposed_fingerprints=list(proposed_fingerprints),
            declined_fingerprints=list(declined_fingerprints),
            declined_expires_at=declined_expires_at,
            now=now or self.now(),
        )
        for item in result.created:
            self._event(
                "memory_lifecycle", item, action=LIFECYCLE_SUGGESTION_CREATED,
                suggested_signal=item.suggested_signal,
            )
        return result

    def expire_suggestions(
        self,
        *,
        now: str,
        limit: int,
        owner_id: str | None = None,
        notebook_id: str | None = None,
    ) -> int:
        """Move open system suggestions older than
        ``suggestion_expiry_days`` to ``rejected`` (revision reason
        ``expired``; design §5.4), at most ``limit`` oldest first, optionally
        only one owner's / one notebook's. Deliberately blind to the
        deployment switch (G11): with it off, drafts still expire. One
        ``memory_lifecycle`` event (``suggestion_expired``, with the signal)
        per row; returns how many moved. 0 when the suggestion store is not
        wired."""
        if self.memory_suggest_store is None:
            return 0
        current = _parse_time(now)
        if current.tzinfo is None or current.utcoffset() is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = (
            current.astimezone(timezone.utc)
            - timedelta(days=self.suggestion_expiry_days)
        ).isoformat()
        expired = self.memory_suggest_store.expire_overdue(
            now=now, cutoff=cutoff, limit=limit,
            owner_id=owner_id, notebook_id=notebook_id,
        )
        for row in expired:
            self.event_log.emit({
                "kind": "memory_lifecycle",
                "memory_id": row["id"],
                "notebook_id": row["notebook_id"],
                "owner_id": row["owner_id"],
                "origin": "ask_answer",
                "status": "rejected",
                "action": LIFECYCLE_SUGGESTION_EXPIRED,
                "suggested_signal": row["suggested_signal"],
            })
        return len(expired)

    def _after_adoption(
        self, item: MemoryRecord, extract_kg: bool, *, action: str
    ) -> MemoryRecord:
        """The one tail of every adoption of a candidate (design §5.3): the
        memory page's ``confirm`` and the save-from-answer CAS of an open
        suggestion. The revision and the D15(a) children re-send already
        happened in the store's transaction; here: the ``memory_lifecycle``
        event, the KG extraction the checkbox asks for, the vector."""
        extra = (
            {"suggested_signal": item.suggested_signal} if item.suggested_signal else {}
        )
        self._event("memory_lifecycle", item, action=action, **extra)
        self._maybe_schedule_kg(item, extract_kg)
        return self._schedule_embed(item)

    def create_from_answer(
        self,
        notebook_id: str,
        user_id: str,
        answer_id: str,
        title: str,
        content_md: str,
        tags: Sequence[str],
        extract_kg: bool = True,
    ) -> MemoryRecord:
        """Save an answer of the caller's own as a private Memory (idempotent).

        Order matters: the caller's EXISTING Memory for this answer is returned
        before the author check. That return exposes only a record the caller
        created and can already read, and it keeps a retry safe after the answer
        was deleted. A Memory made before answers were author-checked (from
        another member's answer) is therefore still returned to its creator, and
        to nobody else. A NEW Memory needs the author check that follows.

        An existing row that is a system suggestion takes the design §5.3
        table instead of the plain return: an open one (``candidate``) is
        adopted in one CAS with the submitted title / body / tags and gets
        exactly ``confirm``'s tail (``_after_adoption``); a dismissed or
        expired one (``rejected``, D16) is replaced by a plain saved memory --
        a new row, so it goes the new-save way below, author check included.
        Any other existing row comes back as it is; so does the row a
        concurrent save of the same answer landed first (no-op, no error).
        """
        title = normalize_title(title)
        content_md = normalize_content(content_md)
        tags = normalize_tags(tags)
        self._require_notebook(notebook_id, user_id)
        existing = self.store.memory_by_answer(user_id, answer_id)
        if existing is not None and existing.notebook_id != notebook_id:
            raise KeyError(answer_id)
        if _open_suggestion(existing):
            adopted = self.store.adopt_suggestion_from_answer(
                notebook_id, user_id, answer_id,
                fields={"title": title, "content_md": content_md, "tags": list(tags)},
                changed_by=user_id, reason="confirmed",
            )
            if adopted is not None:
                return self._after_adoption(adopted, extract_kg, action="confirmed")
            # The CAS lost (dismissed, expired, adopted or deleted meanwhile):
            # take the table row of what is there now.
            existing = self.store.memory_by_answer(user_id, answer_id)
            if existing is not None and existing.notebook_id != notebook_id:
                raise KeyError(answer_id)
        replaces = _dismissed_suggestion(existing)
        if existing is not None and not replaces:
            return existing
        # An answer is its author's record: notebook read access is not enough.
        # Checked BEFORE the answer is loaded so a foreign, creatorless and
        # unknown id all fail the same way (PermissionError -> 404).
        if not self.notebooks.user_owns_answer(answer_id, user_id):
            raise PermissionError(answer_id)
        try:
            source = self.ask_state.answer_memory_source(answer_id)
        except KeyError:
            raise KeyError(answer_id)
        if source["notebook_id"] != notebook_id:
            raise KeyError(answer_id)
        now = self.now()
        write = MemoryWrite(
            id=self.new_id("memory"),
            notebook_id=notebook_id,
            created_by=user_id,
            source_answer_id=answer_id,
            origin="ask_answer",
            status="confirmed",
            title=title,
            content_md=content_md,
            tags=list(tags),
            confirmed_by=user_id,
            confirmed_at=now,
            created_at=now,
            updated_at=now,
            provenance={
                key: source[key]
                for key in (
                    "answer_id",
                    "question",
                    "answer",
                    "conversation_id",
                    "mode",
                    "model",
                    "evidence_level",
                    "anchors",
                    "citations",
                )
            },
        )
        save = (
            self.store.replace_rejected_suggestion_with_answer
            if replaces
            else self.store.create_answer_with_initial_revision
        )
        try:
            item = save(write, user_id, "created")
        except ValueError:
            # PostgreSQL: a concurrent save of the same answer aborts this
            # serializable transaction (a ValueError, 409). The other one
            # landed: no-op, return its row (§5.3 last row). Nothing landed
            # (or only the dismissed draft is still there): the conflict
            # stands.
            landed = self.store.memory_by_answer(user_id, answer_id)
            if (
                landed is None
                or landed.notebook_id != notebook_id
                or _dismissed_suggestion(landed)
            ):
                raise
            return landed
        if item.id != write.id:
            return item
        self._event("memory_lifecycle", item, action="answer_confirmed")
        self._maybe_schedule_kg(item, extract_kg)
        return self._schedule_embed(item)

    def update(
        self, memory_id: str, user_id: str, patch: MemoryUpdate | Mapping[str, Any]
    ) -> MemoryRecord:
        current = self.get(memory_id, user_id)
        if current.status not in {"candidate", "confirmed"}:
            raise ValueError(f"cannot edit {current.status} memory")
        values, reason = self._patch(patch)
        if not values:
            return current
        item = self.store.update_with_revision(
            memory_id,
            user_id,
            values,
            expected={"candidate", "confirmed"},
            changed_by=user_id,
            reason=reason or "updated",
        )
        self._event("memory_lifecycle", item, action="updated")
        if item.status != "confirmed":
            return item
        if (
            self.memory_kg is not None
            and self.memory_kg.memory_source_id(item.id) is not None
            and self.memory_kg.memory_kg_eligible(item.notebook_id)
        ):
            # Re-extract edited content, but only while the notebook is still
            # eligible: if it became base (or KG was turned off) after the
            # source was created, "base never auto-extracts" bars re-ingest —
            # the stale derived source is left untouched until a rebuild.
            self.kg_ingest_scheduler(self._kg_ingest_job, (item.id, item.created_by))
        return self._schedule_embed(item)

    def confirm(
        self,
        memory_id: str,
        user_id: str,
        patch: MemoryUpdate | Mapping[str, Any] | None = None,
    ) -> MemoryRecord:
        # dict-or-model read, mirroring _patch's normalization (the signature
        # accepts a plain Mapping, where getattr would be blind).
        extract_kg = (
            patch.get("extract_kg")
            if isinstance(patch, Mapping)
            else getattr(patch, "extract_kg", None)
        )
        values, reason = self._patch(patch)
        item = self.store.transition_with_revision(
            memory_id,
            user_id,
            {"candidate"},
            "confirmed",
            fields=values,
            changed_by=user_id,
            reason=reason or "confirmed",
            # An adopted suggestion re-sends its provenance and revisions
            # (D15(a)); the store does nothing for any other candidate.
            resync_children=True,
        )
        return self._after_adoption(item, extract_kg is not False, action="confirmed")

    def reject(self, memory_id: str, user_id: str) -> MemoryRecord:
        item = self.store.transition_with_revision(
            memory_id,
            user_id,
            {"candidate"},
            "rejected",
            fields=None,
            changed_by=user_id,
            reason="rejected",
        )
        self._event("memory_lifecycle", item, action="rejected")
        return item

    def deprecate(self, memory_id: str, user_id: str) -> MemoryRecord:
        item = self.store.transition_with_revision(
            memory_id,
            user_id,
            {"confirmed"},
            "deprecated",
            fields=None,
            changed_by=user_id,
            reason="deprecated",
        )
        self._event("memory_lifecycle", item, action="deprecated")
        if self.memory_kg is not None:
            self.memory_kg.remove_memory_source(item.id)
        return item

    def _remove_derived_rows(self, refs: Sequence[tuple[str, str]]) -> None:
        """Remove everything projected from a page of Memory rows.

        ``refs`` are ``(memory_id, notebook_id)`` pairs the caller already
        verified belong to the acting user. One read resolves which of them
        have a hidden derived source; a Memory without one costs nothing more.
        The sources that exist are removed in ONE transaction by
        ``remove_memory_sources`` — the same teardown ``delete_source`` runs,
        over the whole page — with the Memory-specific steps inside it (wired
        into ``SourceIngestionService`` at composition, so every Memory-source
        removal runs them: deprecate, a transfer's move and the post-ingest
        cleanup too):

        1. ``detach_memory_projection_on``, right after the sources are
           locked: strip their evidence from objects another source owns (a
           manually merged shared object loses that evidence and stays; the
           foreign rows are locked in one id-ordered statement), and remove
           the WHOLE concept clusters of their objects plus the merge and
           conflict candidates naming them;
        2. the teardown: elements, element vectors, KG objects, relations,
           facts, cluster member rows, reverse-index rows, the source rows;
           each notebook's graph marked dirty once; a source a concurrent
           purge already removed counts as removed;
        3. ``drop_memory_lexical_rows_on``: the lexical-index rows of the
           objects step 2 deleted (SQLite; only rows whose object is gone).

        Statements per page do not grow with the page's Memory count beyond
        the object-delete pages (one per 500 objects). Runs BEFORE the Memory
        rows are deleted (``sources.memory_id`` is not a foreign key: a source
        whose Memory row is gone is an orphan nothing can find again), and
        once more after (see ``_purge_page``). No KG service wired means this
        service never created a projection."""
        if self.memory_kg is None:
            return
        sources = self.store.derived_memory_sources(refs)
        if not sources:
            return
        self.memory_kg.remove_memory_sources(
            [source_id for _, source_id, _ in sources]
        )

    def _purge_page(self, user_id: str, refs: Sequence[tuple[str, str]]) -> int:
        """Hard-delete one page (at most ``_PURGE_PAGE``) of the user's Memory
        with everything derived from it; returns the Memory rows deleted.

        The derived rows go first, then the rows themselves (withdrawing their
        live promotion proposals in the same transaction), then the derived
        rows once more: a KG ingest job still running for one of these
        Memories can publish its source between the first removal and the row
        delete, and its own post-ingest recheck may have run before the row
        was gone — the same window ``transfer``'s move closes the same way
        (P1-C, round 6). The second lookup finds nothing in the normal case.

        The row delete commits on its own, so a failure of that second
        removal cannot take the deletion back: it raises
        ``_PurgeCleanupFailed`` carrying the committed count, and every
        caller reports those rows as deleted (a source left behind is an
        orphan the orphan sweep removes)."""
        self._remove_derived_rows(refs)
        deleted = self.store.bulk_delete_memories(
            user_id, [memory_id for memory_id, _ in refs]
        )
        try:
            self._remove_derived_rows(refs)
        except Exception as exc:
            raise _PurgeCleanupFailed(deleted) from exc
        return deleted

    def delete_open_suggestions(self, user_id: str, memory_ids: Sequence[str]) -> int:
        """Delete those of ``memory_ids`` that are the caller's OPEN system
        suggestions at the moment of deletion (the store judges the locked
        row, so one adopted or dismissed meanwhile stays); audited per
        notebook like ``bulk_delete``. Open suggestions carry no derived rows
        (embedding and KG only follow adoption). Returns how many went."""
        refs = dict(self.store.owned_memory_refs(user_id, memory_ids))
        deleted = self.store.delete_open_suggestions(user_id, list(refs))
        per_notebook: dict[str, int] = {}
        for memory_id in deleted:
            notebook_id = refs.get(memory_id)
            if notebook_id is not None:
                per_notebook[notebook_id] = per_notebook.get(notebook_id, 0) + 1
        for notebook_id, count in sorted(per_notebook.items()):
            self._audit_purge("delete_open_suggestions", notebook_id, user_id, count)
        return len(deleted)

    def _audit_purge(
        self, action: str, notebook_id: str, user_id: str, count: int
    ) -> None:
        """Content-free audit line for a purge of several Memory rows."""
        self.event_log.emit(
            {
                "kind": "memory_purge",
                "action": action,
                "notebook_id": notebook_id,
                "user_id": user_id,
                "count": count,
            }
        )

    def delete(self, memory_id: str, user_id: str) -> None:
        item = self.get(memory_id, user_id)
        refs = [(item.id, item.notebook_id)]
        # Same three steps as ``_purge_page``; the single-row store delete
        # keeps its KeyError (404) when the row vanished concurrently.
        self._remove_derived_rows(refs)
        self.store.delete_memory(memory_id, user_id)
        self._remove_derived_rows(refs)
        self._event("memory_lifecycle", item, action="deleted")

    def bulk_delete(self, user_id: str, memory_ids: Sequence[str]) -> int:
        # The store reads the same owned subset its delete will remove
        # (creator only, not read access), so no derived row survives a
        # deleted Memory and no other user's projection is ever touched.
        # Deliberately no notebook-lifecycle gate (unlike the single delete,
        # which reads through get()): a notebook stuck in `importing` must
        # still let its author clear their own Memory.
        refs = self.store.owned_memory_refs(user_id, memory_ids)
        failure: BaseException | None = None
        try:
            deleted = self._purge_page(user_id, refs) if refs else 0
        except _PurgeCleanupFailed as exc:
            # The rows are gone: audit them, then fail with the real cause.
            deleted, failure = exc.deleted, exc.__cause__
        per_notebook: dict[str, int] = {}
        for _memory_id, notebook_id in refs:
            per_notebook[notebook_id] = per_notebook.get(notebook_id, 0) + 1
        for notebook_id, count in sorted(per_notebook.items()):
            self._audit_purge("bulk_delete", notebook_id, user_id, count)
        if failure is not None:
            raise failure
        return deleted

    # ------------------------------------------------------------ self-exit
    def exit_disclosure(self, notebook_id: str, user_id: str) -> MemberExitCounts:
        """What leaving this notebook would delete of the caller's own Memory:
        ``memory_count`` of "your memories" (every status except unadopted
        system suggestions -- the number the exit acknowledges) and
        ``suggestion_count`` unadopted system suggestions besides (G10). Both
        zero when the caller is not a member, or would keep reading it as its
        owner or through a grant."""
        snapshot = self.store.member_exit_snapshot(notebook_id, user_id, claim=False)
        return MemberExitCounts(
            memory_count=snapshot.memory_count,
            suggestion_count=snapshot.suggestion_count,
        )

    def group_exit_preview(
        self, group_id: str, user_id: str
    ) -> list[dict[str, Any]]:
        """What leaving ``group_id`` hides of the caller's own Memory: the
        notebooks the caller stops reading once their membership of that
        group ends, each with its name and how many of the caller's Memory
        items (every status) it holds; notebooks holding none are left out.
        Leaving a group deletes no Memory (``remove_member`` drops the one
        ``group_members`` row). Rejoining shows them again wherever the
        rejoined member reads again: a notebook shared with the group's admins
        only comes back only to someone who rejoins as an admin (an invite
        link joins as a plain member). Ordered by name, then id —
        the same on both backends whatever the database collation."""
        rows = self.store.group_exit_memory_preview(group_id, user_id)
        return sorted(rows, key=lambda row: (row["name"], row["notebook_id"]))

    def leave_notebook(
        self, notebook_id: str, user_id: str, acknowledged_memory_count: int | None,
    ) -> MemberExitOutcome:
        """Leave only this edge, counting personal Memory and suggestions apart.

        The claim writes nothing. Finish rechecks surviving authority under the
        common member/grant locks; adoption after claim keeps that memory and
        prevents any further deletion. Cleanup follows only a last-edge exit.
        """
        return self._leave(
            notebook_id, user_id, acknowledged_memory_count,
            snapshot=self.store.member_exit_snapshot(notebook_id, user_id, claim=True),
            finish=lambda token, allow: self.store.finish_member_exit(
                notebook_id, user_id, token, allow_suggestion_delete=allow
            ),
            disclosure=self.exit_disclosure,
        )

    def collaboration_exit_disclosure(self, notebook_id: str, user_id: str) -> MemberExitCounts:
        """The caller's named-grant exit disclosure, under the same count rules."""
        snapshot = self.store.grant_exit_snapshot(notebook_id, user_id, claim=False)
        return MemberExitCounts(snapshot.memory_count, snapshot.suggestion_count)

    def leave_collaboration(
        self, notebook_id: str, user_id: str, acknowledged_memory_count: int | None,
    ) -> MemberExitOutcome:
        """Leave only this edge, counting personal Memory and suggestions apart.

        The claim writes nothing. Finish rechecks surviving authority under the
        common member/grant locks; adoption after claim keeps that memory and
        prevents any further deletion. Cleanup follows only a last-edge exit.
        """
        return self._leave(
            notebook_id, user_id, acknowledged_memory_count,
            snapshot=self.store.grant_exit_snapshot(notebook_id, user_id, claim=True),
            finish=lambda token, allow: self.store.finish_grant_exit(
                notebook_id, user_id, token, allow_suggestion_delete=allow
            ),
            disclosure=self.collaboration_exit_disclosure,
        )

    def _leave(
        self, notebook_id: str, user_id: str, acknowledged_memory_count: int | None, *,
        snapshot: Any,
        finish: Callable[[Any, bool], MemberExitCompletion],
        disclosure: Callable[[str, str], MemberExitCounts],
    ) -> MemberExitOutcome:
        """Shared acknowledged purge; only a successful last-edge finish deletes drafts."""
        claimed, suggestions = snapshot.memory_count, snapshot.suggestion_count
        if (acknowledged_memory_count or 0) != claimed:
            raise ExitDisclosureRequired(claimed, suggestions)
        if not snapshot.is_member:
            return MemberExitOutcome(0, 0)
        deleted = 0
        refs = [(memory_id, notebook_id) for memory_id in snapshot.memory_ids]
        try:
            for offset in range(0, len(refs), _PURGE_PAGE):
                deleted += self._purge_page(user_id, refs[offset:offset + _PURGE_PAGE])
        except Exception as exc:
            if isinstance(exc, _PurgeCleanupFailed):
                deleted += exc.deleted
            raise self._exit_failed(notebook_id, user_id, deleted, claimed, disclosure) from exc
        try:
            # A zero-deletion claim that retained access cannot silently turn
            # into deleting newly disclosed drafts when the other edge exits.
            allow = not snapshot.keeps_access or acknowledged_memory_count is not None
            completed = finish(snapshot.membership_token, allow)
        except Exception as exc:
            raise self._exit_failed(notebook_id, user_id, deleted, claimed, disclosure) from exc
        drafts = completed.deleted_suggestion_count
        remaining = completed.memory_count
        self._audit_exit(notebook_id, user_id, deleted + drafts, finished=completed.ended)
        if remaining or (not completed.ended and completed.remaining_suggestion_count):
            if deleted:
                raise MemberExitIncomplete(deleted, remaining, drafts)
            raise ExitDisclosureRequired(remaining, completed.remaining_suggestion_count)
        outcome = MemberExitOutcome(deleted, drafts, ended=completed.ended)
        if completed.keeps_access or not completed.ended:
            return outcome
        try:
            self.membership.forget_member_state(notebook_id, user_id)
        except Exception as exc:
            self.event_log.logger.warning("member exit overlay cleanup failed (%s)", type(exc).__name__)
        return outcome

    def _exit_failed(
        self, notebook_id: str, user_id: str, deleted: int, claimed: int,
        disclosure: Callable[[str, str], MemberExitCounts],
    ) -> "MemberExitFailed":
        """Only a committed finish deletes drafts; a failed purge reports exact personal deletions."""
        self._audit_exit(notebook_id, user_id, deleted, finished=False)
        return MemberExitFailed(
            deleted, self._remaining_after_failure(notebook_id, user_id, claimed - deleted, disclosure),
        )

    def _audit_exit(
        self, notebook_id: str, user_id: str, deleted: int, *, finished: bool
    ) -> None:
        if deleted:
            action = "member_exit" if finished else "member_exit_partial"
            self._audit_purge(action, notebook_id, user_id, deleted)

    def _remaining_after_failure(
        self, notebook_id: str, user_id: str, fallback: int,
        disclosure: Callable[[str, str], MemberExitCounts] | None = None,
    ) -> int:
        """Read the same edge's remaining personal count, or known purge arithmetic on DB failure."""
        try:
            return (disclosure or self.exit_disclosure)(notebook_id, user_id).memory_count
        except Exception as exc:
            self.event_log.logger.warning("member exit remaining count failed (%s)", type(exc).__name__)
            return max(fallback, 0)

    # ---------------------------------------------------------------- export
    def export_markdown(self, notebook_id: str, user_id: str) -> "MemoryExport":
        """The caller's own Memory in one notebook as a Markdown document,
        yielded in pieces. Manual/Agent records and adopted system suggestions
        are included across statuses (candidates are marked). Unadopted system
        suggestions are omitted and counted separately; nothing of other users.

        Everything is read NOW, before the first piece exists: the read check
        and every item in one snapshot read (``memory_export_snapshot``: one
        read-only transaction whose length is the server's reads, never the
        client's download; its first statement decides readability and the
        deletion window, and yields the notebook's name for the file). A
        purge running at the same time — this member's exit from another tab
        or device, a delete, a transfer's move, a deletion window's promotion
        — either committed before the snapshot (those items are not in it) or
        after (the file still has them all): the download can never silently
        stop part-way. A notebook inside its deletion window exports like a
        live one, with one more header line naming the deadline; once the
        window has closed the read raises ``DeleteWindowClosedError`` (HTTP
        404 ``delete_window_closed``). Nothing to export raises
        ``NothingToExport`` (HTTP 404) instead of handing out an empty file.
        Memory use: the items are held while the file is sent; their content
        is capped at ``export_max_bytes`` (``MEMORY_EXPORT_MAX_BYTES``) — past
        it the read stops with ``MemoryExportTooLarge`` (HTTP 413)."""
        snapshot = self.store.memory_export_snapshot(
            notebook_id, user_id, page_size=_EXPORT_PAGE,
            max_bytes=self.export_max_bytes, now=self.now(),
        )
        if not snapshot.items:
            raise NothingToExport()
        return MemoryExport(
            title=snapshot.title,
            pieces=self._export_pieces(
                snapshot.items, snapshot.title, snapshot.delete_after,
                omitted_suggestions=snapshot.omitted_suggestion_count,
            ),
        )

    def delete_window_state(self, notebook_id: str, user_id: str) -> str | None:
        """Where ``notebook_id`` stands for the caller's two Memory exits right
        now (``classify_delete_window``): the routes' early check."""
        return self.store.delete_window_state(notebook_id, user_id, now=self.now())

    def _export_pieces(
        self,
        items: Sequence[MemoryRecord],
        notebook_title: str,
        delete_after: str | None = None,
        *,
        omitted_suggestions: int = 0,
    ) -> Iterator[str]:
        now = self.now()
        yield (
            f"# {_one_line(notebook_title) or '笔记本'} · 我的记忆\n\n"
            f"导出时间：{now}\n\n"
            "只包含你本人在这本笔记本里的记忆。标为「候选」的尚未确认；"
            "退出这本共享笔记本时，这里列出的全部记忆都会被永久删除；"
            "退出群组不会删除它们。\n"
        )
        if omitted_suggestions > 0:
            # Drafts are not exported (design §6.3); the header says so.
            yield f"\n另有 {omitted_suggestions} 条未处理的系统建议未导出。\n"
        if delete_after is not None:
            yield (
                "\n这本笔记本已被所有者删除，"
                f"{_export_instant(delete_after, now)}起其中的全部内容"
                "（包括这些记忆）将被永久删除。\n"
            )
        for index, item in enumerate(items, start=1):
            yield _export_section(index, item)
        yield f"\n---\n\n共导出 {len(items)} 条记忆。\n"

    def get(self, memory_id: str, user_id: str) -> MemoryRecord:
        return self.store.memory_for_user(memory_id, user_id)

    def list_memories(
        self,
        user_id: str,
        notebook_id: str | None = None,
        status: str | None = None,
        origin: str | None = None,
        query: str = "",
        offset: int = 0,
        limit: int = 50,
    ) -> PaginatedMemories:
        if notebook_id is not None:
            self._require_notebook(notebook_id, user_id)
        return self.store.list_memories(
            user_id,
            notebook_id=notebook_id,
            status=status,
            origin=origin,
            query=query,
            offset=offset,
            limit=limit,
        )

    def answer_memory_links(
        self, notebook_id: str, user_id: str, answer_ids: Sequence[str]
    ) -> dict[str, str]:
        unique_ids = list(
            dict.fromkeys(str(answer_id) for answer_id in answer_ids if answer_id)
        )
        if len(unique_ids) > 200:
            raise ValueError("answer_ids may contain at most 200 unique values")
        self._require_notebook(notebook_id, user_id)
        return self.store.answer_memory_links(notebook_id, user_id, unique_ids)

    def answer_memory_link_view(
        self, notebook_id: str, user_id: str, answer_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        """``POST /notebooks/{id}/answer-memory-links`` in one read (design
        §5.3, G15): ``links`` (answer -> memory id, unadopted suggestions left
        out, exactly ``answer_memory_links``) and ``states`` (answer ->
        ``{memory_id, status, suggested}``, drafts included)."""
        unique_ids = list(
            dict.fromkeys(str(answer_id) for answer_id in answer_ids if answer_id)
        )
        if len(unique_ids) > 200:
            raise ValueError("answer_ids may contain at most 200 unique values")
        self._require_notebook(notebook_id, user_id)
        return self.store.answer_memory_link_rows(notebook_id, user_id, unique_ids)

    def transfer_out_of_delete_window(
        self, user_id: str, notebook_id: str, target_notebook_id: str,
        *, after: str | None = None,
    ) -> dict:
        """「转移到我的笔记本」(ruling 2026-10-22, the fifth deletion-window
        exit): move the caller's ``confirmed`` Memory items the move rule
        accepts out of ``notebook_id`` -- a notebook inside its deletion window
        -- into ``target_notebook_id`` (a live notebook the caller owns).
        Always ``move``, ``extract_kg`` as the Memory page's transfer defaults
        it (on); the server picks the items (``delete_window_transferable_ids``),
        candidates and proposed items stay behind. Each item goes through
        ``transfer``'s own checks and lands in its result list, same shape.

        One page per call: at most ``DELETE_WINDOW_TRANSFER_PAGE_SIZE`` items
        in id order after ``after`` (the previous page's ``next_after``). The
        answer is ``{"results", "remaining", "next_after"}``: ``remaining``
        counts the transferable items after this page, so a client repeats
        until it is 0. Every page re-checks the window: its instant is taken
        once, before anything is read, and each item re-reads under it
        (``_transfer_source``); once the promotion has committed, the items
        not yet moved fail one by one with ``delete_window_closed`` and the
        ones already moved stay moved -- also if the owner cancels later.

        One transfer at a time per (caller, notebook)
        (``delete_window_transfer_claim``): two at once would both copy an
        item before either removed it. The second gets
        ``DeleteWindowTransferInProgressError`` at once.

        Raises ``KeyError`` (unreadable / missing: 404),
        ``NotInDeleteWindowError`` (a live notebook: 409),
        ``DeleteWindowClosedError`` (404 ``delete_window_closed``),
        ``DeleteWindowTransferInProgressError`` (409) and ``PermissionError``
        (the target is not a live notebook the caller owns: 404)."""
        with self.store.delete_window_transfer_claim(notebook_id, user_id) as held:
            if not held:
                raise DeleteWindowTransferInProgressError(notebook_id)
            now = self.now()
            state = self.store.delete_window_state(notebook_id, user_id, now=now)
            if state is None:
                raise KeyError(notebook_id)
            if state == WINDOW_LIVE:
                raise NotInDeleteWindowError(notebook_id)
            if state == WINDOW_CLOSED:
                raise DeleteWindowClosedError(notebook_id)
            ids = self.store.delete_window_transferable_ids(
                notebook_id, user_id, now=now, after=after,
                limit=DELETE_WINDOW_TRANSFER_PAGE_SIZE,
            )
            results = self.transfer(
                user_id, ids, target_notebook_id, "move", True,
                delete_window=(notebook_id, now),
            )
            next_after = ids[-1] if ids else after
            remaining = self.store.delete_window_transferable_count(
                notebook_id, user_id, now=now, after=next_after,
            )
        return {"results": results, "remaining": remaining, "next_after": next_after}

    def _window_source_gone(
        self, delete_window: "tuple[str, Any] | None", memory_id: str
    ) -> bool:
        """A window transfer whose conditional delete matched nothing because
        the source row is gone: the notebook's own delete (after the
        promotion) removed it after the copy committed. The item did leave
        the notebook, so it counts as moved, not as "copied, source kept"."""
        return delete_window is not None and not self.store.memory_row_exists(memory_id)

    def _transfer_source(
        self, memory_id: str, user_id: str, delete_window: "tuple[str, Any] | None"
    ) -> MemoryRecord:
        """The source item of one ``transfer`` step. Outside a deletion-window
        transfer: the caller's own Memory under the ordinary live read. Inside
        one (``delete_window`` = ``(notebook_id, instant)``): under the window
        read at that instant, and only from that notebook. When the item can
        no longer be read the step fails with the reason that holds
        (``delete_window_failure_code``): ``delete_window_closed`` once the
        window has closed (promoted, or the notebook already gone),
        ``not_readable`` when the caller lost access while it is still open;
        a missing item stays a plain failure."""
        if delete_window is None:
            return self.store.memory_for_user(memory_id, user_id)
        notebook_id, instant = delete_window
        try:
            source = self.store.memory_for_user(
                memory_id, user_id, delete_window_now=instant
            )
        except KeyError:
            code = self.store.delete_window_failure(notebook_id, user_id, now=instant)
            if code == DELETE_WINDOW_CLOSED_CODE:
                raise _TransferRejected(
                    "删除时间已到，记忆已无法转移", error_code=code,
                )
            if code == MEMORY_NOT_READABLE_CODE:
                raise _TransferRejected(
                    "你已无法读取这本笔记本，记忆无法转移", error_code=code,
                )
            raise
        if source.notebook_id != notebook_id:
            raise KeyError(memory_id)
        return source

    def transfer(
        self,
        user_id: str,
        memory_ids: "Sequence[str]",
        target_notebook_id: str,
        mode: str,
        extract_kg: bool = True, delete_window: "tuple[str, Any] | None" = None,
    ) -> list[dict]:
        if mode not in {"copy", "move"}:
            raise ValueError(f"unknown transfer mode: {mode}")
        # 目标必须当前用户 owner（memory 私有；两端都是我）
        if not self.notebooks.user_can_access_notebook(target_notebook_id, user_id):
            raise PermissionError(target_notebook_id)
        results: list[dict] = []
        for memory_id in memory_ids:
            try:
                source = self._transfer_source(memory_id, user_id, delete_window)
                if source.notebook_id == target_notebook_id:
                    raise ValueError("源与目标不能是同一个 notebook")
                if source.status != "confirmed":
                    raise ValueError("只能传输 confirmed 状态的 memory")
                # P1-2（PR review round 5，与下面紧邻的 round 3 P1-2 是两件不同
                # 的事，编号撞了纯属巧合）：move 专属的一道新校验，挡在
                # promotion_state == "proposed" 的 memory 前面。这条 memory 在
                # Track-F 基础知识库审批队列里有一行活的 promotion_candidates
                # （governance_store.insert_promotion_candidate 写
                # object_id=item.id, object_type='memory'；knowledge_
                # governance.py 的 propose_memory_promotion 调用链确认了这一
                # 点）。那张表没有指向 memory_items 的外键（migrations.py 的
                # DDL：object_id 只是 TEXT NOT NULL，没有 REFERENCES）——move
                # 删掉这行 memory 之后，那条 promotion_candidates 行会变成孤儿：
                # 继续躺在 admin 的审批队列里，approve 时因为 memory_id 查不到
                # 而失败（memory_store.promotion_rows_on 的 SELECT 找不到行），
                # 且没有任何 UI 路径能清理它。
                #
                # 只挡 'proposed'，不挡 'none'/'approved'/'rejected'——状态
                # 名先核实过，不是猜的：memory_items.promotion_state 自己的
                # CHECK 约束只有这四个取值（migrations.py），且没有任何写路径
                # 会把 'under_review' 写进这一列（那是 promotion_candidates.
                # status 自己独有的中间态——governance_store.
                # active_promotion_for_object 判"是否有活跃候选"用的是
                # `status NOT IN ('approved','rejected')`，proposed/
                # under_review 两个候选状态都算活跃，但 memory 行侧只会看到
                # 'proposed'，因为没有代码把 under_review 同步下来）。换句话
                # 说，从这条 memory 自己的字段看，'proposed' 已经覆盖了
                # promotion_candidates 侧全部「活跃、没有外键、删了就变孤儿」
                # 的状态，不存在一个 under_review 候选能靠某种 memory 侧状态
                # 蒙混过关。'approved' 刻意放行：那一刻 knowledge_objects 里
                # 已经落了一份独立存在的 base KG 对象（governance_store.
                # approve_memory_promotion_in_transaction），不再依赖这条
                # memory 行本身存活，删掉它不会孤立任何东西。
                #
                # 只挡 move：copy 的源分毫不动，promotion_candidates 那行还
                # 好好指着原地不动的源，继续可审批；新副本是全新 memory，
                # provenance 走 imported_from 单独嵌套（见下面的注释），天然
                # promotion_state='none'，不会被这条判据碰到。
                #
                # 位置选在这里（早于下面 create_copy_with_initial_revision
                # 建副本）：这是个纯拒绝分支，不涉及任何并发时序判据，越早
                # 挡掉越好——不需要等到收尾阶段才发现，也不会有副作用需要撤销
                # （下面还没有任何写发生）。抛出的 ValueError 落进本方法既有的
                # 宽 except（下面第二段/循环体外层）转成
                # status="failed"/ok=False——复用现成的错误上报路径，不发明
                # 新的结果形状。
                if mode == "move" and source.promotion_state == "proposed":
                    # PR review round 8 P2-A：_TransferRejected（普通
                    # ValueError 的薄子类）带上 error_code="promotion_proposed"
                    # ——前端靠它把这一条从"N 条失败，请稍后重试"的通用兜底里
                    # 摘出来，单独给一条指向审核（管理员的「内容审核」）的提示
                    # （重试对这一条永远无效，通用文案在这里是误导）。
                    raise _TransferRejected(
                        "该 Memory 正在提升到公共知识库的审批队列中，无法移动；"
                        "请先在审批中心处理该提案后再移动",
                        error_code="promotion_proposed",
                    )
                # P1-2（PR review round 3）：move 收尾用的并发编辑判据在这里、
                # 尽量早地捕获——不能晚于下面 create_copy_with_initial_
                # revision 用 source 建副本那一步。位置理由和 knowhow 那边
                # move_table 捕获 source_fingerprint 一致（越早越好：即便并
                # 发编辑恰好卡在这次捕获和下面建副本之间，副本拷到的也已经
                # 是编辑后的新内容，届时收尾那次复核顶多多算一次"变了"，误
                # 判进 copied_source_not_removed——安全的方向，不会把这次
                # 误判成"没变"而删掉新内容）。embedding_revision 是这个文件
                # 既有的乐观并发原语（_schedule_embed 同一模式）；source 刚
                # 读出来，字段必然仍然匹配，取到的就是它此刻的 revision 号
                # ——留给下面 mode == "move" 分支的原子删除做版本判据。
                #
                # PR review round 7 P1-A：这个同一个 revision 号现在还多担一
                # 份职责——原样传进下面的 create_copy_with_initial_revision，
                # 让它在自己的事务内核对「源此刻的 embedding_status=='ready'
                # 且 revision 与这里捕获的一致」才把向量拷给副本并标 ready。
                # 不发明第二个判据：这里已经是「拷贝这一刻，source 的内容对应
                # 哪个 revision」的唯一诚实答案，删源判据和拷向量判据没有理由
                # 用两个不同的数字。
                source_revision = self.store.embedding_revision(source.id, source)
                now = self.now()
                provenance = {
                    "imported_from": {
                        "notebook_id": source.notebook_id,
                        "memory_id": source.id,
                        "action": mode,
                        # 源 provenance 原样留档，但**必须**嵌在 imported_from
                        # 之下、绝不铺到顶层。两个理由缺一不可：
                        # ① 不能丢：ask_answer 出身的 memory，它的 answer_id/
                        #    question/citations/evidence_level 正是当初 confirm
                        #    它的依据。整份换掉会得到一条 status='confirmed'、
                        #    却不带任何佐证的 memory；move 还会删源 → 永久丢失。
                        # ② 不能铺到顶层：里面的 anchors/citations 指向的是**源**
                        #    notebook 的行，在目标 notebook 里根本解析不了。顶层
                        #    的键会被下游当作本 notebook 的活引用去渲染/跳转，
                        #    嵌一层才把语义钉死成"它在别处的来历存档"。
                        "source_provenance": dict(source.provenance or {}),
                    }
                }
                write = MemoryWrite(
                    id=self.new_id("memory"),
                    notebook_id=target_notebook_id,
                    created_by=user_id,
                    source_answer_id=None,
                    origin=source.origin,
                    status="confirmed",
                    title=source.title,
                    content_md=source.content_md,
                    tags=list(source.tags),
                    confirmed_by=user_id,
                    confirmed_at=now,
                    created_at=now,
                    updated_at=now,
                    provenance=provenance,
                )
                copied = self.store.create_copy_with_initial_revision(
                    write, source.id, user_id, f"从 {source.notebook_id} {mode}",
                    source_revision,
                )
                if copied.id != write.id:
                    # 兜底，防的是数据丢失而不是"不好看"：store 在插入撞唯一键时
                    # 会返回**已存在的那一行**（幂等语义）。真撞上了就意味着副本
                    # 根本没建成，而 copied 很可能就是源自己——下面 move 那步会把
                    # 它删掉，于是唯一一份数据凭空消失、还报成功。上面强制
                    # source_answer_id=None 已经堵掉了已知的撞键路径
                    # （idx_memory_answer_once），这里再结构性地兜一层：宁可整条
                    # 报失败（new_id=None，删源绝不会执行）。
                    raise ValueError("复制未生成新记录（疑似唯一键冲突），已中止")
                # ↓↓↓ 上一行返回时副本**已经 COMMIT**。从这里到本条目结束，每
                # 一步都是"既成事实之后的收尾"，所以整段收进一个宽 except：
                # 任何一步抛出都既不能让异常冒出 transfer()（会丢掉整批已处理
                # 条目的结果——包括前面几条已经删了源的 move），也不能落进外层
                # 那个 handler 被报成 new_id=None（"什么都没发生"）——那是谎报，
                # 副本就躺在目标 notebook 里。收尾分两类：
                #   ① 派生工作 _event/_maybe_schedule_kg/_schedule_embed。它们
                #      会真的抛：memory_kg_eligible 是两次无保护的 DB 读；
                #      kg_ingest_scheduler→ThreadPoolExecutor.submit 在池关闭/
                #      耗尽时抛 RuntimeError；_schedule_embed 里的
                #      embedding_revision 也在它自身 try 之前。一次成功的复制
                #      不该因为这些尽力而为的派生步骤而变成失败。
                #   ② move 的源清理（顺序见下面 AMENDMENT 1）。
                cleanup_error: str | None = None
                source_removed = False
                # round 10 P1-B（镜像 knowhow 侧 SourceCleanupFailed.reason）：
                # copied_source_not_removed 这个 status 目前把两种截然不同的
                # 成因压成同一句"源未删除"人话——(a) 下面的原子条件删除返回
                # False：源被有意保留下来保护一份并发编辑/状态流转/审批提案，
                # 不是清理失败；(b) 收尾这段真的抛了异常（remove_memory_
                # source/_maybe_schedule_kg/_schedule_embed……）：源确实原封
                # 未动。前端要对这两种给出截然不同的指引——(a) 时絮叨"删除源"
                # 会连带丢失那份被保留下来的编辑，只能是"弃用源"或"重新发起
                # 搬迁"；(b) 时源没有任何变化，弃用/删除都安全。默认
                # "cleanup_error"，只在原子删除真的返回 False 那一刻扳成
                # "source_changed"——和 knowhow 侧同一个"局部变量而非 isinstance
                # 判特定异常类型"的理由：即便扳过之后、真正 raise 之前的收尾
                # （下面重新排队 KG 抽取）自己又抛出别的异常，源确实是因为原子
                # 删除判定"变了"才被保留的，不该因为收尾工作本身失手就误判成
                # "删除安全"的 cleanup_error。
                retain_reason = "cleanup_error"
                try:
                    self._event(
                        "memory_lifecycle", copied, action=f"transfer_{mode}",
                        # 复审 Minor：这条事件此前只记了副本(copied)一侧，日志
                        # 里查不到"某条 memory 离开了源 notebook"——per-user 事件
                        # 日志是这里唯一的排障面，缺源信息等于缺了一半故事。
                        source_id=source.id, source_notebook_id=source.notebook_id,
                    )
                    self._maybe_schedule_kg(copied, extract_kg)
                    if copied.embedding_status != "ready":
                        self._schedule_embed(copied)
                    if mode == "move":
                        # AMENDMENT 1（来自 knowhow 表移动任务的教训）：先拆派生
                        # KG 源，再删 memory 行——顺序不能颠倒。sources.memory_id
                        # 不是外键，删除不会级联；若先删 memory 行、随后拆源那步
                        # 再失败，就会永久留下一条 memory_id 指向已删行的派生源：
                        # 在源 notebook 里仍被检索到，且没有任何 UI 路径能删它。
                        #
                        # 这个顺序保证的**只是**"没有东西变得不可达/不可回收"：
                        # 无论哪步失败，源 memory 行本身都还在，副本也在，用户看
                        # 得见也删得掉。它不保证无代价——如果 remove_memory_source
                        # 成功而 delete_memory 失败，派生 KG 源已经没了，源
                        # notebook 对这条 memory 的 KG/chunk 检索会一直降级到下次
                        # 重试或重建；而且重试整个 move 会再造一份副本（transfer
                        # 没有幂等键）。宁可留下需要人工对账的重复，也不留不可回收
                        # 的孤儿。
                        #
                        # P1-3（PR review round 2，数据丢失）：source 是这个循环
                        # 顶部读的一份快照，写副本用的就是它——从那一刻到这里之
                        # 间，用户完全可能编辑了标题/正文，或把它 deprecate 掉。
                        # 目标侧那份副本已经带着旧快照定死在库里；这里若照旧删
                        # 源，并发那次改动就随源一起永久消失（旧内容还可能反过
                        # 来配上并发改动触发的新向量，对不上号）。
                        #
                        # P1-2（PR review round 3：check-then-act 仍是竞态）：
                        # round 2 在这里加了一次 embedding_revision 复核，但复核
                        # 和真正的 delete_memory 是两条独立语句，中间还隔着
                        # remove_memory_source 这次真实的 DB 写——并发编辑完全
                        # 可能恰好卡在「复核通过」之后、「删源行」之前，这次复
                        # 核对它完全失明，行还是会被无条件删掉，编辑照样永久
                        # 丢失，且不会有任何异常：ok=True、status="moved"，悄
                        # 悄把新内容连同整条 memory 一起吞掉。
                        # delete_memory_if_unchanged 把「复核」和「删」折进
                        # DELETE 语句自己的 WHERE 子句——同一条 SQL 语句下，
                        # status='confirmed' AND revision 匹配要么一次性都满
                        # 足、要么整条语句零行生效，不存在"复核通过但状态已经
                        # 变了"这种窗口。判据用 source_revision（上面循环顶部
                        # 刚读到 source 时就近捕获的 revision 号），不是
                        # updated_at：最初试的就是 updated_at，但
                        # app.services.sqlite_repository._now 把时间戳截到整
                        # 秒（`datetime.now().replace(microsecond=0)`）——
                        # "副本提交"和"并发编辑落地"这两件事完全可能落在同一
                        # 秒内（这里的测试就在同一进程里背靠背发生），届时新
                        # 旧 updated_at 字符串相同，检查会把已经改过的行误判
                        # 成"没变"而删掉（本改动开发过程中用这个文件自己的用
                        # 例真实跑出过这个假阴性，才切到 revision）。revision
                        # 不存在这个问题：_mutate_with_revision 的
                        # _append_revision_on 每次调用都严格 +1 插一条新行，
                        # 不管改的是标题/正文/tags 还是仅仅状态流转（deprecate
                        # 走的也是 transition_with_revision），必定推高
                        # MAX(revision)，没有并列的可能。
                        # 返回 False 说明源在这最后一刻仍然对不上——两边都留：
                        # 副本已在目标（create_copy_with_initial_revision 早就
                        # COMMIT 了），源连同它的并发改动原样留在原地（即便上
                        # 一行 remove_memory_source 已经跑过、源的派生 KG 源没
                        # 了，也不是不可回收的孤儿——并发那次 update() 会在源
                        # 仍 eligible 时重新调度 KG 抽取，见 update() 定义）。
                        # 落进上面这个 try 自己的收尾 except：cleanup_error 被
                        # 记录、source_removed 保持 False，下面复用既有的
                        # copied_source_not_removed 结果契约（不发明新形状）
                        # ——两边都留，不丢失。
                        if self.memory_kg is not None:
                            self.memory_kg.remove_memory_source(source.id)
                        if not self.store.delete_memory_if_unchanged(
                            source.id, user_id, source_revision
                        ) and not self._window_source_gone(delete_window, source.id):
                            # round 10 P1-B：源确凿是因为原子删除的 WHERE 子句
                            # 未命中才被保留的——在任何后续收尾工作（下面的
                            # 重新排队 KG 抽取）有机会自己出错之前，先诚实记
                            # 下这一点。
                            retain_reason = "source_changed"
                            # P2-1（PR review round 4）：remove_memory_source 在
                            # 上一行已经真的把源的 KG 派生源删掉了——不管这次
                            # 原子删除最终判定"变了"保留源 memory 与否，那个
                            # 派生源都已经不在了。保留分支尤其致命：并发那次
                            # update()（正是它让下面这次原子删除判定"变了"）
                            # 自己执行时会去查 memory_source_id(...)，而这一
                            # 刻它已经是 None（就是上一行删的）——于是并发编
                            # 辑自己也会认为"没有派生源可重抽"而放弃重抽（见
                            # update() 自身的 memory_source_id(...) is not
                            # None 门控）。两边都不补，这条 confirmed memory
                            # 就永久从 KG 里消失，直到有人手工操作。
                            #
                            # 这里重新读一次源的最新状态——不是循环顶部那份
                            # 旧快照 source，它的 title/content/status 都可能
                            # 已经被这次并发编辑/状态流转带走——只有它此刻仍
                            # 然是 confirmed（不是被同一窗口内的并发 deprecate
                            # /reject 带走的状态）才重新排队抽取：一次 deprecate
                            # 是刻意让派生源消失的决定，重新排队会把它顶回
                            # 去，那是错的。复用 confirm() 已经在用的同一条
                            # _maybe_schedule_kg/_kg_ingest_job 路径（extract_kg
                            # 固定 True——这里恢复的是源"此刻本就该有"的 KG
                            # 状态，与这次 transfer() 调用方对新副本的抽取偏好
                            # 无关），不发明新机制。
                            try:
                                fresh_source = self.store.memory_for_user(
                                    source.id, user_id
                                )
                                if fresh_source.status == "confirmed":
                                    self._maybe_schedule_kg(fresh_source, True)
                            except KeyError:
                                pass  # 整行都没了：没有什么可重新抽取的
                            # 括注措辞（round 8 P1-B）：delete_memory_if_
                            # unchanged 的 WHERE 子句现在有两类互相独立的判据
                            # 会让它返回 False——revision 不匹配（这条分支原本
                            # 唯一覆盖的场景），或者 promotion_state 恰好在原
                            # 子删除那一刻是 'proposed'（新判据；那种情况下
                            # revision 完全可能对得上，就是这条 bug 本身的成因
                            # ——见 delete_memory_if_unchanged 自己的文档）。
                            # 不再点名"revision 复核未命中"这一个具体机制，
                            # 换成不预设成因的措辞，两类原因下都不失实。
                            raise RuntimeError(
                                "源 memory 在复制完成后被并发编辑、状态变更或"
                                "提交了知识库提升提案（原子删除条件未命中），"
                                "为避免丢失改动或孤立该提案，源未删除"
                            )
                        source_removed = True
                        # P1-C（PR review round 6）：一个在制品的 _kg_ingest_
                        # job 可能恰好在上面这次 remove_memory_source 已经真
                        # 实跑完、delete_memory_if_unchanged 还没落地这个窗口
                        # 里完成自己的 ingest_memory_source——它的 post-ingest
                        # 复检（_kg_ingest_job 自身逻辑）读到的 memory 此刻仍
                        # 是 confirmed（因为上一行的原子删除这一刻还没发生），
                        # 于是它自己判定"still_confirmed=True"、不会调用它自
                        # 己的收尾 remove_memory_source。而上一行的原子删除随
                        # 后按预期成功（这是一次没有并发编辑本体的普通
                        # move，revision 仍然匹配）——memory 行没了，但窗口期
                        # 内刚冒出来的这个派生源（sources.memory_id 指向一条
                        # 已经不存在的 memory）从此不再被任何东西引用，永久
                        # 留在库里、继续参与检索，直到有人手工清理。
                        #
                        # 一行保险：既然 memory 行现在确凿已经删除，再无条件
                        # 补一次 remove_memory_source 总是安全的——它自己的
                        # docstring 承诺"无派生源时幂等 no-op"，普通（无此窗
                        # 口竞态）的 move 会在这里第二次查到 None、直接返回，
                        # 不产生任何额外副作用；只有真撞上这个窗口时才有事可
                        # 删。失败与否都落进本方法既有的收尾 except（下面几
                        # 行）——不发明新的错误上报路径，且不会把已经确凿成
                        # 功的 move 结果改判成失败（source_removed 在这一行
                        # 之前就已置 True）。
                        if self.memory_kg is not None:
                            self.memory_kg.remove_memory_source(source.id)
                except Exception as exc:  # noqa: BLE001 — 见上：副本已提交，收尾
                    # 失败必须逐条上报，不能冒泡、也不能伪装成"没创建"。
                    cleanup_error = str(exc)
                    self._event(
                        "memory_lifecycle",
                        copied,
                        action=f"transfer_{mode}_followup_failed",
                        source_id=source.id,
                        error_type=type(exc).__name__,
                        error=cleanup_error,
                    )
                if mode == "copy":
                    # copy 模式没有"源清理"这一说：收尾失败最多丢掉派生工作
                    # （KG 抽取/嵌入调度），副本本身完整可用，仍算成功；失败细节
                    # 已进事件日志（与 _embed 标记 embedding 失败的既有惯例一致）。
                    outcome, ok, error, result_error_code = "copied", True, None, None
                elif source_removed:
                    outcome, ok, error, result_error_code = "moved", True, None, None
                else:
                    # move 承诺了"源会消失"，而它没消失——不能报成功。
                    outcome, ok = "copied_source_not_removed", False
                    error = f"复制已成功，但源未删除：{cleanup_error}"
                    # round 10 P1-B：这条 status 现在把 retain_reason 原样带出
                    # 去——"source_changed"（源保留是有意为之，前端绝不能引导
                    # 删除）还是 "cleanup_error"（源确实原封未动，删除/弃用都
                    # 安全）。ok=True 的两条分支上面固定 None：error 为空时
                    # error_code 不该非空（同 round 8 P2-A 定的那条不变量）。
                    result_error_code = retain_reason
                results.append(
                    {
                        "source_id": memory_id,
                        "new_id": copied.id,
                        "ok": ok,
                        "error": error,
                        "error_code": result_error_code,
                        "status": outcome,
                    }
                )
            except Exception as exc:  # noqa: BLE001 — 同下方收尾 except 一样的
                # 理由：这段循环体前半段（读源/校验/写副本）任何异常逃出去都会
                # 中止整个 for 循环——不只丢当前条目，连它之前已经成功、甚至
                # 已经删了源的 move 条目的结果也会被一起吞掉（transfer() 直接
                # 向上抛出，调用方连 results 都拿不到）。真实触发面不止
                # KeyError/ValueError：create_copy_with_initial_revision 在并发
                # 写者下可能吃到 sqlite3.OperationalError("database is locked")
                # （比如背景 KG/embed 任务同时在写），必须和下面的收尾 except
                # 一样宽，否则这一条会变成裸 500 而不是 per-item failed。
                results.append(
                    {
                        "source_id": memory_id,
                        "new_id": None,
                        "ok": False,
                        "error": str(exc),
                        # round 8 P2-A：只有 _TransferRejected 这一个异常类型
                        # 携带 error_code——这段 except 捕获的其它一切（普通
                        # ValueError 校验失败、并发 OperationalError……）都没
                        # 有这个属性，getattr 的默认值让它们诚实地留 None，
                        # 不是发明一个"未分类"的假 code。
                        "error_code": getattr(exc, "error_code", None),
                        "status": "failed",
                    }
                )
        return results
