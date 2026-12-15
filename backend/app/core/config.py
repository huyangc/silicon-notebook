import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, List, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.database_url import (
    database_identity,
    normalize_database_url,
    redact_database_url,
    sanitize_database_url_for_error,
)
from app.core.query_syntax import MAX_EXACT_PHRASE_CHARS

# 仓库根锚点：backend/app/core/config.py -> parents[3] = 仓库根。与
# event_logging.py 的 _ROOT_DIR 同口径。相对路径类的设置项（storage_dir、
# database_url 的 sqlite 路径部分）统一在下面的 model_validator 里锚定到此处，
# 使其与进程启动时的 CWD 无关（根治 `npm run dev`（cd backend/ 再起 uvicorn）
# 与离线 CLI（仓库根跑）解析到两个不同 .local 目录的「双 .local」问题）。
_ROOT_DIR = Path(__file__).resolve().parents[3]
_ENV_FILE_OVERRIDE = os.environ.get("SILICON_NOTEBOOK_ENV_FILE")
_ENV_FILE = (
    str(_ROOT_DIR / ".env")
    if _ENV_FILE_OVERRIDE is None
    else (_ENV_FILE_OVERRIDE.strip() or None)
)

# Multipart resource guard, intentionally fixed rather than a second deployment
# knob: one request may carry at most this many source files. The browser reads
# the value from /api/system/config so its staging behavior stays in lockstep.
SOURCE_UPLOAD_MAX_FILES_PER_BATCH = 20

# Canonical defaults also used by narrow compatibility adapters that are
# intentionally duck-typed in offline tools. Normal application composition
# always supplies ``Settings``; keeping these names here prevents those
# adapters from reintroducing anonymous result-changing literals.
DEFAULT_REASONING_PER_QUERY_LIMIT = 8
DEFAULT_CHUNK_KG_NODE_SEED_TOP_N = 20
DEFAULT_CHUNK_KG_RELATION_SEED_TOP_N = 10
DEFAULT_CHUNK_KG_MAX_DEPTH = 1
DEFAULT_CHUNK_KG_FAN_OUT = 8
DEFAULT_REPORT_RETRIEVAL_FANOUT = 8
DEFAULT_REPORT_PROBE_CHANNEL_CONCURRENCY = 2
DEFAULT_MODEL_CONTEXT_SAFETY_RATIO = 0.05
# ``ask.reflect_action`` budgets (design document §八).  ``0`` plugin actions is
# the deployment-level kill switch; there is deliberately no separate boolean.
DEFAULT_REASONING_MAX_PLUGIN_ACTIONS = 2
DEFAULT_REASONING_PLUGIN_ACTION_TIMEOUT_SECONDS = 8.0
DEFAULT_EXTERNAL_EVIDENCE_MAX_PER_RUN = 10
# The chunk fan-out's total worker ceiling ("library x sub-query" flattened into
# one table). ``Settings.chunk_fanout_max_workers`` declares it as its default
# AND ``retrieval_candidates._retrieve_chunks_multi`` falls back to it for the
# test doubles that stand in for ``self`` without any ``settings`` at all, so
# the two must be ONE literal: a silent drift between them would change the
# single-library fan-out's concurrency without any setting having moved. The
# constant lives here rather than in the services layer because ``config.py``
# must not depend on ``app.services``; the dependency points services -> config.
DEFAULT_CHUNK_FANOUT_MAX_WORKERS = 8



def env_file_diagnosis(root: "Path | None" = None) -> "tuple[Path, bool, list[str]]":
    """启动预检用:(期望的 .env 路径, 是否存在, 疑似改名残骸文件名列表)。

    pydantic-settings 对缺失的 env_file 静默跳过——曾把「.env 被改名成
    .env.local」演成整站默认空配置、embed 未配置、chunk 检索静默落进全库
    暴力路径的半小时假死。lookalike 只在 .env 缺失时收集(在位时留备份是
    合法习惯);.env.example 是提交进仓库的模板,永远排除。"""
    root = root or _ROOT_DIR
    env_path = root / ".env"
    if env_path.is_file():
        return env_path, True, []
    lookalikes = sorted(
        p.name for p in root.glob(".env.*")
        if p.is_file() and p.name != ".env.example"
    )
    return env_path, False, lookalikes


class _InvalidDatabaseUrl(str):
    """Safe replacement input that preserves a URL-validation reason."""

    def __new__(cls, sanitized: str, reason: str):
        value = super().__new__(cls, sanitized)
        value.reason = reason
        return value


class Settings(BaseSettings):
    """Runtime defaults and validation for common and advanced overrides.

    The curated .env.example intentionally exposes only common deployment
    choices; advanced settings are documented in the deployment reference.
    """

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    notebook_metadata_batch_chars: int = Field(
        12000, ge=4096, le=100000,
        validation_alias="NOTEBOOK_METADATA_BATCH_CHARS",
    )
    notebook_metadata_batch_sources: int = Field(
        16, ge=2, le=128,
        validation_alias="NOTEBOOK_METADATA_BATCH_SOURCES",
    )

    environment: str = Field("development", validation_alias="SILICON_NOTEBOOK_ENV")
    single_user_email: str = Field(
        "local-user@silicon-notebook.dev",
        validation_alias="SILICON_NOTEBOOK_SINGLE_USER_EMAIL",
    )
    single_user_name: str = Field(
        "Local Curator",
        validation_alias="SILICON_NOTEBOOK_SINGLE_USER_NAME",
    )
    # 用户系统：admin 初始密码（每次启动据此重置 admin 密码；改密=改此变量后重启）。
    admin_password: str = Field("admin", validation_alias="SILICON_NOTEBOOK_ADMIN_PASSWORD")
    # True 时无 token 的请求回退为 seeded admin（仅本地/测试用）；生产保持 False=强制登录。
    auth_optional: bool = Field(False, validation_alias="SILICON_NOTEBOOK_AUTH_OPTIONAL")
    # Authentication redirects use deployment-owned origins, never Host headers.
    auth_public_base_url: str = Field("", validation_alias="AUTH_PUBLIC_BASE_URL")
    auth_frontend_base_url: str = Field("", validation_alias="AUTH_FRONTEND_BASE_URL")
    # 内网部署只有 http 域名时的显式放行：两个认证 origin 可用非回环 http，生产也不再要求
    # https。代价是授权码与会话令牌在网络上明文传输、浏览器证明 cookie 不带 Secure；
    # 只在受信内网打开。默认关闭，未打开时非回环 http 仍在启动期被拒。
    auth_allow_insecure_http: bool = Field(False, validation_alias="AUTH_ALLOW_INSECURE_HTTP")
    auth_transaction_ttl_seconds: int = Field(
        600, ge=60, le=1800, validation_alias="AUTH_TRANSACTION_TTL_SECONDS"
    )
    auth_sso_session_seconds: int = Field(
        28800, ge=300, le=86400, validation_alias="AUTH_SSO_SESSION_SECONDS"
    )
    auth_provider_timeout_seconds: float = Field(
        15.0, gt=0, le=60, validation_alias="AUTH_PROVIDER_TIMEOUT_SECONDS"
    )
    auth_session_touch_interval_seconds: int = Field(
        300, validation_alias="AUTH_SESSION_TOUCH_INTERVAL_SECONDS"
    )
    # MCP 回答链接：前端公开访问地址（可含子路径；生产前端是 http://<IP>:3000，故允许 http）。
    public_web_base_url: str = Field("", validation_alias="PUBLIC_WEB_BASE_URL")
    # 可选：启动时自动确保存在一个全员可见的默认公共群组（如「公共电路库」），由系统管理员维护。
    default_public_group_name: str = Field("", validation_alias="DEFAULT_PUBLIC_GROUP_NAME")
    public_share_evidence_max_chars: int = Field(
        12000, ge=1200, le=100000, validation_alias="PUBLIC_SHARE_EVIDENCE_MAX_CHARS"
    )
    mcp_answer_link_ttl_hours: int = Field(
        168, ge=1, le=720, validation_alias="MCP_ANSWER_LINK_TTL_HOURS"
    )
    mcp_answer_link_grace_hours: int = Field(
        168, ge=0, le=720, validation_alias="MCP_ANSWER_LINK_GRACE_HOURS"
    )
    mcp_answer_preview_max_chars: int = Field(
        300, ge=40, le=2000, validation_alias="MCP_ANSWER_PREVIEW_MAX_CHARS"
    )
    # 每个笔记本「用户可见文档」数量的全局默认上限。管理员可在 app_settings 里覆盖
    # 全局默认、或给某用户单独设覆盖值(user_profiles.upload_document_limit);两者都
    # 缺省时回退到此值。pydantic-settings v2 下 Field(env=) 失效,必须用 validation_alias。
    user_upload_document_limit: int = Field(
        20, validation_alias="USER_UPLOAD_DOCUMENT_LIMIT"
    )
    # 单个用户上传来源文件的 MB 上限。这个 Settings 值是唯一真源：上传路由用
    # source_upload_max_bytes 作权威 413 校验，而已认证的浏览器取得同一解析后的
    # 字节数，在选择文件时提前拒绝。部署变量用 MB，避免要求运维手算字节。
    source_upload_max_mb: int = Field(
        50,
        gt=0,
        le=1024,
        validation_alias="SOURCE_UPLOAD_MAX_MB",
    )
    # URL 导入 SSRF 保护的豁免名单：逗号分隔的受信插件代理 origin（如与本服务
    # 同机部署的签名下载代理 http://127.0.0.1:8100；每项必须带 http/https scheme，
    # 裸 host:port 会被整项忽略）。origin 精确匹配（scheme/host 小写、端口显式
    # 归一，不同端口=不同 origin）才在 URL 导入的探测与解析下载中跳过「公网地址」
    # 这一条检查；协议/凭证/端口形态检查照常，豁免路径不触发 DNS 解析。空串
    # （默认）= 不豁免任何 URL，行为与接入前逐位一致。名单只来自本部署配置、
    # 绝不来自请求输入；探测半程的豁免只由插件端口适配器注入，解析下载半程按
    # 本配置对所有 URL 来源按 origin 命中生效（含 reparse）。
    url_import_trusted_proxy_hosts: str = Field(
        "",
        validation_alias="URL_IMPORT_TRUSTED_PROXY_HOSTS",
    )
    # 每用户模型配置策略。"fallback"(第一阶段)=用户没配则回退系统 env 默认；
    # "required"(第二阶段)=用户没配则该服务不可用(解析为 none，经 model_error 通道提示)。
    # Deployment-owned system model-service registry. An empty path explicitly
    # selects deterministic/offline model behavior; relative paths are anchored
    # to the repository root below so startup CWD cannot change the deployment.
    model_services_config: str = Field("", validation_alias="MODEL_SERVICES_CONFIG")
    # 用户裁决:「不配模型会静默降级,影响最终用户的使用。应该在服务启动的时候
    # check 模型配置文件,如果有没有配置的,则直接失败并报错(哪些没配置,或者多
    # 配置了哪些)。」因此只要给了非空 MODEL_SERVICES_CONFIG,它的 [bindings]
    # 必须覆盖 WORKLOADS 的全部工作负载、且不含未知或已退役的 id,否则
    # SystemModelServiceRegistry.load 直接拒绝启动。
    #
    # 设为 false 只是把同一条诊断从「拒绝启动」降级为「启动告警」,给运维一次
    # 临时放行——它不是产品默认,也不改变「未绑定的工作负载静默不可用」这个事实。
    # 空 MODEL_SERVICES_CONFIG 是另一回事(受支持的离线模式),不受本开关影响。
    model_bindings_strict: bool = Field(True, validation_alias="MODEL_BINDINGS_STRICT")
    model_context_safety_ratio: float = Field(
        DEFAULT_MODEL_CONTEXT_SAFETY_RATIO, ge=0, lt=1,
        validation_alias="MODEL_CONTEXT_SAFETY_RATIO")

    # Deployment-owned out-of-repo plugin manifest (TOML). Empty = no deployment
    # plugins; the frozen topology is then byte-identical to the built-in tuple. A
    # non-empty path that cannot be read or parsed is a startup failure, never a
    # silent downgrade — same posture as MODEL_SERVICES_CONFIG. Relative paths are
    # anchored to the repo root below.
    extensions_config: str = Field("", validation_alias="EXTENSIONS_CONFIG")

    # How often a serving process re-reads the admin runtime-toggle rows above
    # to converge its in-memory admission snapshot. Unlike EXTENSIONS_CONFIG
    # this changes nothing about which plugins are loaded — only how quickly a
    # process that did not perform the write notices one. The process that did
    # write republishes immediately, so this budget is purely the cross-process
    # lag an operator accepts; the floor keeps the poll off the database's hot
    # path and the ceiling keeps "eventually" inside a support call's patience.
    extension_admission_refresh_seconds: float = Field(
        3.0,
        ge=1,
        le=300,
        validation_alias="EXTENSION_ADMISSION_REFRESH_SECONDS",
    )

    notebook_question_source_limit: int = Field(
        20, ge=1, le=200, validation_alias="NOTEBOOK_QUESTION_SOURCE_LIMIT",
    )
    notebook_question_input_chars: int = Field(
        12000, ge=1000, le=100000, validation_alias="NOTEBOOK_QUESTION_INPUT_CHARS",
    )
    notebook_question_cache_entries: int = Field(
        128, ge=1, le=4096, validation_alias="NOTEBOOK_QUESTION_CACHE_ENTRIES",
    )
    notebook_question_retry_seconds: float = Field(
        60, ge=1, le=3600, validation_alias="NOTEBOOK_QUESTION_RETRY_SECONDS",
    )

    openai_compat_timeout_seconds: int = Field(
        60,
        validation_alias="OPENAI_COMPAT_TIMEOUT_SECONDS",
    )
    model_json_schema_probe_timeout_seconds: float = Field(
        30, ge=1, le=300,
        validation_alias="MODEL_JSON_SCHEMA_PROBE_TIMEOUT_SECONDS",
    )
    model_json_schema_failure_threshold: int = Field(
        2, ge=1, le=100,
        validation_alias="MODEL_JSON_SCHEMA_FAILURE_THRESHOLD",
    )
    # Extra attempts on transient connection/timeout errors (total = 1 + this).
    # We drive retries ourselves with the SDK's max_retries pinned to 0.
    openai_compat_max_retries: int = Field(
        2,
        validation_alias="OPENAI_COMPAT_MAX_RETRIES",
    )
    # 单次输出 token 上限(max_tokens)。全局默认应用到所有 LLM 生成调用(改写/扩展、
    # 冲突/合并预审、graph-reason、元信息等短输出);0=不传、由服务端默认。答案综合与
    # KG 抽取输出更长,各自走下方更高的专用上限(answer_max_tokens / kg_extract_max_tokens)。
    openai_compat_max_tokens: int = Field(
        8192,
        validation_alias="OPENAI_COMPAT_MAX_TOKENS",
    )
    # 答案综合(chunk/mix/reasoning/graph 最终答案)单次输出上限:长对比表 + 推理散文可能
    # 很长,给足 headroom 避免截断。注意与大输入共享模型总窗口,不宜盲目再调高。
    answer_max_tokens: int = Field(
        16384,
        validation_alias="ANSWER_MAX_TOKENS",
    )
    # Post-terminal extension work is cooperative and synchronous: a callback
    # already inside core I/O may finish, but the host starts no later
    # contribution after this point-owned wall-clock budget is exhausted.
    ask_post_completion_extension_timeout_seconds: float = Field(
        30.0,
        gt=0,
        le=300,
        validation_alias="ASK_POST_COMPLETION_EXTENSION_TIMEOUT_SECONDS",
    )
    report_post_completion_extension_timeout_seconds: float = Field(
        30.0,
        gt=0,
        le=300,
        validation_alias="REPORT_POST_COMPLETION_EXTENSION_TIMEOUT_SECONDS",
    )
    # Unlike the two budgets above, this one is spent BEFORE the user has an
    # answer: gap consultation runs inside the answer's latency, so every
    # second here is a second the reader waits. The one hard wall deadline
    # covers source discovery, query planning, selected contributors' probes
    # and consult calls, and the optional external supplement model call.
    ask_gap_consult_timeout_seconds: float = Field(
        4.0,
        gt=0,
        le=30,
        validation_alias="ASK_GAP_CONSULT_TIMEOUT_SECONDS",
    )
    # ``source.element_enricher`` budgets.  The mirror image of the gap-consult
    # one above: element enrichment runs inside a parse job, where nobody is
    # waiting on a streamed answer, so the point-wide hard deadline is minutes
    # rather than seconds.  It still covers a contribution's availability probe
    # as well as its ``enrich`` call, for the same reason — a plugin supplies
    # both halves and either can hang — and spending it ends the whole point.
    source_element_enricher_timeout_seconds: float = Field(
        120.0,
        gt=0,
        le=900,
        validation_alias="SOURCE_ELEMENT_ENRICHER_TIMEOUT_SECONDS",
    )
    # How many elements one parse may have enriched, across every
    # contribution.  A parsed source can carry tens of thousands of elements,
    # so this is a cap on the point's total output, not a per-plugin courtesy.
    source_element_enricher_max_proposals: int = Field(
        2048,
        ge=1,
        le=25_000,
        validation_alias="SOURCE_ELEMENT_ENRICHER_MAX_PROPOSALS",
    )
    # Bytes ONE contribution may add to this source's persisted element
    # metadata — the ``extensions`` subtree it owns, provenance envelope
    # included, plus the retrievable description.  This is the only bound on
    # how much a plugin can grow a notebook's own rows.
    source_element_enricher_max_metadata_bytes: int = Field(
        1_048_576,
        ge=1024,
        le=16_777_216,
        validation_alias="SOURCE_ELEMENT_ENRICHER_MAX_METADATA_BYTES",
    )
    # Characters in one candidate's description.  Separate from the byte
    # budget because the description is also appended to the element's ``text``
    # and therefore reaches the retrieval corpus, not just the detail view.
    source_element_enricher_max_description_chars: int = Field(
        8192,
        ge=1,
        le=65_536,
        validation_alias="SOURCE_ELEMENT_ENRICHER_MAX_DESCRIPTION_CHARS",
    )
    # Deployment Ask engines receive only bounded core-owned ports. These
    # values govern result-changing retrieval/model budgets and plugin-authored
    # trace egress, so none of their call sites may substitute literals.
    ask_plugin_engine_retrieval_max_k: int = Field(
        20, ge=1, le=500,
        validation_alias="ASK_PLUGIN_ENGINE_RETRIEVAL_MAX_K",
    )
    ask_plugin_engine_search_max_calls: int = Field(
        8, ge=1, le=100,
        validation_alias="ASK_PLUGIN_ENGINE_SEARCH_MAX_CALLS",
    )
    ask_plugin_engine_kg_search_max_calls: int = Field(
        16, ge=1, le=100,
        validation_alias="ASK_PLUGIN_ENGINE_KG_SEARCH_MAX_CALLS",
    )
    ask_plugin_engine_evidence_max_chars: int = Field(
        4000, ge=100, le=50_000,
        validation_alias="ASK_PLUGIN_ENGINE_EVIDENCE_MAX_CHARS",
    )
    ask_plugin_engine_prompt_max_chars: int = Field(
        32_000, ge=1, le=1_000_000,
        validation_alias="ASK_PLUGIN_ENGINE_PROMPT_MAX_CHARS",
    )
    ask_plugin_engine_model_max_calls: int = Field(
        4, ge=1, le=32,
        validation_alias="ASK_PLUGIN_ENGINE_MODEL_MAX_CALLS",
    )
    ask_plugin_engine_trace_max_steps: int = Field(
        32, ge=1, le=256,
        validation_alias="ASK_PLUGIN_ENGINE_TRACE_MAX_STEPS",
    )
    ask_plugin_engine_trace_label_max_chars: int = Field(
        160, ge=1, le=1000,
        validation_alias="ASK_PLUGIN_ENGINE_TRACE_LABEL_MAX_CHARS",
    )
    ask_plugin_engine_trace_detail_max_chars: int = Field(
        1000, ge=1, le=10_000,
        validation_alias="ASK_PLUGIN_ENGINE_TRACE_DETAIL_MAX_CHARS",
    )

    # A deployment indexing strategy is pure computation, but its iterable is
    # still untrusted input.  Per-source proposal rails and whole-notebook
    # staging rails bound validation before the atomic publication transaction.
    indexing_pipeline_max_proposals_per_source: int = Field(
        2000, ge=1, le=100_000,
        validation_alias="INDEXING_PIPELINE_MAX_PROPOSALS_PER_SOURCE",
    )
    indexing_pipeline_max_text_chars: int = Field(
        20_000, ge=1, le=1_000_000,
        validation_alias="INDEXING_PIPELINE_MAX_TEXT_CHARS",
    )
    indexing_pipeline_max_element_refs: int = Field(
        500, ge=1, le=100_000,
        validation_alias="INDEXING_PIPELINE_MAX_ELEMENT_REFS",
    )
    indexing_pipeline_rebuild_max_proposals: int = Field(
        50_000, ge=1, le=2_000_000,
        validation_alias="INDEXING_PIPELINE_REBUILD_MAX_PROPOSALS",
    )
    indexing_pipeline_rebuild_max_text_chars: int = Field(
        100_000_000, ge=1, le=2_000_000_000,
        validation_alias="INDEXING_PIPELINE_REBUILD_MAX_TEXT_CHARS",
    )
    # 管线切换发布前等在飞已准入导入收敛的上限(codex #602 R13 P1):超时 fail-closed
    # (弃 stage、job 落 failed 可重试),绝不带着旧代在飞写发布。
    indexing_pipeline_publish_drain_timeout_seconds: float = Field(
        600.0, gt=0, le=3600,
        validation_alias="INDEXING_PIPELINE_PUBLISH_DRAIN_TIMEOUT_SECONDS",
    )
    indexing_pipeline_kg_max_messages: int = Field(
        8, ge=1, le=64,
        validation_alias="INDEXING_PIPELINE_KG_MAX_MESSAGES",
    )
    indexing_pipeline_kg_prompt_max_chars: int = Field(
        64_000, ge=1, le=2_000_000,
        validation_alias="INDEXING_PIPELINE_KG_PROMPT_MAX_CHARS",
    )
    indexing_pipeline_kg_schema_hint_max_chars: int = Field(
        16_000, ge=0, le=250_000,
        validation_alias="INDEXING_PIPELINE_KG_SCHEMA_HINT_MAX_CHARS",
    )
    indexing_pipeline_kg_max_objects_per_window: int = Field(
        512, ge=1, le=10_000,
        validation_alias="INDEXING_PIPELINE_KG_MAX_OBJECTS_PER_WINDOW",
    )
    indexing_pipeline_kg_max_edges_per_window: int = Field(
        1024, ge=0, le=20_000,
        validation_alias="INDEXING_PIPELINE_KG_MAX_EDGES_PER_WINDOW",
    )
    indexing_pipeline_kg_max_evidence_handles: int = Field(
        32, ge=1, le=1_000,
        validation_alias="INDEXING_PIPELINE_KG_MAX_EVIDENCE_HANDLES",
    )
    indexing_pipeline_kg_max_steps_per_object: int = Field(
        128, ge=0, le=2_000,
        validation_alias="INDEXING_PIPELINE_KG_MAX_STEPS_PER_OBJECT",
    )
    indexing_pipeline_kg_name_max_chars: int = Field(
        8_000, ge=1, le=100_000,
        validation_alias="INDEXING_PIPELINE_KG_NAME_MAX_CHARS",
    )

    # --- 深度报告(report_engine) ---
    report_max_sections: int = Field(
        6, ge=1, validation_alias="REPORT_MAX_SECTIONS"
    )
    # 问答就一份已完成的深度报告追问时,报告进入回答 prompt 的两笔预算(各自独立,
    # 与本轮检索证据的预算分开)。两者都是质量/成本旋钮:报告块超出
    # ``ask_report_context_max_chars`` 时按与问题的相关度整节选入并向用户披露;复原
    # 证据超出 ``ask_report_evidence_budget_chars`` 时计入回执的「超出预算」。
    # 下限 2000 保证标题骨架与执行摘要有处落脚。
    # 报告块(题目+执行摘要+全部节标题+选入的节正文)的字符上限。
    ask_report_context_max_chars: int = Field(
        12000, ge=2000, le=60000, validation_alias="ASK_REPORT_CONTEXT_MAX_CHARS"
    )
    # 复原证据分区(报告引用按 id 读回当前原文后注入)的字符上限。
    ask_report_evidence_budget_chars: int = Field(
        8000, ge=2000, le=60000, validation_alias="ASK_REPORT_EVIDENCE_BUDGET_CHARS"
    )
    # One section may execute several independently approved retrieval
    # directions.  This is both a prompt contract and an API/UI validation
    # rail; user-authored directions over the cap are rejected rather than
    # silently discarded by a literal ``[:4]``.
    report_max_subqueries_per_section: int = Field(
        4, ge=2, validation_alias="REPORT_MAX_SUBQUERIES_PER_SECTION"
    )
    # Corpus-blind planning probes and the small corpus-map scout are bounded
    # separately from final drafting evidence.  They affect planning quality
    # and database work, so keep them deployment-owned instead of burying
    # result-changing slices in report_engine.py.
    report_probe_element_limit: int = Field(
        8, ge=1, validation_alias="REPORT_PROBE_ELEMENT_LIMIT"
    )
    report_scout_kg_limit: int = Field(
        12, ge=1, validation_alias="REPORT_SCOUT_KG_LIMIT"
    )
    report_scout_chunk_limit: int = Field(
        8, ge=1, validation_alias="REPORT_SCOUT_CHUNK_LIMIT"
    )
    report_scout_memory_limit: int = Field(
        8, ge=1, validation_alias="REPORT_SCOUT_MEMORY_LIMIT"
    )
    # (report_section_top_n 已移除:逐节深挖与 ask 统一走 effective_top_n 自适应预算,
    #  由 retrieval_top_n / REASONING_TOP_N_* 统一治理;不再有报告专属的 KG 预算旋钮。)
    report_section_chunk_budget: int = Field(
        20000, validation_alias="REPORT_SECTION_CHUNK_BUDGET")
    # Business-level retrieval/drafting fan-out for one report.  Model calls
    # remain globally governed by the bound service scheduler; this lower gate
    # protects the database pool from many reports multiplying that capacity.
    report_section_concurrency: int = Field(
        5, ge=1, validation_alias="REPORT_SECTION_CONCURRENCY")
    # One report-wide leaf-I/O budget shared by every section worker, its
    # initial subqueries and PPR prefetch.  Orchestrators never hold this slot.
    report_retrieval_fanout: int = Field(
        DEFAULT_REPORT_RETRIEVAL_FANOUT,
        ge=1,
        validation_alias="REPORT_RETRIEVAL_FANOUT",
    )
    # A probe query has exactly two independent retrieval channels (KG and raw
    # elements).  Deployments may serialize them, but cannot create more work
    # than those two leaves.
    report_probe_channel_concurrency: int = Field(
        DEFAULT_REPORT_PROBE_CHANNEL_CONCURRENCY,
        ge=1,
        le=2,
        validation_alias="REPORT_PROBE_CHANNEL_CONCURRENCY",
    )
    # Whole-report jobs admitted per backend process.  Keep this separate from
    # model-service concurrency because each section performs database work
    # before and between model calls.
    report_generation_concurrency: int = Field(
        1, ge=1, validation_alias="REPORT_GENERATION_CONCURRENCY")
    # 后台**重活** job(KG 分析/重建、补上关联、统一图重建、冲突检测、合并预审)
    # 在一个后端进程内的并发上限。每一类各自已有单飞或去重闸,但它们**互相之间**
    # 此前没有闸:同一时刻多个笔记本各排一个重活,数据库与模型扇出会成倍叠加。闸在
    # worker 线程内获取,submit 仍立即返回,请求线程不等待。用户交互路径(ask-*)与
    # 已有整篇准入闸的 report-* 不进此闸。
    background_maintenance_concurrency: int = Field(
        4, ge=1, validation_alias="BACKGROUND_MAINTENANCE_CONCURRENCY")
    # 后台**轻活** job(论文元数据补抽、命令目录识别、knowhow 投影与孤儿资产清扫)
    # 的独立并发上限。刻意与重活分池:轻活是秒级的单表/单来源工作,合用一个池时几个
    # 小时级重建就能把「用户点一下就该出结果」的格子投影饿死到几十分钟后。
    background_light_job_concurrency: int = Field(
        4, ge=1, validation_alias="BACKGROUND_LIGHT_JOB_CONCURRENCY")
    # 批 3·W1 PR-3(D-2 已定):删除既不是 LLM 扇出型重活(会被小时级重建饿死，
    # 而删除是用户已点过确认的操作)，也不是秒级轻活（它是长时低 CPU 高 I/O，
    # 会挤掉单表投影），故独立第三个池。默认 1，允许配到 2——判据与上面两池
    # 同轴（background_jobs.py:61-73）。
    notebook_delete_concurrency: int = Field(
        1, ge=1, le=2, validation_alias="NOTEBOOK_DELETE_CONCURRENCY")
    # batch-3-W1 T-5a (codex #663 R3 P2): delete_notebook_kg 预排水的行预算,
    # 同时作每批页大小与「留给终局单事务」的每表残余阈值。按部署的
    # statement_timeout 定尺——2000 行/页在 D-1 的 180s 预算下余量充足;低配
    # 部署可调小以缩短单批写锁/语句时长(代价是更多批次、更长的排水期)。
    # 上限 20000(codex #663 R19 P2):sqlite 页把选中 id 逐个绑定占位符,
    # 上游默认 SQLITE_MAX_VARIABLE_NUMBER=32766——上限必须留在其下,否则
    # 大预算配置在排水中途 OperationalError: too many SQL variables。
    kg_graph_drain_page_rows: int = Field(
        2000, ge=50, le=20_000, validation_alias="KG_GRAPH_DRAIN_PAGE_ROWS")
    # 成员导出自己在一本笔记本里的记忆:整份在一个快照里读进内存再发送(并发清除
    # 截不短它),所以正文累计字节(UTF-8)有上限;超过就在发出第一个字节前以 413
    # export_too_large 失败,读取也随即停止。默认 256 MB。
    memory_export_max_bytes: int = Field(
        256 * 1024 * 1024, ge=1, validation_alias="MEMORY_EXPORT_MAX_BYTES")
    # 代际重建在飞认领的崩溃兜底 TTL(小时级)。这不是正常释放通道——失败
    # 路径由 finally CAS 即时释放,TTL 只救「进程连 finally 都没跑到」的
    # 崩溃。下限护栏:必须显著大于大库一轮重聚簇的最坏墙钟(生产 484GB 库
    # 全量在 30–60 分钟量级),过小会把仍在跑的重建当尸体抢占,双方整轮
    # 互相作废空转。
    kg_derived_build_ttl_seconds: int = Field(
        4 * 3600, ge=1800, validation_alias="KG_DERIVED_BUILD_TTL_SECONDS")
    # 翻转后单遍催收的时钟偏斜余量:重放退休代里 created_at >= 翻转锚点 -
    # 该余量的融合行。锚点与行时间戳同取 DB 服务器时钟,余量只需覆盖事务
    # 可见性偏差(长事务里 now() 冻结在事务起点),默认 300s 足够;调大只
    # 多重放几行(幂等安置无害),调小才有漏行风险。
    kg_catchup_skew_seconds: int = Field(
        300, ge=0, validation_alias="KG_CATCHUP_SKEW_SECONDS")
    # 残代回收每页行数(rebuild 预回收 / communities 发布前回收共用)。
    # 与 KG_GRAPH_DRAIN_PAGE_ROWS 同族同界:每页一条有界 DELETE、一个写
    # 事务,页间释放写锁;上限同样压在 SQLITE_MAX_VARIABLE_NUMBER 之下。
    kg_generation_reap_page_rows: int = Field(
        5000, ge=50, le=20_000, validation_alias="KG_GENERATION_REAP_PAGE_ROWS")
    # 批 3·W4(codex #676):scale build 图侧 keyset 分页(graph_rows 的对象/关系/
    # 块/簇四腿、id_element_rows)与 embedding 向量分页(embedding_pages)共用的
    # 每页行数预算——此前是生产代码里的字面量 10_000。界住的是驱动缓冲:行宽大的
    # 库(如 evidence 字段是大 JSON 的库)每行 ~4KB 时,10k 行/页 ≈ 40MB,受限部署
    # (容器内存小、或本就跑在小规格实例上)可调低以缩短单页驻留;调高只多攒几页
    # 才落盘,换来更少的分页往返。上限防误配成整表扫描(失去分页存在的意义)。
    graph_fetch_page_rows: int = Field(
        10_000, ge=100, le=200_000, validation_alias="GRAPH_FETCH_PAGE_ROWS")
    # 批 3·W3(D3):大库锁定「切换索引管线」的对象数阈值。判据必须按
    # WR-2 的病灶规模定(整库重建的发布事务在百万级对象上不可完成),
    # 不能复用拷贝阈值(5000 行)——那会把普通笔记本误锁。计数走
    # count_active_objects 的 seq-gated memo。
    indexing_pipeline_switch_max_objects: int = Field(
        200_000, ge=1000,
        validation_alias="INDEXING_PIPELINE_SWITCH_MAX_OBJECTS")
    # 删除作业扫尾的轮询间隔（双驱动：孤儿作业行重排 + 无作业行的 deleting 库
    # 补建）。与 checkup.py 的 _H45_CACHE_TTL 同量级（300s）。
    notebook_delete_sweep_seconds: int = Field(
        300, ge=1, validation_alias="NOTEBOOK_DELETE_SWEEP_SECONDS")
    # 相位 2（quiesce）等在跑 KG 重建停下的总超时——覆盖「一批 LLM 抽取」的最坏
    # 时长并留裕度。超时后作业置 waiting，交回扫尾按正常节奏重排，绝不强行进
    # 相位 3。
    notebook_delete_quiesce_timeout_seconds: int = Field(
        1800, ge=1, validation_alias="NOTEBOOK_DELETE_QUIESCE_TIMEOUT_SECONDS")
    # D-4：相位 5（finalize）单事务的可选 statement_timeout 收紧旋钮。默认 0 =
    # 不设置，沿用池的 postgres_statement_timeout_seconds。它是「收紧」旋钮不是
    # 「放宽」旋钮——见 validate_notebook_delete_finalize_timeout_ceiling。
    notebook_delete_finalize_timeout_seconds: int = Field(
        0, ge=0, validation_alias="NOTEBOOK_DELETE_FINALIZE_TIMEOUT_SECONDS")
    report_section_max_tokens: int = Field(
        65536, ge=1, validation_alias="REPORT_SECTION_MAX_TOKENS")
    # Detailed tiers emit one report-wide, evidence-keyed JSON blueprint before
    # section drafting.  Both this stage and the final editor need independent
    # high ceilings and must not silently inherit OPENAI_COMPAT_MAX_TOKENS.
    report_synthesis_max_tokens: int = Field(
        102400, ge=1, validation_alias="REPORT_SYNTHESIS_MAX_TOKENS")
    report_summary_max_tokens: int = Field(
        102400, ge=1, validation_alias="REPORT_SUMMARY_MAX_TOKENS")
    report_context_extra_calls_max: int = Field(
        24, ge=0, le=256, validation_alias="REPORT_CONTEXT_EXTRA_CALLS_MAX")
    report_context_compression_max_levels: int = Field(
        2, ge=0, le=8, validation_alias="REPORT_CONTEXT_COMPRESSION_MAX_LEVELS")
    report_context_compress_max_tokens: int = Field(
        8192, ge=1, validation_alias="REPORT_CONTEXT_COMPRESS_MAX_TOKENS")
    # 【通识】层:允许报告引入库外参数知识(行内标注,仅报告管线读取)。
    report_allow_parametric: bool = Field(
        True, validation_alias="REPORT_ALLOW_PARAMETRIC")
    # Deterministic citation audit for numeric/complexity/absolute/ranking
    # assertions.  The audit is always disclosed; automatic evidence-level
    # downgrade stays opt-in until production distributions are calibrated.
    report_high_risk_unsupported_ratio: float = Field(
        0.25,
        ge=0.0,
        le=1.0,
        validation_alias="REPORT_HIGH_RISK_UNSUPPORTED_RATIO",
    )
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    report_high_risk_downgrade_enabled: bool = Field(
        False,
        validation_alias="REPORT_HIGH_RISK_DOWNGRADE_ENABLED",
    )
    # Report sufficiency heuristics.  These defaults are the historical inline
    # policy; exposing them here centralizes later eval-driven calibration.
    report_sufficiency_min_relevant_items: int = Field(
        3, ge=1, validation_alias="REPORT_SUFFICIENCY_MIN_RELEVANT_ITEMS"
    )
    report_sufficiency_min_families: int = Field(
        2, ge=1, validation_alias="REPORT_SUFFICIENCY_MIN_FAMILIES"
    )
    report_sufficiency_complete_min_families: int = Field(
        3, ge=1, validation_alias="REPORT_SUFFICIENCY_COMPLETE_MIN_FAMILIES"
    )
    report_sufficiency_max_top_family_share: float = Field(
        0.8,
        ge=0.0,
        le=1.0,
        validation_alias="REPORT_SUFFICIENCY_MAX_TOP_FAMILY_SHARE",
    )
    # 节间并行度复用 kg_job_concurrency(节深挖无耦合;尊重全局限流退避)。

    # --- 跨文档社区层(communities;GraphRAG 式社区检测 + 兄弟扩展) ---
    # 纯图/无 LLM 的离线资产;community_layer_enabled 关闭时既不建也不用。
    community_layer_enabled: bool = Field(True, validation_alias="COMMUNITY_LAYER_ENABLED")
    community_min_size: int = Field(3, validation_alias="COMMUNITY_MIN_SIZE")
    community_peers_topk: int = Field(8, validation_alias="COMMUNITY_PEERS_TOPK")
    community_rerank_candidates: int = Field(200, validation_alias="COMMUNITY_RERANK_CANDIDATES")
    # 图谱分析「问题清单」F2(疑似重复导入)前缀过滤连接**生成的候选对数上限**(含重复:
    # 每个共享的前缀概念生成一次)——成本预算,不是口径(口径阈值是
    # app.domain.kg_findings_contracts 的具名常量)。候选对数随来源数增长,生产 4.9 万来源上
    # 推算不出(设计 2026-10-19 §7.2,待只读演练实测);触顶时只验证上限以内的候选,账本如实
    # 记 candidates_truncated,绝不静默。生成阶段实测瞬时内存约 25 字节/生成对(默认上限约
    # 125 MB);验证阶段按元素预算分批,峰值与候选对数无关。
    kg_findings_max_candidate_pairs: int = Field(
        5_000_000, ge=1, le=100_000_000,
        validation_alias="KG_FINDINGS_MAX_CANDIDATE_PAIRS",
    )

    # 图谱节点属性(attrs,规格 docs/superpowers/specs/2026-10-28-kg-node-attrs-design_zh.md §7.3):
    # 公式「识别符号说明」送给模型的上下文总字数(证据元素 + 下一个元素),以及核验时
    # 含义与符号之间允许的最大归一化字符间距。两个值都是 Gate 0 公式结论的测量参数——
    # 生产上改其中任何一个,Gate 0 的公式结论即失效,必须重测(部署文档同句)。
    kg_attrs_context_chars: int = Field(1200, ge=1, validation_alias="KG_ATTRS_CONTEXT_CHARS")
    kg_attrs_pair_window: int = Field(120, ge=1, validation_alias="KG_ATTRS_PAIR_WINDOW")

    # 共提桥接层(P2):claim 文本确定性提取 mention 边/共提对,治对比题坍缩。默认开(零 LLM,有界)。
    mention_bridge_enabled: bool = Field(True, validation_alias="MENTION_BRIDGE_ENABLED")
    # 别名 DF 双门:命中 claim 数 > max(floor, cap×总claims) 判泛词整体丢弃(如 "model"),事件计数。
    # 比例门管大库("model" 8% vs GQA 0.3%);绝对下限 floor 防小库误杀真实高频概念
    # (200 claims 的库里 GQA 命中 10 条是正常信号,2%×200=4 会误杀)。
    mention_alias_df_cap: float = Field(0.02, validation_alias="MENTION_ALIAS_DF_CAP")
    mention_alias_df_floor: int = Field(20, validation_alias="MENTION_ALIAS_DF_FLOOR")
    # mention 边在 PPR 图中的权重(与 variant 边同量级)。
    mention_edge_weight: float = Field(0.5, validation_alias="MENTION_EDGE_WEIGHT")
    # sibling_peers 的最小桥 claim 数(低于此不算同类伙伴)。
    sibling_min_bridge: int = Field(2, validation_alias="SIBLING_MIN_BRIDGE")

    kg_llm_timeout_seconds: int = Field(
        60,
        gt=0,
        validation_alias="KG_LLM_TIMEOUT_SECONDS",
    )
    kg_llm_max_retries: int = Field(
        2,
        ge=0,
        le=3,
        validation_alias="KG_LLM_MAX_RETRIES",
    )

    # --- 论文元数据抽取(paper-metadata):对 academic_paper 源的文档头部做一次小
    # LLM 调用,接地校验后入库(source_paper_meta/source_authors)。
    paper_meta_enabled: bool = Field(True, validation_alias="PAPER_META_ENABLED")
    paper_meta_head_chars: int = Field(4000, validation_alias="PAPER_META_HEAD_CHARS")
    # --- 论文卡片(paper cards):is_paper=1 的来源在用到时懒生成的逐篇结构化要点,
    # 复用 paper_metadata 模型绑定(docs/superpowers/specs/2026-10-28-paper-cards-find-sources-design_zh.md §4)。
    # PAPER_CARD_ENABLED 是部署级开关(关闭时只读已缓存的有效卡片、不再生成);
    # INPUT_CHARS 是单次调用的原文采样字数上限;MAX_WORKERS 再与该服务的并行度取小;
    # RETRY_SECONDS 是同一内容版本生成失败后的冷却(连续 3 次失败后固定 24 小时)。
    paper_card_enabled: bool = Field(True, validation_alias="PAPER_CARD_ENABLED")
    paper_card_input_chars: int = Field(16000, ge=2000, validation_alias="PAPER_CARD_INPUT_CHARS")
    paper_card_max_workers: int = Field(4, ge=1, le=16, validation_alias="PAPER_CARD_MAX_WORKERS")
    paper_card_retry_seconds: int = Field(3600, ge=0, validation_alias="PAPER_CARD_RETRY_SECONDS")

    embed_dim: int = Field(1024, validation_alias="EMBED_DIM")
    # 运行时向量维度(MRL 前缀截断 + re-normalize):所有相似度/矩阵/ANN 在截断后
    # 空间进行;0 = 关闭(不截断,行为零变化)。EMBED_DIM 语义固定为「存储/模型原生
    # 维」——**绝对禁止用改 EMBED_DIM 实现降维**:存量向量按 EMBED_DIM 过滤,改小
    # 会把全部原生维向量当异维残留丢光(全库静默失忆)。真相源永远按原生维落库,
    # 截断只在读取/构建/查询侧(见 docs/superpowers/specs/2026-07-03-runtime-dim-1024-plan.md)。
    embed_runtime_dim: int = Field(0, validation_alias="EMBED_RUNTIME_DIM")
    llm_cache_enabled: bool = Field(True, validation_alias="LLM_CACHE_ENABLED")
    llm_cache_path: str = Field(".local/llm_cache_v2.db", validation_alias="LLM_CACHE_PATH")
    # 容量上限(字节)与条目寿命(天)。TTL 必须长——reparse/reextract 那种几万源重跑
    # 可能几个月后才发生，届时命中率接近 100%，短 TTL 会毁掉最大的收益场景。
    llm_cache_size_limit: int = Field(2 * 2**30, validation_alias="LLM_CACHE_SIZE_LIMIT")
    llm_cache_ttl_days: int = Field(90, validation_alias="LLM_CACHE_TTL_DAYS")

    # --- 大文档摄取/检索旋钮（2026-06-04 大文档加固）---
    # KG 窗口化：相邻 prose 贪心打包到 target 字符、相邻窗口 overlap。
    # 抽取窗口：0=按文档大小+并发自适应（见 plan_window_size）；>0=固定字符数（覆盖/调试）。
    kg_window_target_chars: int = Field(0, validation_alias="KG_WINDOW_TARGET_CHARS")
    # 自适应窗口的下/上限：level = clamp(内容字符/并发, min, max)。
    kg_window_min_chars: int = Field(4000, validation_alias="KG_WINDOW_MIN_CHARS")
    kg_window_max_chars: int = Field(8000, validation_alias="KG_WINDOW_MAX_CHARS")
    kg_window_overlap_chars: int = Field(450, validation_alias="KG_WINDOW_OVERLAP_CHARS")
    # KG 抽取单次输出 token 上限:一个窗口可能抽出很多节点/关系(JSON 较大),给足避免
    # 截断(截断→JSON 坏→静默空抽取)。也是原「输出太大超时」处的上限兜底而非目标。
    kg_extract_max_tokens: int = Field(51200, validation_alias="KG_EXTRACT_MAX_TOKENS")
    # 抽取自校验: 默认开启(2026-06-18,攻 KG 内容质量瓶颈); 每窗口抽取完再做一次 LLM refine pass 剔幻觉。仅建图时生效。
    kg_refine_enabled: bool = Field(True, validation_alias="KG_REFINE_ENABLED")
    # gleaning 补抽: 默认开启(2026-06-18); 每窗口首抽完再多轮让 LLM 补"遗漏的节点"(提 recall)。仅建图时生效。
    kg_gleaning_enabled: bool = Field(True, validation_alias="KG_GLEANING_ENABLED")
    kg_gleaning_rounds: int = Field(1, validation_alias="KG_GLEANING_ROUNDS")
    # 概念簇描述融合: 默认开启(2026-06-18); 对 ≥2 成员的概念簇用 LLM 融合证据成一段描述。仅 rebuild_unified 时生效。
    kg_concept_desc_enabled: bool = Field(True, validation_alias="KG_CONCEPT_DESC_ENABLED")
    # 增量融合: 默认开启; 每次文档抽取后立即将新子图与全局 KG 增量融合（无需手动 rebuild）。
    kg_incremental_fusion_enabled: bool = Field(True, validation_alias="KG_INCREMENTAL_FUSION_ENABLED")
    # Tier2 桥接检测成本护栏:已有 concept 数超此值则跳过 Tier2(Tier1 名种子 append 照跑)。
    kg_incremental_tier2_max_entities: int = Field(50000, validation_alias="KG_INCREMENTAL_TIER2_MAX_ENTITIES")
    # Tier2 ANN 过取系数:初始近邻数 k = top_k * 此值;kg ANN 是全类型索引(claim 密集库里
    # concept 可能被挤出近邻窗),类型过滤后 concept 命中不足 top_k 时 k 倍增重查(见
    # _tier2_bridge_candidates_ann 的迭代过取)。
    kg_tier2_ann_pad_factor: int = Field(4, validation_alias="KG_TIER2_ANN_PAD_FACTOR")
    # unified 聚类 rep-ANN 上限:唯一 name-seed 超此值则分片建 ANN + WARNING(绝不静默截断)。
    kg_cluster_rep_ann_max: int = Field(2_000_000, validation_alias="KG_CLUSTER_REP_ANN_MAX")
    # 待确认合并「同名不同写法」候选档(设计 2026-10-19 §4.4 / P3)每次全量重建至多写入的
    # 星形对数——成本上限,不是判定口径(判据是 squash key 相等)。触顶时只保留成员最多的
    # 那些组,发 kg_merge_squash_candidates_capped 事件(total / kept),绝不静默。
    kg_merge_squash_candidates_max: int = Field(
        1000, ge=0, le=100_000,
        validation_alias="KG_MERGE_SQUASH_CANDIDATES_MAX",
    )
    # 同时抽取的文档数上限（业务作业池容量）。模型调用由服务 scheduler 全局封顶。
    kg_job_concurrency: int = Field(8, validation_alias="KG_JOB_CONCURRENCY")
    # 0 = auto:未显式设置时按核数解析为 min(cpu_count, 32)(见 _resolve_core_bound_defaults)。
    # 这是唯一按本机核数缩放的 KG 旋钮——服务端绑定旋钮(EXTRACT/JOB/EMBED)刻意不跟核数走。
    kg_cluster_ann_threads: int = Field(0, validation_alias="KG_CLUSTER_ANN_THREADS")
    # 单文档窗口数超过此值 → 记 WARN（不截断、不丢弃，仍全量抽取）。
    kg_window_warn_threshold: int = Field(1200, validation_alias="KG_WINDOW_WARN_THRESHOLD")
    # 孤立节点补连: 默认开启。抽取后(inline)及 build_notebook_kg 末尾(backfill)用确定性
    # 信号(共享证据元素 + 概念名命中文本)在**同源内**为 degree-0 节点补边,治 ~22%
    # gleaning/首遍无边的孤立节点。注意 pydantic-settings v2 用 validation_alias 映射环境变量。
    kg_relink_enabled: bool = Field(True, validation_alias="KG_RELINK_ENABLED")
    # Bounded post-extraction relation completion.  Default is a strict no-op;
    # shadow/write additionally require notebook allowlist/hash rollout gating.
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    kg_relation_completion_mode: str = Field(
        "off", validation_alias="KG_RELATION_COMPLETION_MODE"
    )
    kg_relation_completion_notebook_allowlist: str = Field(
        "", validation_alias="KG_RELATION_COMPLETION_NOTEBOOK_ALLOWLIST"
    )
    kg_relation_completion_rollout_percent: int = Field(
        0, ge=0, le=100, validation_alias="KG_RELATION_COMPLETION_ROLLOUT_PERCENT"
    )
    kg_relation_completion_max_objects: int = Field(
        160, gt=0, validation_alias="KG_RELATION_COMPLETION_MAX_OBJECTS"
    )
    kg_relation_completion_max_pairs: int = Field(
        120, gt=0, validation_alias="KG_RELATION_COMPLETION_MAX_PAIRS"
    )
    kg_relation_completion_section_quota: int = Field(
        24, gt=0, validation_alias="KG_RELATION_COMPLETION_SECTION_QUOTA"
    )
    kg_relation_completion_batch_pairs: int = Field(
        24, gt=0, validation_alias="KG_RELATION_COMPLETION_BATCH_PAIRS"
    )
    kg_relation_completion_max_batches: int = Field(
        4, gt=0, validation_alias="KG_RELATION_COMPLETION_MAX_BATCHES"
    )
    kg_relation_completion_excerpt_chars: int = Field(
        800, gt=0, validation_alias="KG_RELATION_COMPLETION_EXCERPT_CHARS"
    )
    kg_relation_completion_max_pages_per_run: int = Field(
        4, gt=0, validation_alias="KG_RELATION_COMPLETION_MAX_PAGES_PER_RUN"
    )
    kg_relation_completion_neighbor_top_k: int = Field(
        8, gt=0, validation_alias="KG_RELATION_COMPLETION_NEIGHBOR_TOP_K"
    )
    kg_relation_completion_candidate_overfetch: int = Field(
        64, gt=0, validation_alias="KG_RELATION_COMPLETION_CANDIDATE_OVERFETCH"
    )
    kg_relation_completion_batch_chars: int = Field(
        48_000, ge=512, validation_alias="KG_RELATION_COMPLETION_BATCH_CHARS"
    )
    # embedding：每条截断长度、每条 API 批大小、提交批次预算。
    embed_truncate_chars: int = Field(2000, validation_alias="EMBED_TRUNCATE_CHARS")
    embed_batch_size: int = Field(10, validation_alias="EMBED_BATCH_SIZE")
    embed_commit_batches: int = Field(50, validation_alias="EMBED_COMMIT_BATCHES")
    # Accepted for compatibility only; no production consumer remains.
    embed_persist_chunk: int = Field(200, validation_alias="EMBED_PERSIST_CHUNK")
    # embedding 限流（429）退避重试：批量摄取易瞬时超 QPS，退避到窗口恢复而非丢批。
    embed_rate_limit_retries: int = Field(5, validation_alias="EMBED_RATE_LIMIT_RETRIES")
    embed_rate_limit_base_delay: float = Field(2.0, validation_alias="EMBED_RATE_LIMIT_BASE_DELAY")
    # SQLite 忙等待超时（毫秒），配合 WAL 支持后台向量化与抽取并发写。
    db_busy_timeout_ms: int = Field(
        30000, ge=0, validation_alias="DB_BUSY_TIMEOUT_MS"
    )
    # 写锁观测(wait/hold per 调用点):详见 write_lock_stats.py。默认开,警戒线 200ms,
    # 每 site 每刷新窗口最多报一条违规(flush_interval_s)。
    db_write_lock_stats_enabled: bool = Field(
        True, validation_alias="DB_WRITE_LOCK_STATS")
    db_write_lock_warn_ms: int = Field(
        200, validation_alias="DB_WRITE_LOCK_WARN_MS")
    db_write_lock_flush_seconds: int = Field(
        60, validation_alias="DB_WRITE_LOCK_FLUSH_SECONDS")
    # 复用连接下每条连接长期持有 page cache;总内存 = 连接数 × |cache_size|。
    # 负值=KB。默认 16MB(低于旧 64MB)以在 O(线程数) 条连接下控总内存;可按部署上调。
    sqlite_cache_size_kb: int = Field(-16384, validation_alias="SQLITE_CACHE_SIZE_KB")
    # 检索：top-N 知识对象。旧默认 12 是 6 月从 scored[:12] 魔数原样抬入、从未校准;
    # 提到 20 给简单/单方面题更多深度余量(对比题在此 floor 之上再按方面数自适应扩容)。
    retrieval_top_n: int = Field(20, validation_alias="RETRIEVAL_TOP_N")
    # Legacy/no-effort callers still need an explicit per-query take. Normal
    # browser Ask/report requests use the user-selected effort table instead.
    reasoning_per_query_limit: int = Field(
        DEFAULT_REASONING_PER_QUERY_LIMIT,
        ge=1,
        validation_alias="REASONING_PER_QUERY_LIMIT",
    )
    # Response projection budget. This used to be an unrelated literal slice
    # in ask_service.py, which made retrieval tuning incomplete.
    ask_related_knowledge_limit: int = Field(
        12, ge=1, validation_alias="ASK_RELATED_KNOWLEDGE_LIMIT"
    )
    # 检索排序: 默认用关键词+语义加权融合; 开启后改用 BM25 与语义的 RRF 融合排序。
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    retrieval_rrf_enabled: bool = Field(False, validation_alias="RETRIEVAL_RRF_ENABLED")
    retrieval_rrf_k: int = Field(60, validation_alias="RETRIEVAL_RRF_K")
    chunk_ann_enabled: bool = Field(True, validation_alias="CHUNK_ANN_ENABLED")  # 有索引的库 chunk 检索走 ANN 核⊕delta(默认开:大库全量暴力不可扩展;小库无 scale 索引→_scale_index 返 None→自然回退暴力,零影响)
    # 深度报告 run 内，已索引库的普通自然语言 chunk 探针默认只走
    # ANN；普通 Ask、精确标识符/引用探针及 ANN 不可用时的有界 FTS 回退
    # 均不受此闸影响。True 是报告质量回滚闸：恢复每次 ANN∪FTS。
    chunk_fts_with_ann_enabled: bool = Field(
        False, validation_alias="CHUNK_FTS_WITH_ANN_ENABLED"
    )
    # Optional LLM-generated question index. ``shadow`` computes bounded
    # low-recall candidates and records counts but cannot change results;
    # only explicit ``on`` merges them. Default off keeps model cost opt-in.
    generated_question_index_mode: Literal["off", "shadow", "on"] = Field(
        "off", validation_alias="GENERATED_QUESTION_INDEX_MODE"
    )
    generated_question_questions_per_chunk: int = Field(
        3, ge=1, le=8, validation_alias="GENERATED_QUESTION_QUESTIONS_PER_CHUNK"
    )
    generated_question_trigger_hits: int = Field(
        5, ge=1, validation_alias="GENERATED_QUESTION_TRIGGER_HITS"
    )
    generated_question_recall: int = Field(
        40, ge=1, validation_alias="GENERATED_QUESTION_RECALL"
    )
    generated_question_max_scan_rows: int = Field(
        10_000, ge=1, validation_alias="GENERATED_QUESTION_MAX_SCAN_ROWS"
    )
    index_suggest_chunk_threshold: int = Field(2000, validation_alias="INDEX_SUGGEST_CHUNK_THRESHOLD")  # 未索引库总 chunk 超此 → 建议建索引
    index_stale_delta_threshold: int = Field(500, validation_alias="INDEX_STALE_DELTA_THRESHOLD")        # 已索引库 delta chunk 超此 → 建议重建
    scale_index_offpeak_start_hour: int = Field(2, validation_alias="SCALE_INDEX_OFFPEAK_START_HOUR")    # 低峰窗口起(含)
    scale_index_offpeak_end_hour: int = Field(6, validation_alias="SCALE_INDEX_OFFPEAK_END_HOUR")        # 低峰窗口止(不含);start>end 视为跨零点
    scale_index_scheduler_poll_seconds: int = Field(300, validation_alias="SCALE_INDEX_SCHEDULER_POLL_SECONDS")  # 调度器轮询间隔
    # 进程内同时执行的 scale build/fold(fold/full)操作上限。此前每个笔记本的构建都是
    # 裸 daemon 线程,数量无界:低峰调度器一次性把整条 idle 队列全部起线程,一次内存/CPU
    # 峰值就能拖垮同机的其它请求。默认 2 是"允许一定并行但不至于让重活扇出到几十路"
    # 的折衷——单个构建自身的耗时不受影响,只是排队等 slot 的构建线程在真正执行前先
    # 阻塞在这个信号量上。
    scale_build_concurrency: int = Field(2, ge=1, validation_alias="SCALE_BUILD_CONCURRENCY")
    # 同一笔记本的 scale build/fold 失败后,自动重跑(调度器/发布后 follow-up 等——不含
    # 用户显式点击"立即重建")前的最短等待。指数退避:60s 起步,每次失败翻倍,封顶
    # scale_build_failure_backoff_max_seconds,避免持续失败的笔记本背靠背重跑,一次又
    # 一次撞上同样会失败的构建、白白占并发 slot。
    scale_build_failure_backoff_seconds: int = Field(
        60, ge=1, validation_alias="SCALE_BUILD_FAILURE_BACKOFF_SECONDS"
    )
    scale_build_failure_backoff_max_seconds: int = Field(
        1800, ge=1, validation_alias="SCALE_BUILD_FAILURE_BACKOFF_MAX_SECONDS"
    )
    # 笔记本全文搜索(HTTP /notebooks/{id}/search 与 MCP search(include="formal") 两入口
    # 共用一个闸)的进程级并发上限。默认 4 与前端集合页搜索自身的并行扇出档位
    # (frontend/app/collection-search.ts 的 SEARCH_FANOUT_LIMIT)一致:单个用户的整库
    # 搜索不被自己的扇出卡住,第二个并发打字者则等待而非把又一轮全表扫描压进连接池。
    # 等待发生在事件循环上(挂起协程,不占线程不占连接,见 services/search_concurrency.py
    # 的成本模型);这是部署可调的成本预算(codex #627 R2 P2):池更小的部署应调低,
    # 池充裕的部署可调高——调整前先核对 POSTGRES_POOL_MAX_SIZE 余量。
    search_concurrency_limit: int = Field(
        4, ge=1, le=64, validation_alias="SEARCH_CONCURRENCY_LIMIT"
    )
    # 已索引大库检索策略:默认只搜已索引部分(ANN 核 ∪ FTS 词法);delta(水位后新增 source)
    # 的 chunk 不做暴力语义补召回。True 时对 delta 额外暴力(强一致,但大库慢),供 opt-in。
    # 配合 scale_auto_fold_on_add:新增内容排增量 fold,使 delta 尽快进索引取代暴力。
    # pydantic-settings v2 下 Field(validation_alias=...) 对新字段静默失效,必须用 validation_alias。
    scale_search_include_delta: bool = Field(False, validation_alias="SCALE_SEARCH_INCLUDE_DELTA")  # 已索引库检索是否含水位后 delta:统一门控 chunk(_retrieve_chunks_ann)/KG对象(_kg_object_candidates)/关系(_relation_ann_candidates)/PPR图基底(_active_kg_delta) 四处;默认关=只检索已索引部分(delta 靠 auto-fold 收进,最终一致);开=强一致 delta 暴力(大 delta 不可扩展)
    scale_auto_fold_on_add: bool = Field(True, validation_alias="SCALE_AUTO_FOLD_ON_ADD")            # 已索引库新增内容后自动排增量 fold(idle,合并多次新增),使 delta 尽快进索引
    scale_fold_max_delta_sources: int = Field(500, validation_alias="SCALE_FOLD_MAX_DELTA_SOURCES")  # fold(含 auto 解析出的)在 delta 源数超此值时升级 full 全量重建:fold 逐源 incremental_fuse 是 O(delta) 但常数大(生产 48k 源 delta 实测不可行),大 delta 全量重建反而有界
    # 大库自动建/重建检索索引(复用分享/拷贝的「大」定义 notebook_copy_stats().copyable==False):
    # 默认开,写路径(抽取完成/rebuild_unified_kg)与检索回退路径均可触发,入队走既有
    # trigger_scale_index_rebuild 去重/状态机,零前端改动。pydantic-settings v2 下
    # Field(validation_alias=...) 对新字段静默失效,必须用 validation_alias。
    scale_index_auto_enabled: bool = Field(True, validation_alias="SCALE_INDEX_AUTO_ENABLED")
    # "idle"=默认低峰窗口重建(避免高峰抢核);"now"=立即后台重建。Literal 约束:
    # 非法取值(如拼错的 env)在 Settings() 构造期就 ValidationError 快速失败,不静默
    # 落入 trigger_scale_index_rebuild 的 "now" 分支(见 fix review #4 finding 1)。
    scale_index_auto_when: Literal["idle", "now"] = Field("idle", validation_alias="SCALE_INDEX_AUTO_WHEN")
    # KG 视图 viz 索引:notebook 有效对象数(status!='deprecated')≤ 此阈值时,首次打开 KG 视图
    # 仍同步懒建(现有行为,小库瞬时);> 阈值则后台构建 + GET 立即返回 viz_building 占位,避免
    # 分钟级全图折叠拖垮请求线程(真机 49 万对象库卡死的根因)。pydantic-settings v2 下
    # Field(validation_alias=...) 对新字段静默失效,必须用 validation_alias。
    viz_sync_build_max_objects: int = Field(20000, validation_alias="VIZ_SYNC_BUILD_MAX_OBJECTS")
    # 大库(> viz_sync_build_max_objects)unified_graph 请求缺省 limit 时的服务端兜底上限。
    # 折叠视图本就是 object 级有界核心图,防止「不传 limit」的旧前端/裸调用绕过大库守卫
    # 落到 _unified_graph_full(全量拉取+多 GB 缓存,49 万对象库会打满 64GB 内存)。
    viz_default_limit: int = Field(300, validation_alias="VIZ_DEFAULT_LIMIT")
    # 单次重排最多送出的候选数。重排服务的接口风格(dashscope / openai)由
    # model-services.toml 里该服务的 protocol 决定,不再是本文件的设置。
    rerank_max_docs: int = Field(500, validation_alias="RERANK_MAX_DOCS")
    # 关系 ANN 预热:开启后启动预热把规模索引的关系 ANN 也一并打开并校验(声明了却
    # 打不开就报错)。关系命中「融进图种子」的那条补种子路径已不存在(随图问答引擎
    # 退役),RELATION_SEED_TOP_N 也随之下线;chunk overlay 的关系检索不受本开关门控。
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    relation_retrieval_enabled: bool = Field(False, validation_alias="RELATION_RETRIEVAL_ENABLED")
    # P0-1/2: 关系候选池上限(有关系向量时,先按向量 sim 取 top-N 候选再 hydrate 文本
    # 做关键词+语义融合打分;镜像 chunk_recall 的"猛召回池"语义,非最终截断
    # 的 chunk_kg_relation_seed_top_n——池要显著大于它才不伤召回)。
    relation_recall: int = Field(200, validation_alias="RELATION_RECALL")
    # HippoRAG 式 PPR 跨文档检索(graph 模式;默认开)
    graph_ppr_enabled: bool = Field(True, validation_alias="GRAPH_PPR_ENABLED")
    # 来源子图内的独立稀疏 PPR；Shadow 默认运行但绝不改变用户结果。
    source_subgraph_ppr_enabled: bool = Field(
        True, validation_alias="SOURCE_SUBGRAPH_PPR_ENABLED"
    )
    # 超大单来源的 source-addressable scale companion 与其 invisible shadow
    # consumer 分开回滚；默认构建与读取，但只服务内部激活层。
    source_partitioned_graph_artifacts_enabled: bool = Field(
        True, validation_alias="SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED"
    )
    source_partitioned_ppr_enabled: bool = Field(
        True, validation_alias="SOURCE_PARTITIONED_PPR_ENABLED"
    )
    # Selected-source graph enrichment is independently quality gated. Shadow
    # is the invisible safe default because it cannot alter returned evidence.
    # Active modes require a content-free attestation plus exact corpus/model
    # pins; rollout state never belongs in a public response.
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    selected_source_graph_rollout_mode: Literal[
        "off", "shadow", "allowlist", "rollout", "on"
    ] = Field("shadow", validation_alias="SELECTED_SOURCE_GRAPH_ROLLOUT_MODE")
    selected_source_graph_attestation_path: str = Field(
        "", validation_alias="SELECTED_SOURCE_GRAPH_ATTESTATION_PATH"
    )
    selected_source_graph_expected_corpus_signature: str = Field(
        "", validation_alias="SELECTED_SOURCE_GRAPH_EXPECTED_CORPUS_SIGNATURE"
    )
    selected_source_graph_expected_model_json: str = Field(
        "", validation_alias="SELECTED_SOURCE_GRAPH_EXPECTED_MODEL_JSON"
    )
    selected_source_graph_notebook_allowlist: str = Field(
        "", validation_alias="SELECTED_SOURCE_GRAPH_NOTEBOOK_ALLOWLIST"
    )
    selected_source_graph_rollout_percent: float = Field(
        0.0, ge=0.0, le=100.0,
        validation_alias="SELECTED_SOURCE_GRAPH_ROLLOUT_PERCENT",
    )
    selected_source_graph_enrichment_tokens: int = Field(
        4000, gt=0, validation_alias="SELECTED_SOURCE_GRAPH_ENRICHMENT_TOKENS"
    )
    # P0-C:seed pass PPR 与 plan LLM 并行(纯调度,结果逐位等价);False=原串行
    reasoning_ppr_prefetch: bool = Field(True, validation_alias="REASONING_PPR_PREFETCH")
    ppr_damping: float = Field(0.5, validation_alias="PPR_DAMPING")               # rx.pagerank alpha
    ppr_tol: float = Field(1e-6, validation_alias="PPR_TOL")          # PPR 幂迭代收敛阈(L1);float32 下 <1e-6 会低于噪声地板被 clamp
    ppr_float32: bool = Field(True, validation_alias="PPR_FLOAT32")   # scale PPR 的 combined 转移阵/迭代用 float32(带宽减半≈2x;top-k 实践一致,分数长尾有 1e-6 级波动)
    ppr_passage_node_weight: float = Field(0.05, validation_alias="PPR_PASSAGE_NODE_WEIGHT")
    ppr_top_chunks: int = Field(20, validation_alias="PPR_TOP_CHUNKS")            # 最终喂答案的 chunk 数
    ppr_kg_seed_top_n: int = Field(20, validation_alias="PPR_KG_SEED_TOP_N")      # reset 向量里的 KG 种子数
    ppr_chunk_seed_top_n: int = Field(30, validation_alias="PPR_CHUNK_SEED_TOP_N")  # reset 向量里的 chunk 种子数
    # PPR 种子的模型过滤:开启后 KG 种子先经 evidence_refine 模型筛一遍再进 PPR,
    # 每次查询多一次模型调用;模型未配、报错、返回非法或筛空时原样保留(fail-open)。
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    ppr_fact_rerank_enabled: bool = Field(False, validation_alias="PPR_FACT_RERANK_ENABLED")
    ppr_variant_edge_weight: float = Field(0.5, validation_alias="PPR_VARIANT_EDGE_WEIGHT")
    ppr_emb_synonym_enabled: bool = Field(True, validation_alias="PPR_EMB_SYNONYM_ENABLED")
    ppr_emb_synonym_threshold: float = Field(0.83, validation_alias="PPR_EMB_SYNONYM_THRESHOLD")
    ppr_emb_synonym_topk: int = Field(20, validation_alias="PPR_EMB_SYNONYM_TOPK")
    ppr_emb_synonym_max_entities: int = Field(50000, validation_alias="PPR_EMB_SYNONYM_MAX_ENTITIES")  # cost guard
    # KG 候选按 canonical 簇去重:同簇只保留得分最高的一条(retrieval.fold_by_canonical)。
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    kg_canonical_fold_enabled: bool = Field(False, validation_alias="KG_CANONICAL_FOLD_ENABLED")
    # 关系打分乘以边类型权重,about 类边降权(retrieval.edge_type_rank_weight)。
    # 实验开关(默认值刻意不动):评估后转正或删除,出口登记在 fangan_todo.md「实验开关评估出口」。
    kg_about_downweight_enabled: bool = Field(False, validation_alias="KG_ABOUT_DOWNWEIGHT_ENABLED")
    # knowhow 格子级 KO 进入 reasoning 的 KG-node 检索路径(object_type=列名)。
    # 默认开启，让结构化格子既参与 chunk 召回，也可作为 KG 节点参与图检索；仍保留
    # env 回滚开关。仅当 notebook 真有 knowhow 投影类型时才放开类型并查询隐藏
    # knowhow 源的缓存向量旁挂，普通 notebook 不增加检索工作。
    knowhow_kg_node_retrieval_enabled: bool = Field(
        True, validation_alias="KNOWHOW_KG_NODE_RETRIEVAL_ENABLED")
    # 孤立(度为0)KG 节点的检索排序降权乘子。仅压 score 不动 relevance([0,1]/tau 守恒)。
    # 1.0=不降权(no-op); 0.5=孤立节点 score 减半;与 _EDGE_TYPE_RANK_WEIGHT 同模式。
    kg_isolated_rank_penalty: float = Field(0.5, validation_alias="KG_ISOLATED_RANK_PENALTY")
    # hnsw 建索引质量参数(recall/build-time 折衷)。三处共用同一值:build_scale_index
    # 里唯一的一次 KG-embedding hnsw 构建(emb_synonym KNN 复用点 + 持久化 ann.bin)、
    # chunk ANN(save_scale_index 里的 chunk_ann.bin)、emb_synonym_edges 未传
    # prebuilt_index 时的内部自建 fallback(_federated_rx_graph 联邦路径等)。真机 49 万对象库
    # hnsw 构建是流水线里最贵的计算,把该参数暴露出来便于按部署规模调优,不改默认值。
    hnsw_ef_construction: int = Field(200, validation_alias="HNSW_EF_CONSTRUCTION")
    # 跨文档概念合并预审(review_pending_merges)的非对称自动落地阈值。单一 0.95 时
    # 绝大多数 LLM 判定落入 unsure → 队列永不清空。改为非对称:auto-merge 需更高置信
    # (误并污染图、不可逆),auto-keep-separate 可低些(误判仅多留一对待审、无害)。
    kg_merge_confirm_threshold: float = Field(0.90, validation_alias="KG_MERGE_CONFIRM_THRESHOLD")
    kg_merge_separate_threshold: float = Field(0.80, validation_alias="KG_MERGE_SEPARATE_THRESHOLD")
    # 合并复核(review_merge_candidates)每次送 LLM 的候选批大小。分批=每条回复更短,
    # 规避大候选集时单条回复超输出上限被截断→JSON 解析炸→拖垮 rebuild_unified_kg。
    kg_merge_review_batch_size: int = Field(30, validation_alias="KG_MERGE_REVIEW_BATCH_SIZE")
    # 进程级 VectorCache（embedding 矩阵/分词语料/rustworkx 图等 GB 级条目）的
    # LRU 容量上限，防止 fed_rxgraph 等按用户/notebook 线性增长的条目无界占用内存。
    #
    # 热路径修复批 2 · R2-4(审计 ASK-3):这里原来只有一道 32 条的**全进程总**上限,
    # 而单个大库自己就要占十几条(四个 embedding 矩阵 + kwtok + ppr_graph +
    # entchunk/elemchunk + clustermap + edge_centrality + …),两个活跃库即互相
    # 挤兑,被挤掉的恰好是冷载最贵的那些(GB 级矩阵、整表 dict)。现在按**键族**
    # 分池:每族各有自己的 LRU 上限,族与族之间不再竞争;总条目上限退居兜底,默认
    # 随之从 32 提到 128(≈16 族 × 每族 8),否则它会继续充当挤兑的来源。真正的
    # 内存兜底改由字节预算负责。
    vector_cache_max_entries: int = Field(128, ge=1, validation_alias="VECTOR_CACHE_MAX_ENTRIES")
    # 每个键族的 LRU 上限,**单位是笔记本而不是条目**:8 = 同时活跃的库数量级
    # (与 SCALE_IDX_CACHE_MAX 同一口径)。绝大多数键族每库只存一条,两者相等;
    # `matrix` 族每库存四条(knowledge/element/relation/chunk 四张 embedding
    # 表),所以它的**条目**额度是 8×4=32 —— 换算表在
    # `vector_cache._FAMILY_ENTRIES_PER_NOTEBOOK`,那里也写了单位错配为什么会
    # 直接打到问答质量(矩阵被逐出 → peek 判冷 → 关系语义打分整段跳过)。
    vector_cache_per_family_entries: int = Field(
        8, ge=1, validation_alias="VECTOR_CACHE_PER_FAMILY_ENTRIES"
    )
    # VectorCache 常驻条目的**估算**字节预算(数量级估算,见 vector_cache
    # .estimate_entry_bytes:numpy 用 nbytes,dict/set 按条目数 × 名义单价,估不出
    # 的类型按名义条目大小 → 那类条目上预算自然退化成条目数上限)。超预算按全局
    # LRU 回收。默认 16GiB:高于「两三个活跃大库」的实际常驻集合,所以常态下不该
    # 生效——它的职责是兜住膨胀,不是替代分池。设 0 关闭。
    vector_cache_max_bytes: int = Field(
        # ge=0:负值会让 VectorCache 的 `> 0` 判断静默关闭保护(codex #634 R3 P2);
        # 0 是文档化的「关闭」语义,负数只能是配置错误,启动期响亮拒绝。
        16 * 1024 ** 3, ge=0, validation_alias="VECTOR_CACHE_MAX_BYTES"
    )
    # 进程级 scale/viz 索引缓存(_scale_idx_cache/_viz_idx_cache;每条目 = numpy
    # 数组 + memoized hnsw handle,单条目可达数十 MB~GB)的 LRU 容量上限——此前是
    # 无界 plain dict,每个访问过的 notebook 常驻一条目直到进程重启。8 = 典型部署
    # 同时活跃的库数量级(远小于 VectorCache 的 32,因单条目体量大得多)。
    scale_idx_cache_max: int = Field(8, validation_alias="SCALE_IDX_CACHE_MAX")
    # 启动就绪前把所有已发布 scale 索引的 CSR/节点映射、在线会用到的 ANN handle
    # 与可安全复用的单索引 PPR core 全部载入进程缓存。跨 notebook combined graph
    # 不在这里全量物化：每种挂载组合复制千万节点图会把 readiness 变成 OOM 风险。
    # 默认开：大库把冷加载成本前置到 readiness gate，首位用户不再承担。若索引数
    # 超过 SCALE_IDX_CACHE_MAX 或任一所需工件无法加载，启动 fail-closed；紧急进入
    # UI 修复旧/坏索引时可临时设 false，正常部署应保持 true 并配足 RAM/cache cap。
    startup_preload_scale_indexes: bool = Field(
        True, validation_alias="STARTUP_PRELOAD_SCALE_INDEXES"
    )
    # 大库 ScaleIndex 常驻上限(内存整改 PR-4):8 条上限对小/中库合适,但一个千万级
    # 对象(或源密集、chunk/relation ANN 巨大)的基准库 ScaleIndex 的 ANN 矩阵可达数十
    # GB。多领域 base 并发 warm 时,8 个这种大库 = 数百 GB → OOM。故对「大库」另设一个
    # 更小的常驻上限 scale_idx_cache_max_large:大库条目只算进这个小上限,小库仍用
    # scale_idx_cache_max;超限按 LRU 淘汰最久未用的大库(只丢引用,GC 收 numpy/hnsw,下次
    # 访问冷加载=冷启动)。「大库」= 三类 ANN(kg n_ann + n_chunk_ann + n_relation_ann)
    # 估算常驻字节(rows×runtime_dim×4,ANN 矩阵是常驻内存大头)> scale_idx_large_bytes。
    # 只按 n_nodes 会漏掉 KG 节点少但 chunk/relation ANN 巨大的源密集库(codex PR#359 r1 P1)。
    scale_idx_cache_max_large: int = Field(2, validation_alias="SCALE_IDX_CACHE_MAX_LARGE")
    scale_idx_large_bytes: int = Field(8 * 1024 ** 3, validation_alias="SCALE_IDX_LARGE_BYTES")
    # review_queue 的边介数中心性(rustworkx Brandes O(V·E))超此节点数时,不再对
    # 全图跑,改对「度数 top-K 诱导子图」算(见 sqlite_repository._edge_centrality_map)。
    edge_centrality_max_nodes: int = Field(20000, validation_alias="EDGE_CENTRALITY_MAX_NODES")
    answer_context_budget_chars: int = Field(6000, validation_alias="ANSWER_CONTEXT_BUDGET_CHARS")
    # Accepted for compatibility only; context packing no longer reads it.
    answer_context_min_items: int = Field(3, validation_alias="ANSWER_CONTEXT_MIN_ITEMS")
    # grounded 三档阈值（作用于融合相关度 .relevance ∈[0,1]）。
    # 注意：现有 grounded 测试要求 tau_high ≤ 0.4（纯关键词命中融合分=0.4）。
    evidence_tau_low: float = Field(0.18, validation_alias="EVIDENCE_TAU_LOW")
    evidence_tau_high: float = Field(0.35, validation_alias="EVIDENCE_TAU_HIGH")
    # Accepted for compatibility only; retrieval no longer reads this quota.
    proc_min: int = Field(2, validation_alias="PROC_MIN")
    # 推理模式(mode=reasoning)护栏: Reflect 循环总步数 circuit breaker。
    reasoning_max_steps: int = Field(50, validation_alias="REASONING_MAX_STEPS")
    reasoning_analysis_evidence_chars: int = Field(
        12000, ge=0, le=120000, validation_alias="REASONING_ANALYSIS_EVIDENCE_CHARS",
    )
    # 推理模式 Plan 输出子查询数上限。
    reasoning_max_subqueries: int = Field(5, validation_alias="REASONING_MAX_SUBQUERIES")
    # Agent action/cross-library expansion rails.  Defaults preserve the
    # historical module constants exactly; the centralized policy reads these
    # once per run so a deployment cannot drift between branches.
    reasoning_max_ppr_retrieves: int = Field(
        3, ge=0, validation_alias="REASONING_MAX_PPR_RETRIEVES"
    )
    reasoning_max_exact_lookups: int = Field(
        3, ge=0, validation_alias="REASONING_MAX_EXACT_LOOKUPS"
    )
    reasoning_max_follow_chain_actions: int = Field(
        3, ge=0, validation_alias="REASONING_MAX_FOLLOW_CHAIN_ACTIONS"
    )
    # reflect 动作 search_chunks(按语义+关键词检索来源原文段落)的每 run 次数
    # 上限。默认与 PPR/精确查找一致;首轮原文播种(不看知识图谱)是确定性召回、
    # 不是 agent 动作,与 PPR/精确 seed 同口径**不**计入这个上限。
    reasoning_max_chunk_searches: int = Field(
        3, ge=0, validation_alias="REASONING_MAX_CHUNK_SEARCHES"
    )
    # reflect 动作 read_document(按篇读取有界原文取样,复用
    # ``document_source_overview.prepare_source_overview``)的每 run 次数上限。
    # 只在已经列过来源花名册(``enumerate.collection="sources"``)之后才提供,
    # 用于摘要为空的文档——模型判断该读哪一篇、读多深,不是服务端替它挑。
    reasoning_max_document_reads: int = Field(
        4, ge=0, validation_alias="REASONING_MAX_DOCUMENT_READS"
    )
    # 文档内导航(browse_sections / read_section)读单篇来源大纲时的扫描硬界:按文档序
    # 至多读这么多个 chunk 的 (id, section_path, navigation),超出即截断并如实说明。
    # 同一界也约束章节向量线索为该来源读取的 chunk 向量数。0 = 不读大纲(导航整体不提供)。
    # 内存:每个来源的 run 内向量缓存 ≈ max_rows × 运行时维 × 4B(默认 4000×1024×4B
    # ≈ 16MB,上界 20000 ≈ 80MB);整个 run 的缓存总量另有字节上限
    # (``section_retrieval.SECTION_VECTOR_RUN_MEMO_MAX_BYTES``),超出只现算不缓存。
    reasoning_section_outline_max_rows: int = Field(
        4000, ge=0, le=20000, validation_alias="REASONING_SECTION_OUTLINE_MAX_ROWS"
    )
    # 章节向量的进程级缓存字节上限(跨 run 复用,LRU 淘汰)。键含来源的分块代次
    # (sources.chunked_at)、大纲 id 指纹与查询维,改过分块即失效;只缓存每个大纲块都
    # 有向量的来源。0 = 关闭(每个 run 现读)。默认 256MiB ≈ 16 个默认大小的来源。
    reasoning_section_vector_cache_max_bytes: int = Field(
        256 * 1024 * 1024, ge=0, le=16 * 1024 * 1024 * 1024,
        validation_alias="REASONING_SECTION_VECTOR_CACHE_MAX_BYTES",
    )
    # 文档级检索 find_sources(``app.services.source_finder``)的语义腿:每个库一次
    # 受限来源的 chunk 召回,最多这么多个片段(按来源分组后取每篇最佳 relevance 与
    # 命中数)。第 N 个片段仍高于「相关」线时回报 ``semantic_recall_capped``。
    find_sources_chunk_recall: int = Field(
        400, ge=1, le=2000, validation_alias="FIND_SOURCES_CHUNK_RECALL"
    )
    # 分档阈值(融合 relevance,0..1,不是余弦):每篇最佳片段 ≥ 强相关线进 strong,
    # ≥ 相关线进 related;只在有语义信号的车道(baseline/ann)适用,FTS 降级车道按
    # 元数据命中与命中数分档。2026-10-28 由 ``find_sources_calibrate`` 校准:嵌入模型
    # text-embedding-v4,一个 80 篇论文的真实笔记本、6 个主题共 360 个候选(模型预标 + 人工核对),
    # 候选集内主题召回 0.904、强相关精度 0.842。换嵌入模型要重跑校准。
    find_sources_strong_relevance: float = Field(
        0.74, ge=0.0, le=1.0, validation_alias="FIND_SOURCES_STRONG_RELEVANCE"
    )
    find_sources_related_relevance: float = Field(
        0.44, ge=0.0, le=1.0, validation_alias="FIND_SOURCES_RELATED_RELEVANCE"
    )

    @model_validator(mode="after")
    def validate_find_sources_relevance_order(self):
        if self.find_sources_related_relevance > self.find_sources_strong_relevance:
            raise ValueError(
                "FIND_SOURCES_RELATED_RELEVANCE 不得大于 FIND_SOURCES_STRONG_RELEVANCE"
            )
        return self

    # 文档内导航的总闸与各项上限(reflect 动作 browse_sections / read_section 与
    # 章节向量线索块)。总闸关、两个次数上限都为 0、或上面的大纲扫描界为 0 时,两个
    # 动作与线索块整体不提供(prompt / schema / allowed_actions 三处同时消失,单点
    # 判据 ``ReasoningRetriever.section_navigation_active``)。与 ``search_chunks``
    # 同闸,overview 档不提供。
    reasoning_section_nav_enabled: bool = Field(
        True, validation_alias="REASONING_SECTION_NAV_ENABLED"
    )
    # 每 run 可以查看几次章节目录(browse_sections)。
    reasoning_max_section_browses: int = Field(
        3, ge=0, le=50, validation_alias="REASONING_MAX_SECTION_BROWSES"
    )
    # 每 run 可以按章节读取几次原文(read_section)。
    reasoning_max_section_reads: int = Field(
        3, ge=0, le=50, validation_alias="REASONING_MAX_SECTION_READS"
    )
    # 单次 read_section 最多读回本节的前多少段(chunk);超出时 trace 注明截取。
    reasoning_section_read_max_chunks: int = Field(
        12, ge=1, le=200, validation_alias="REASONING_SECTION_READ_MAX_CHUNKS"
    )
    # 合成时给按章节读回的段落(``RetrievedChunk.section_read``)保留的席位数,排在
    # 精确查找席位之后(``retrieval.reasoning_passage_order``),保证读回的整节在
    # ``chunk_context_chars`` 分区里存活。0 = 不保留。
    reasoning_section_read_reserve: int = Field(
        6, ge=0, le=100, validation_alias="REASONING_SECTION_READ_RESERVE"
    )
    # 单次 browse_sections 渲染给模型的目录字符上限。下界 200 等于
    # ``section_outline.RENDER_MIN_CHARS``(低于它截断说明本身可能被截掉;
    # 相等关系由 ``test_reasoning_section_nav`` 钉住——core 不 import services)。
    reasoning_section_browse_max_chars: int = Field(
        3000, ge=200, le=20000, validation_alias="REASONING_SECTION_BROWSE_MAX_CHARS"
    )
    # 章节线索块最多列几条(跨来源按名次合并后截取)。0 = 不出线索块。
    reasoning_section_hint_max_entries: int = Field(
        8, ge=0, le=50, validation_alias="REASONING_SECTION_HINT_MAX_ENTRIES"
    )
    # 章节线索块覆盖本 run 证据里首次出现的前几个来源。0 = 不出线索块。
    reasoning_section_hint_sources: int = Field(
        4, ge=0, le=20, validation_alias="REASONING_SECTION_HINT_SOURCES"
    )
    # 线索的相对阈值:只保留分数 ≥ 本 run 已取得 chunk 最高语义相似度 × 该比例的
    # 章节(相对而不是绝对,换嵌入模型不失效)。默认 0.5 而不是更严:基准来自本 run
    # **已覆盖**的高分块,而线索本来就只列**未覆盖**的节——未覆盖的目标节天然比已
    # 覆盖的低分(端到端实测 0.8 会把首轮已有高分块时的目标节挡在外面);噪声由
    # 名次上限 `REASONING_SECTION_HINT_MAX_ENTRIES` 控制,不靠这条阈值。
    reasoning_section_hint_relative_floor: float = Field(
        0.5, ge=0.0, le=1.0, validation_alias="REASONING_SECTION_HINT_RELATIVE_FLOOR"
    )
    # Agentic Memory P4 (T5): reflect 动作 consult_memory 的总开关与 per-run 次数
    # 上限。仅在 deep 及以上档且 ``RETRIEVAL_EXPERIENCE_INJECT_ENABLED`` 也开着时
    # 才提供这个动作(见 ``reasoning_retrieval.consult_memory_active`` 的单点判定
    # ——总闸并入注入闸,不是独立策略位:注入闸关着时经验库对全部署都读不到,
    # 只按这里的 kill switch 放行会让模型看到一个能调但永远拉不到经验的动作)。
    reasoning_consult_memory_enabled: bool = Field(
        True, validation_alias="REASONING_CONSULT_MEMORY_ENABLED"
    )
    reasoning_max_consult_memory: int = Field(
        2, ge=0, validation_alias="REASONING_MAX_CONSULT_MEMORY"
    )
    # 插件 reflect 动作(``ask.reflect_action``)的 run 级预算。
    #
    # 刻意**没有**独立的 ``*_ENABLED`` 布尔:插件本身已经是显式配置(启动期冻结)
    # 加管理页运行时开关(#635 三闸口),``0`` 就是部署级 kill switch —— 它一到
    # 零,prompt 动作行、schema 分支与 ``allowed_actions`` 三处同时消失,逐字节
    # 回到接入这个扩展点之前。再加一把只是多一处必须同步的地方。
    reasoning_max_plugin_actions: int = Field(
        DEFAULT_REASONING_MAX_PLUGIN_ACTIONS,
        ge=0,
        validation_alias="REASONING_MAX_PLUGIN_ACTIONS",
    )
    # 单次插件调用的硬 deadline(秒),可用性探针与 ``invoke`` 共用同一份预算。
    reasoning_plugin_action_timeout_seconds: float = Field(
        DEFAULT_REASONING_PLUGIN_ACTION_TIMEOUT_SECONDS,
        gt=0,
        validation_alias="REASONING_PLUGIN_ACTION_TIMEOUT_SECONDS",
    )
    # 一个 run 最多接纳多少条外部证据,**跨动作累计**。与
    # ``EXTERNAL_EVIDENCE_MAX_ITEMS_PER_CALL``(单次调用的领域常量)是两本账:
    # 前者是合成上下文里外部材料的总量闸,后者只管一次调用别一口气灌满。
    external_evidence_max_per_run: int = Field(
        DEFAULT_EXTERNAL_EVIDENCE_MAX_PER_RUN,
        ge=0,
        validation_alias="EXTERNAL_EVIDENCE_MAX_PER_RUN",
    )
    reasoning_community_peers_cap_factor: int = Field(
        2, ge=1, validation_alias="REASONING_COMMUNITY_PEERS_CAP_FACTOR"
    )
    reasoning_max_outline_updates: int = Field(
        6, ge=1, validation_alias="REASONING_MAX_OUTLINE_UPDATES"
    )
    # 单次 expand_graph 每个方向(出边/入边)展开的 1-hop 邻居上限。没有它,一个
    # 病态枢纽节点(百万边)会让 `neighbor_ids` 无 LIMIT 全取、再整批 hydrate
    # 其 knowledge_objects 行——请求内存与耗时随该节点度数线性膨胀。默认取在
    # 只有病态枢纽才会触发的量级;触发时不静默,轨迹与 reflect 回喂都要披露。
    #
    # 已登记不修的残余:`edge_type` 与 `review_status` 都**不在**排序索引
    # `(notebook_id, source/target_object_id, id)` 里,是 LIMIT 之前的残余过滤。
    # 因此指定了一个**稀有** edge_type 时,数据库仍会沿该节点的邻接扫到底才凑不满
    # 这一页——返回行数照样有界(内存/hydrate 不受影响),但扫描量退回该节点的度数。
    # 修它要给每个 edge_type 建索引,收益只在「枢纽 + 稀有边类型」这一个交集上。
    reasoning_neighbor_expand_limit: int = Field(
        1000, gt=0, validation_alias="REASONING_NEIGHBOR_EXPAND_LIMIT"
    )
    # 复合问题最终排序: 开启后按子查询配额 round-robin 选 top-N(避免整串全局排序让
    # 信息量大的一方通吃); 关闭则回退全局重排。单子查询时自动等价全局。
    reasoning_quota_enabled: bool = Field(True, validation_alias="REASONING_QUOTA_ENABLED")
    # 自适应证据预算(top_n=None 时):最终采用的 KG 候选数 = 每方面(子查询,含
    # expand_community 兄弟)× per_query 席位,floor=retrieval_top_n(简单题与旧 12
    # 逐字一致),cap 封顶(对比题 3+8 兄弟=11 方面 → 33,不再被总数 12 摊薄)。
    reasoning_top_n_per_query: int = Field(3, validation_alias="REASONING_TOP_N_PER_QUERY")
    reasoning_top_n_cap: int = Field(36, validation_alias="REASONING_TOP_N_CAP")
    reasoning_quota_reuse_enabled: bool = Field(True, validation_alias="REASONING_QUOTA_REUSE")  # P1-B:quota 收尾复用初检索留存的全量打分(一次 run 内图只读⇒与重跑逐位等价);False=原收尾重跑
    # 退化循环熔断: 连续 N 轮无有效进展(含反复请求已访问节点)即强制收尾作答,
    # 不空转到 reasoning_max_steps; search_elements 累计次数上限(防"每次有新增但永不满足")。
    reasoning_stale_limit: int = Field(3, validation_alias="REASONING_STALE_LIMIT")
    reasoning_max_element_searches: int = Field(5, validation_alias="REASONING_MAX_ELEMENT_SEARCHES")
    # 逐步推理的类型化集合枚举工具(enumerate_elements / enumerate_kg_objects)总开关。
    # 关掉即完全回到接入前:reflect 既不提供这两个动作、也不注入集合地图,零额外查询。
    # 每次调用的成本由档位表的 enum_* 预算(每 run 行数/额外翻页)封死,不是这里。
    reasoning_enum_tools_enabled: bool = Field(
        True, validation_alias="REASONING_ENUM_TOOLS_ENABLED")
    # 逐步推理的原文段落检索动作(reflect 动作 search_chunks)、首轮原文播种与
    # 补种 / add_subquery 原文半的总开关(不看知识图谱,有图与无图 run 同闸)。关掉
    # 即动作不进 schema/prompt/白名单、首轮不播种、不叠原文补检索、
    # `REASONING_MAX_CHUNK_SEARCHES` 无消费者,零额外检索。原文段在合成与深度报告
    # 撰写中的装配顺序(相关度排序 → 概念漫游段与检索段两道交错 → 精确前缀席位
    # → 当前库 / 逐库保底前缀,单点 `retrieval.reasoning_passage_order`)是固定
    # 规则,不归这把开关管。
    #
    # ⚠ 关闭态**不是**零额外查询:`kg_in_scope`(本库或勾选的参考库有没有图)这对
    # EXISTS 照付一次。它不归这把闸管——`ask_service` 的 `no_usable_kg` 早退本来
    # 就要这个事实,T2 的图动作收缩也要,所以它是 run 级事实而不是本特性的开销;
    # 两个调用点共用 `reasoning_retrieval.kg_in_scope_for` 的请求级 memo,一次请求
    # 总共只付一次。
    reasoning_chunk_search_enabled: bool = Field(
        True, validation_alias="REASONING_CHUNK_SEARCH_ENABLED")
    # 原文检索工具(`ReasoningRetriever.search_chunks`:首轮原文播种、方向补检索、
    # reflect 动作 search_chunks)内部的 cross-encoder 精排。只有部署绑定了
    # `retrieval_rerank` 工作负载才生效;召回之后按融合分(relevance)取前
    # `REASONING_CHUNK_RERANK_CANDIDATES` 条基线候选交精排,生成问题补充候选排在
    # 基线之后单独精排(与 chunk 模式 mix 分支同法),按精排序取 k 段,再走本库
    # 保底席位。精排决定「选哪 k 段」,不改写 relevance(它参与接地阈值)。
    # 未配置、调用失败、超时或候选池不超过 k 时走原来的 MMR,逐字节不变;设 false
    # 或窗口设 0 = 零精排调用,完全回到 MMR。取消照常中止本次检索,不算失败。
    reasoning_chunk_rerank_enabled: bool = Field(
        True, validation_alias="REASONING_CHUNK_RERANK_ENABLED")
    reasoning_chunk_rerank_candidates: int = Field(
        50, validation_alias="REASONING_CHUNK_RERANK_CANDIDATES")
    # 上面那次精排的调用方时间预算(秒):一次 `search_chunks` 的精排(排队截止与
    # 调用方等待)共用这一个截止时间,超时退回 MMR 并记 `rerank_timeout` 事件。
    # 正值只会**收紧**:大于该优先级的默认排队截止(交互 30 秒)时以默认为准。
    # 它**不**改写 HTTP 请求超时——调用方私有预算不能把一个偏慢但正常的共享
    # 精排服务判成故障、打开 `retrieval_rerank` 熔断器;代价是被放弃的在途请求
    # 最多占着服务槽位到服务自身的 HTTP 超时。0 = 不设调用方预算。
    reasoning_chunk_rerank_timeout_seconds: float = Field(
        10.0, ge=0, validation_alias="REASONING_CHUNK_RERANK_TIMEOUT_SECONDS")
    # 逐步推理的按篇原文取样动作(reflect 动作 read_document)总开关。关掉即动作
    # 不进 prompt/schema/allowed_actions 三处,`REASONING_MAX_DOCUMENT_READS` 无
    # 消费者,逐步推理不提供按篇取样。
    reasoning_document_read_enabled: bool = Field(
        True, validation_alias="REASONING_DOCUMENT_READ_ENABLED")
    # 论文工具三个 reflect 动作(规格 2026-10-28 §7.1)各自的总开关:文档级检索
    # find_sources、论文卡片 get_paper_cards、逐篇抽取 extract_from_sources。关掉即该
    # 动作不进 prompt/schema/allowed_actions 三处;卡片与抽取都关时 answer_layout
    # 字段也不出现。每次运行的次数/篇数按检索档位(AskRetrievalLimits)计。
    reasoning_find_sources_enabled: bool = Field(
        True, validation_alias="REASONING_FIND_SOURCES_ENABLED")
    reasoning_paper_cards_enabled: bool = Field(
        True, validation_alias="REASONING_PAPER_CARDS_ENABLED")
    reasoning_extract_enabled: bool = Field(
        True, validation_alias="REASONING_EXTRACT_ENABLED")
    # 概念提及排行部署开关；关闭时 reflect 不提供 rank_concepts（设计 §9）。
    reasoning_rank_concepts_enabled: bool = Field(
        True, validation_alias="REASONING_RANK_CONCEPTS_ENABLED")
    # 小库整库在线统计的对象上限，也是大库收窄范围不支持的判据。
    kg_rank_online_max_objects: int = Field(
        50_000, ge=1, le=10_000_000, validation_alias="KG_RANK_ONLINE_MAX_OBJECTS")
    # 主题路径按相关性取得的候选对象数。
    kg_rank_query_candidates: int = Field(
        100, ge=1, le=1_000, validation_alias="KG_RANK_QUERY_CANDIDATES")
    # 单库一次重算允许扫描的成员行上限。
    kg_rank_recount_max_rows: int = Field(
        200_000, ge=10_000, le=10_000_000, validation_alias="KG_RANK_RECOUNT_MAX_ROWS")
    # 单库重算时间预算，经 read_budget 执行。
    kg_rank_recount_budget_ms: int = Field(
        1_500, ge=100, le=60_000, validation_alias="KG_RANK_RECOUNT_BUDGET_MS")
    # 多库单次排行调用的总时间预算。
    kg_rank_call_budget_ms: int = Field(
        3_000, ge=100, le=120_000, validation_alias="KG_RANK_CALL_BUDGET_MS")
    # 重算截断后的取名、引用与问题提示独立收尾预算，仍受整次调用预算约束。
    kg_rank_finish_budget_ms: int = Field(
        500, ge=1, le=60_000, validation_alias="KG_RANK_FINISH_BUDGET_MS")
    # 每行取名与引用时最多扫描的成员数。
    kg_rank_citation_scan: int = Field(
        50, ge=3, le=1_000, validation_alias="KG_RANK_CITATION_SCAN")
    # 逐步推理的大纲便签(reflect 动作 update_outline)总开关。它**另外**受档位
    # 约束:只有用户把检索档位选到「穷尽」时才提供(设计文档 §3.1,用户拍板),
    # 因为按节合成的成本要由用户显式选择来承担。关掉即两处都回到接入前:prompt
    # 不写这个动作、schema 没有 outline 分支、allowed_actions 里也没有它。
    reasoning_outline_enabled: bool = Field(
        True, validation_alias="REASONING_OUTLINE_ENABLED")
    # 大纲便签的 KG 弱支撑边回喂(设计文档 §3.3)。它**叠在**上面那把闸之上:
    # 大纲总闸或档位闸关着时它自然也不生效。单独留一把,是为了在不关掉整个大纲
    # 特性的前提下回退这条回喂。关闭态零查询、prompt 逐字回到接入前(沿用
    # 「flag 关 = 执行处 skip、不改动作面」的惯例——这条回喂本来也不新增动作)。
    reasoning_outline_kg_gap_enabled: bool = Field(
        True, validation_alias="REASONING_OUTLINE_KG_GAP_ENABLED")
    # Agentic Memory P1:Agent 对每个笔记本的「已有理解」(共享底座 + 个人覆盖层)
    # 总开关。判据只有一处 —— ``reasoning_retrieval.profile_wiring_active``,注入、
    # 巡固触发、API 可见性与前端显隐四处必须共用它(镜像上面那把枚举闸的教训:
    # 各写一份的话,关掉之后总会剩下一处还在跑)。关掉即完全回到接入前:plan/
    # reflect 不注入理解块、不记 ``profile`` 轨迹步、不排巡固任务、API 报
    # ``enabled=false``、前端不显示入口,零额外查询。
    agent_profile_enabled: bool = Field(
        True, validation_alias="AGENT_PROFILE_ENABLED")
    # 两条巡固链路各自的触发阈值(确定性闸,零模型调用):底座按「来源增删/重解析」
    # 累计次数,覆盖层按该成员「已完成提问」次数(深度报告完成直接达阈)。``ge=1``
    # 而不是允许 0:0 会让每一次来源变更/每一次提问都排一次有界 LLM 调用,那不是
    # 「更灵敏」,是把一个后台整理变成随每次写入触发的同步成本。
    agent_profile_base_trigger: int = Field(
        5, ge=1, validation_alias="AGENT_PROFILE_BASE_TRIGGER")
    agent_profile_overlay_trigger: int = Field(
        10, ge=1, validation_alias="AGENT_PROFILE_OVERLAY_TRIGGER")
    # 「Agent 调用记录」总开关:外部 Agent 经 MCP 落到某个笔记本上的每一次工具
    # 调用,在通过鉴权之后记一行(谁、什么时候、按哪一档能力),供该成员自己在
    # 「Agent 记录」里查看与清空。
    #
    # **叠在 ``agent_profile_enabled`` 之上,不是与它并列**(codex #616 R1 P1):
    # 记账的读写口都住在「AI 对这个库的理解」这个面板里,而总闸关掉时那个面板
    # 的入口按钮一个节点都不渲染。两把闸真做成独立的,就会出现「一直在记、但
    # 没有任何人能打开来看」的状态——记的每一行都是纯成本。所以写侧要求两把闸
    # 同时开;记账本身仍然与那条链路无关:不进 prompt(读侧在 SQL 里钉死
    # ``kind='note'``),也不参与任何整理触发。
    #
    # 关掉即零写入:判据在唯一收口 ``_record_agent_call`` 的最前面,关掉之后
    # 连事务都不开。**但读与清空不跟随任何一把开关**:既有的行照常能看见、能
    # 删掉——关开关是「从现在起不记」,不是「把记过的藏起来」。一份用户有权
    # 删除的数据,不该因为管理员翻了个开关就变成他既看不到也删不掉的东西。
    agent_call_log_enabled: bool = Field(
        True, validation_alias="AGENT_CALL_LOG_ENABLED")
    # Agentic Memory P3(B-Profile,T6):每用户「检索/回答风格偏好」文档
    # (``user_profiles.search_profile_json``)总开关。判据只有一处——
    # ``reasoning_retrieval.search_profile_wiring_active``,T7 归纳 job 的
    # 触发闸、T8 的 Ask plan/answer 注入闸与本端点的可写性/可见性判据三处必须
    # 共用它(镜像上面 agent_profile_enabled 的教训)。关掉即完全回到接入前:
    # 不归纳、不注入、``PATCH /me/search-profile`` 一律 409——但读路径不看这个
    # 开关,``GET /me`` 仍照常返回该用户上次归纳/编辑留下的既存值(列本身没有
    # 被清空),不是伪造成 ``search_profile: null``。
    user_search_profile_enabled: bool = Field(
        True, validation_alias="USER_SEARCH_PROFILE_ENABLED")
    # T7 归纳 job 的触发阈值(确定性闸,零模型调用——v1 归纳规则本身就是零 LLM
    # 的多数语言统计):该用户累计完成的 Ask 数。``ge=1`` 而非允许 0,理由同
    # 两条巡固链路的触发阈值——0 会让每一次提问都排一次归纳,那不是「更灵敏」,
    # 是把一次后台整理变成随每次提问触发的同步成本。
    user_search_profile_trigger: int = Field(
        20, ge=1, validation_alias="USER_SEARCH_PROFILE_TRIGGER")
    # Agentic Memory P2:检索策略经验库(2026-09-22 起按笔记本分区)。两把闸
    # 刻意**分开**,因为蒸馏与注入是两个独立的决定:蒸馏只是往一张没有任何
    # 用户可见面的表里攒行,注入才会改变每一次真实提问的规划提示。设计文档的
    # 风险条目明说「效果不好可以只留蒸馏观测、不注入」——这两把闸分开正是为了
    # 让那条退路一直存在。
    # 关掉 ``RETRIEVAL_EXPERIENCE_ENABLED`` 即完全回到接入前:不读 ask 轨迹、
    # 不排蒸馏任务、不发模型调用、零额外查询。
    retrieval_experience_enabled: bool = Field(
        True, validation_alias="RETRIEVAL_EXPERIENCE_ENABLED")
    # 注入闸。**2026-09-22 起默认开**(PR-3 翻的默认值,原为关):按笔记本分区
    # 之后,注入进一次 run 的首先是**这个库自己**攒下的经验,而不再是一张跨库
    # 全局表——「这个库里哪种动作好用」正是产品要的那句话,冷启动才回退到全局
    # 分区。本机试跑验证过整条链路:deepseek-flash、仓库 docs 作语料,同一个库
    # 走 ``ask/stream`` 的 10 次 reasoning 提问后触发单库分区蒸馏
    # (``runs=10, situations=1, written=2``——``retrieve/bad`` 与 ``ppr/good``
    # 各拿到 10 次 run 支持),开闸后两次提问的轨迹都出现 ``experience`` 步且
    # ``entries=2, notebook_entries=2``。关掉它即回到「只蒸馏、不注入」:注入
    # 侧逐字等于该特性不存在(不读表、不拼块、不记 trace 步),蒸馏照常攒数据。
    retrieval_experience_inject_enabled: bool = Field(
        True, validation_alias="RETRIEVAL_EXPERIENCE_INJECT_ENABLED")
    # 蒸馏的触发阈值(确定性闸,零模型调用):**全局**累计完成提问数。与两条巡固
    # 链路的阈值同款 ``ge=1``——0 会让每一次提问都排一次有界 LLM 调用,那不是
    # 「学得更快」,是把一个后台整理变成随每次问答触发的成本。
    # ⚠ 计数是**进程内**的,重启归零。这是刻意接受的:经验库是纯增量优化,不是
    # 正确性要求,重启后少蒸馏一轮的代价是零;而把它持久化就要么新开一张表,
    # 要么把一个全局计数器塞进一张按 notebook 分区的表里。
    # ⚠ 默认值与 ``RETRIEVAL_EXPERIENCE_BATCH_RUNS``(每批读取的 run 数上限,
    # 40)对齐,而不是任取一个大于它的数:两者相等让相邻两个批次天然趋于「刚好
    # 衔接、不重叠」,读全局最近 40 条完成提问的批次读到的正是上一次触发之后
    # 新增的那些——真正的重叠仍会发生(触发计数到达阈值与实际读取之间有间隙),
    # 但把默认值对齐到批次大小是把重叠窗口压到最小,而不是放大它。
    retrieval_experience_trigger: int = Field(
        40, ge=1, validation_alias="RETRIEVAL_EXPERIENCE_TRIGGER")
    # 单库链路的触发阈值:**这一个笔记本**累计完成的 reasoning 提问数。同款
    # ``ge=1``,同款进程内计数(按 notebook 一个计数器,重启归零)。
    # ⚠ 默认 10 **小于**批读取上限 ``RETRIEVAL_EXPERIENCE_BATCH_RUNS``(40),
    # 与全局阈值「与批上限对齐」的取法**刻意相反**:一个库攒满 40 次提问要很久,
    # 而 10 次已经够看出这个库里哪种打法好用(2026-09-22 用户裁决)。相邻两批
    # 因此有约 30 条 run 重叠,重复计数由 provenance 去重吸收——``support`` 只
    # 对尚未出现在条目 provenance 里的 run 递增,所以重叠的代价是模型多看一遍
    # 同样的样本,不是证据被虚增。
    retrieval_experience_notebook_trigger: int = Field(
        10, ge=1, validation_alias="RETRIEVAL_EXPERIENCE_NOTEBOOK_TRIGGER")
    # Collaboration process-local bounds, adaptive poll intervals and local
    # activity retention. This feature deliberately has no deployment toggle.
    collab_pulse_interval_seconds: int = Field(15, ge=1, validation_alias="COLLAB_PULSE_INTERVAL_SECONDS")
    collab_pulse_slow_intervals: str = Field("30,60", validation_alias="COLLAB_PULSE_SLOW_INTERVALS")
    collab_pulse_pool_wait_slow_ms: float = Field(50, ge=0, validation_alias="COLLAB_PULSE_POOL_WAIT_SLOW_MS")
    collab_pulse_pool_wait_very_slow_ms: float = Field(200, ge=0, validation_alias="COLLAB_PULSE_POOL_WAIT_VERY_SLOW_MS")
    collab_pulse_ring_size: int = Field(64, ge=1, validation_alias="COLLAB_PULSE_RING_SIZE")
    collab_pulse_max_notebooks: int = Field(2000, ge=1, validation_alias="COLLAB_PULSE_MAX_NOTEBOOKS")
    notebook_activity_retention_days: int = Field(90, ge=1, validation_alias="NOTEBOOK_ACTIVITY_RETENTION_DAYS")
    notebook_activity_panel_limit: int = Field(50, ge=1, validation_alias="NOTEBOOK_ACTIVITY_PANEL_LIMIT")
    notebook_activity_queue_size: int = Field(256, ge=1, validation_alias="NOTEBOOK_ACTIVITY_QUEUE_SIZE")

    @model_validator(mode="after")
    def validate_collab_pulse_intervals(self):
        try:
            intervals = tuple(int(value) for value in self.collab_pulse_slow_intervals.split(","))
        except ValueError:
            raise ValueError("COLLAB_PULSE_SLOW_INTERVALS requires two increasing positive integers") from None
        if len(intervals) != 2 or not self.collab_pulse_interval_seconds < intervals[0] < intervals[1]:
            raise ValueError("COLLAB_PULSE_SLOW_INTERVALS must increase above COLLAB_PULSE_INTERVAL_SECONDS")
        if self.collab_pulse_pool_wait_slow_ms >= self.collab_pulse_pool_wait_very_slow_ms:
            raise ValueError("COLLAB_PULSE_POOL_WAIT thresholds must increase")
        return self

    # 自动用户记忆(设计 2026-10-28,D1–D21):部署级总开关只决定「用户能不能把
    # 记忆模式切到 suggest」。判据只有一处——``memory_suggest_wiring.
    # memory_suggest_wiring_active``,观察者端口、job、API 与 /system/config 共用;
    # 关掉即开关隐藏、端口与 job 全停、零额外查询。**过期清扫不看它**(G11):
    # 已有的未处理建议照常 30 天过期,与「留在记忆页由用户处理」一致。
    auto_memory_suggest_enabled: bool = Field(
        True, validation_alias="AUTO_MEMORY_SUGGEST_ENABLED")
    # 按信号类各一把开关(D11):关掉某一类即取样与触发都不再产出这一类;全部关闭
    # 时观察者端口与部署开关关闭同样直接返回、零写入(G26)。
    auto_memory_suggest_clarified_enabled: bool = Field(
        True, validation_alias="AUTO_MEMORY_SUGGEST_CLARIFIED_ENABLED")
    auto_memory_suggest_repeated_enabled: bool = Field(
        True, validation_alias="AUTO_MEMORY_SUGGEST_REPEATED_ENABLED")
    auto_memory_suggest_corrected_enabled: bool = Field(
        True, validation_alias="AUTO_MEMORY_SUGGEST_CORRECTED_ENABLED")
    # 以下全是成本与预算(G9),算法定义的常量在 ``memory_suggest_contracts``。
    # 一律 ``ge=1``:0 要么让每次提问都排一次模型调用(触发),要么让特性开着却
    # 永远不产出(其余各项),两者都不是「更保守」。确切取值只登记在
    # docs/product-and-api*.md。
    # 触发:本人在本库每累计这么多次网页提问排一次 job(带澄清答复的提问直接达阈)。
    auto_memory_suggest_trigger: int = Field(
        5, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_TRIGGER")
    # 积压闸:本人在本库未采纳的系统建议待确认数达到它即零调用。
    auto_memory_suggest_backlog_max: int = Field(
        5, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_BACKLOG_MAX")
    # 每人每天(UTC 日、跨库合计)模型调用上限,条件 UPDATE 预占。
    auto_memory_suggest_daily_cap: int = Field(
        3, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_DAILY_CAP")
    # 每轮送模的信号项上限与写入的新候选上限。
    auto_memory_suggest_items_per_run: int = Field(
        8, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_ITEMS_PER_RUN")
    auto_memory_suggest_candidates_per_run: int = Field(
        3, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_CANDIDATES_PER_RUN")
    # 模型输入的四个字符上限:每项问题、每项澄清问答、每项回答节选、整轮合计。
    # 截断只走这一组字段(取样投影、prompt 渲染共用)。
    auto_memory_suggest_question_max_chars: int = Field(
        500, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_QUESTION_MAX_CHARS")
    auto_memory_suggest_clarification_max_chars: int = Field(
        500, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_CLARIFICATION_MAX_CHARS")
    auto_memory_suggest_answer_excerpt_max_chars: int = Field(
        1500, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_ANSWER_EXCERPT_MAX_CHARS")
    auto_memory_suggest_input_max_chars: int = Field(
        8000, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_INPUT_MAX_CHARS")
    # 单次模型调用的输出 token 上限。
    auto_memory_suggest_output_max_tokens: int = Field(
        1024, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_OUTPUT_MAX_TOKENS")
    # 未处理建议的过期天数(迁为「已忽略」,修订原因 expired)与负缓存有效天数。
    auto_memory_suggest_expiry_days: int = Field(
        30, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_EXPIRY_DAYS")
    auto_memory_suggest_declined_ttl_days: int = Field(
        30, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_DECLINED_TTL_DAYS")
    # 过期清扫每轮处理的行数上限。
    auto_memory_suggest_expiry_sweep_limit: int = Field(
        500, ge=1, validation_alias="AUTO_MEMORY_SUGGEST_EXPIRY_SWEEP_LIMIT")
    # 推理模式(交互式,用户在线等)专用的 per-call LLM 超时/重试,与批量抽取
    # 的全局 openai_compat_* 解耦：单步更短超时 + 更少重试，避免卡死时久等。
    reasoning_timeout_seconds: int = Field(90, validation_alias="REASONING_TIMEOUT_SECONDS")
    reasoning_max_retries: int = Field(1, validation_alias="REASONING_MAX_RETRIES")
    # 逐步推理(规划 + 每一轮反思)的单次输出上限。与 `answer_max_tokens` 同款:
    # 一个**输出更长的工种**从全局默认里分出来,而不是把全局调高。
    # 默认取 16384 而不是 `openai_compat_max_tokens` 的 8192:2026-09-08 本机
    # deepseek-v4-flash 实测,思考模式下 118 次反思调用有 6 次的 completion_tokens
    # 恰好等于 8192——推理过程把输出预算吃光,最终 JSON 一个 token 都没轮到,
    # 客户端只看到一份空正文。给反思一个与答案合成同档的上限,是把这一类失败
    # 从"模型抽风"还原成"预算不够"。
    # ge=1:0 在 `openai_compat_max_tokens` 那里的语义是"不传、随服务端默认",
    # 而这里的存在理由就是**显式**要一个更高的上限,再留一个"其实不生效"的取值
    # 只会让一次误配静默退回 8192。
    reasoning_max_tokens: int = Field(
        16384, ge=1, validation_alias="REASONING_MAX_TOKENS")
    # Accepted for compatibility only; retired global mode aliases chunk.
    global_max_communities: int = Field(20, validation_alias="GLOBAL_MAX_COMMUNITIES")
    # 问题感知证据精炼: 默认开启(隔离 eval: 正确性 1.57→1.73 且伪引用全层→0%;
    # 代价每 ask 多 1 次 LLM)。答题前对已装配证据按问题抽"相关要点"前置,聚焦答题。设 false 关。
    kg_query_refine_enabled: bool = Field(True, validation_alias="KG_QUERY_REFINE_ENABLED")
    query_refine_max_chars: int = Field(4000, validation_alias="QUERY_REFINE_MAX_CHARS")
    query_refine_max_items: int = Field(
        12, ge=1, validation_alias="QUERY_REFINE_MAX_ITEMS"
    )
    # Relationship lines appended to the citable evidence context are ranked
    # by support. Their result-changing take belongs beside the other Ask
    # retrieval budgets rather than in evidence_context.py as ``[:30]``.
    ask_context_relation_limit: int = Field(
        30, ge=1, validation_alias="ASK_CONTEXT_RELATION_LIMIT"
    )
    # chunk-native 检索分块: chunk 目标字数 / 相邻重叠(P1 overlap 默认 0)。
    chunk_target_chars: int = Field(600, validation_alias="CHUNK_TARGET_CHARS")
    chunk_overlap_chars: int = Field(0, validation_alias="CHUNK_OVERLAP_CHARS")
    # 导航页判定(写侧开关,app/services/navigation_chunks.py):建块时与服务就绪后的
    # 后台回填是否判定目录/图表清单类导航页并写 chunks.navigation。关闭时建块一律写 0、
    # 不置 navigation_scanned_at,后台回填不扫描(之后再打开,未判定的来源会被补判)。
    navigation_detection_enabled: bool = Field(
        True, validation_alias="NAVIGATION_DETECTION_ENABLED"
    )
    # 导航页剔除(读侧开关,app/services/navigation_filter.py):检索各产出点是否剔除
    # chunks.navigation=1 的块(以及只属于这类块的元素)。关闭 = 剔除全部旁路、检索回到
    # 有标记之前的结果;误判事故时无需写库即可止血(标记本身由写侧开关与 --clear 管)。
    retrieval_navigation_filter_enabled: bool = Field(
        True, validation_alias="RETRIEVAL_NAVIGATION_FILTER_ENABLED"
    )
    # chunk-native 检索: 大召回候选数 / MMR 精选数 / MMR λ / 答案上下文预算(长上下文综合)。
    chunk_recall: int = Field(200, validation_alias="CHUNK_RECALL")   # mix 候选池/MMR 候选;LightRAG 风格猛召回
    # 联邦 chunk 通道:挂载参考库的原文段落是否进入 chunk 召回。关掉 = 参与集恒
    # 等于 active 一本,联邦模块整体短路回单库召回。上界按 MOUNT_ORDER 截断并发
    # 内容无关事件,绝不静默扩张。扇出上限是「库 × 子查询」压成一层后的总工作位
    # 数,默认 8 与联邦化之前 `_retrieve_chunks_multi` 里的字面量一致,所以单库多
    # 子查询的并发峰值逐字不变,只是任务的构成变了。
    chunk_federation_enabled: bool = Field(
        True, validation_alias="CHUNK_FEDERATION_ENABLED")
    chunk_federation_max_participants: int = Field(
        8, ge=1, le=8, validation_alias="CHUNK_FEDERATION_MAX_PARTICIPANTS")
    chunk_fanout_max_workers: int = Field(
        DEFAULT_CHUNK_FANOUT_MAX_WORKERS, ge=1, le=16,
        validation_alias="CHUNK_FANOUT_MAX_WORKERS")
    # 跨库合并的「可比模式」下限。联邦 chunk 的每一个库走的是**同一条**生产者
    # (``_retrieve_chunks``,同一个 0..1 ``_fuse`` 量纲),所以各库的分数跨库可比
    # ——这与全局问答「不同生产者的分不可比」的前提不同。峰值低于「全场最高峰值 ×
    # 本值」的库因此拿不到保底名额(它的命中仍参与剩余名额竞争),剩余名额也改按
    # 跨库归一的 ``(score/全场最高)/名次`` 排。设 0 = 逐字回到每库保底一条、只与
    # 自己最高分比的旧行为(全局问答那条调用点恒是这个语义,它不传本参数)。
    chunk_federation_peer_floor: float = Field(
        0.5, ge=0, le=1, validation_alias="CHUNK_FEDERATION_PEER_FLOOR")
    # 当前笔记本在**最终入选证据**里的保底份额。产品规则:当前笔记本是主体,挂载
    # 的参考库是补充。召回池按分数合并后,选择层只认相对分,于是「几篇短文的当前库
    # 0.30~0.40 + 一个 40 条 0.60~0.85 的参考库」会把席位全给参考库——用户问自己
    # 刚上传的文档,却一条自己的原文都拿不到。席位数 = min(k, ceil(k × 本值)),
    # k = `chunk_mmr_k`;合格候选(非生成问题补充、非纯图谱、相关度 ≥ 0.12 或精确
    # 命中,判据 `retrieval.active_reserve_eligible`)不足时以实际数量为上限,
    # 相同正文只占一席。只约束机械切分,不覆盖模型判断。作用面(逐条追加):
    # - chunk 模式 MMR / 配额融合:最终选择之后替换排在最后的参考库条目;答案渲染
    #   预算装不下时先丢非保底行(`retrieval.spare_reserved_rows`);
    # - chunk 模式 mix:rerank + token 预算切分里排在图谱、精确席位之后的最后一条
    #   保底规则(不扩预算、不挤掉前两者);
    # - 全局(对等)问答的 mix 切分:没有主体库,同样的席位数按最佳命中顺序分给
    #   各参与库(与精确席位同一套逐库分法);其余分支对等模式下为 0;
    # - reasoning 单次合成:精确前缀之后的当前库前缀(席位 − 精确前缀已含的当前库
    #   段落数;对等模式逐库分),只重排不丢弃(`chunk_federation.reasoning_order_for`);
    # - 按节合成:同一前缀只在每节自己绑定的段落之间生效,不跨节注入未绑定段;
    # - 深度报告逐节撰写:绑定段在前(其中当前库段落先抵扣席位)→ 精确前缀 → 未绑
    #   定段之间的当前库 / 逐库前缀;
    # - 原文段下限:reasoning 合成的结构化块照旧渲染,只有会把精确 + 当前库 / 逐库
    #   前缀(按真实渲染长度计,至多半个分区,`retrieval.passage_floor`)挤出 prompt
    #   时才在上限下重渲;精确前缀那部分在本值为 0 时照样生效。
    # 设 0 = 关闭以上保底席位(原文段下限里精确前缀那部分没有开关)、回到纯相关度。池里没有参考
    # 库条目时规则恒惰性,所以未挂参考库的笔记本逐值不变。回滚开关是本参数而不是
    # `CHUNK_FEDERATION_ENABLED`:关联邦后 KG overlay / PPR 仍会带进挂载库段落。
    # 越界(<0 或 >1)启动期校验拒启。
    chunk_federation_active_reserve: float = Field(
        0.25, ge=0, le=1, validation_alias="CHUNK_FEDERATION_ACTIVE_RESERVE")
    # 词法候选的语料语言闸:库内没有任何 CJK 字符时,丢掉纯 CJK 的三字片段词项
    # ——它们对该库保证零命中,却在 PostgreSQL 上各买一次真实探针(实测 7,026 块
    # 的英文库:64 词项 29.7s/26 行,其中 26 行全部来自 2 个拉丁词项;报告 4 节
    # 并发即撞 POSTGRES_STATEMENT_TIMEOUT_SECONDS,整条词法臂 fail-open 阵亡)。
    # 只做 CJK 方向,只过滤优先头之后的词项;判据是既有采样探针 `_notebook_langs`。
    # 设 false 完全回到接入前(不过滤、零行为差异),用于探针误判某库时的临时恢复。
    lexical_language_gate_enabled: bool = Field(
        True, validation_alias="LEXICAL_LANGUAGE_GATE_ENABLED")
    # PostgreSQL 大库 KG 名词法探针的 GiST KNN 早停(默认开;设 false 回滚)。
    # 现状 ORDER BY similarity 是形态 B:LIMIT 无法提前终止,常见短词要对全部
    # trgm 候选回表、算相似度、排序(9.1M 行 base 实测 'DAC' 单词项 7.4s,多词项
    # 直接超时,整条词法臂 fail-open 阵亡)。KNN(`<->` 距离序)按相似度序增量
    # 吐行、到 LIMIT 即停(同库实测 123ms,60×)。只改访问路径,分数仍是
    # similarity();等相似度并列类内的成员选择可能与旧路径不同、且 KNN 自身在
    # 并列类内不是 run-to-run 稳定的(实测 'DAC' 有 285 行 sim=1.0 同名对象)
    # ——登记接受的取舍(2026-08-06 拍板:60× 收益优先;需要位稳定候选集的部署
    # 用本开关回滚)。只在 PostgreSQL 且存在精确匹配形状的 GiST 索引时生效
    # (运行时探测,缺索引静默走旧路径;PG 侧每次未收窄探针为规模判定付一条
    # 已索引的单行版本查询——亚毫秒,登记接受,见 _lexical_knn_allowed);
    # SQLite 适配器声明不具备该能力(lexical_knn_capable=False),判定在读取任何
    # 规模统计之前零成本短路——发行默认后端不为 PG 专属特性付哪怕一条查询。
    postgres_lexical_knn_enabled: bool = Field(
        True, validation_alias="POSTGRES_LEXICAL_KNN_ENABLED")
    # KNN 路由的规模下限(nodes+chunks)。GiST 索引没有 notebook 键,KNN 走的是
    # **全库**距离序、逐行按 notebook 过滤——只有目标库在整张表里占主导份额时才
    # 划算;小份额库要在别人的行里翻找自己的 67 条,反而丢掉它刚拿到的复合 GIN
    # 快路径。份额没有零查询的算法,用远高于 copyable 闸(5000)的绝对下限近似:
    # 请把它设在「除主导库外最大的那个库」之上(实测部署:主导库 1.1e7,次大 2.7e4,
    # 默认 5e5 干净分割)。低于下限 → 结果等价的 notebook-scoped 拆分路径。
    postgres_lexical_knn_min_rows: int = Field(
        500_000, validation_alias="POSTGRES_LEXICAL_KNN_MIN_ROWS")
    # 只让短拉丁词进入全局 GiST KNN。生产逐词项 EXPLAIN 证明 CJK 与长句会把
    # `<->` 有序扫描退化为近全索引遍历(单词项 1–5s、几乎零命中)，而同一词项
    # 避开 ordered KNN、走 notebook-scoped 拆分 `%` / ILIKE arm 只需毫秒级。
    # planner 可选复合 GIN 或其他可用 bitmap 组合；该阈值只
    # 选择等价访问路径，不裁掉词项，也不改变每词项候选预算或最终排序。
    postgres_lexical_knn_max_term_chars: int = Field(
        32,
        ge=3,
        le=MAX_EXACT_PHRASE_CHARS,
        validation_alias="POSTGRES_LEXICAL_KNN_MAX_TERM_CHARS",
    )
    chunk_mmr_k: int = Field(16, validation_alias="CHUNK_MMR_K")
    chunk_mmr_lambda: float = Field(0.5, validation_alias="CHUNK_MMR_LAMBDA")
    chunk_answer_budget_chars: int = Field(30000, validation_alias="CHUNK_ANSWER_BUDGET_CHARS")
    global_ask_candidate_limit: int = Field(
        64, ge=1, validation_alias="GLOBAL_ASK_CANDIDATE_LIMIT",
    )
    global_ask_history_turns: int = Field(
        10, ge=0, validation_alias="GLOBAL_ASK_HISTORY_TURNS",
    )
    # 跨库参与上限是**产品裁决**的硬顶,不是部署可以往上调的成本旋钮(`le=8`):
    # 一次全局提问的检索阶段会被放大到 N 个库,每个库各占一条数据库连接与一份
    # 候选池,库越多答案越稀薄而延迟越长。往下调仍然自由。
    global_ask_max_notebooks: int = Field(
        8, ge=1, le=8, validation_alias="GLOBAL_ASK_MAX_NOTEBOOKS",
    )
    global_ask_max_concurrent: int = Field(4, ge=1, validation_alias="GLOBAL_ASK_MAX_CONCURRENT")
    # 单个任务内**同时**检索的库数。逐库串行时总延迟 = 各库之和(线上 13 库
    # 实测 18 秒);这里给并行一个全局上界,因为每个检索线程各占一条 PG 连接,
    # 默认池只有 10。上限 8 与 `global_ask_max_notebooks` 同顶——再高也没有
    # 更多库可分。
    global_ask_retrieval_concurrency: int = Field(
        4, ge=1, le=8, validation_alias="GLOBAL_ASK_RETRIEVAL_CONCURRENCY",
    )
    global_ask_min_relevance: float = Field(
        0.25, ge=0, le=1, validation_alias="GLOBAL_ASK_MIN_RELEVANCE",
    )
    global_ask_relative_relevance: float = Field(
        0.6, ge=0, le=1, validation_alias="GLOBAL_ASK_RELATIVE_RELEVANCE",
    )
    global_ask_retrieval_timeout_seconds: float = Field(
        30, gt=0, validation_alias="GLOBAL_ASK_RETRIEVAL_TIMEOUT_SECONDS",
    )
    global_ask_notebook_timeout_seconds: float = Field(
        5, gt=0, validation_alias="GLOBAL_ASK_NOTEBOOK_TIMEOUT_SECONDS",
    )
    global_ask_shutdown_timeout_seconds: float = Field(
        5, gt=0, validation_alias="GLOBAL_ASK_SHUTDOWN_TIMEOUT_SECONDS",
    )
    # 对等(全局)模式下双语关键词补召回臂逐库联邦化的回退开关。开着时每个参与库
    # 各跑一次同一套关键词全文检索、按库轮转交错并以 GLOBAL_ASK_CANDIDATE_LIMIT
    # 封顶;关掉即回到「对等模式整条不跑」。单库问答不读它。
    global_ask_keyword_arm_enabled: bool = Field(
        True, validation_alias="GLOBAL_ASK_KEYWORD_ARM_ENABLED",
    )
    # 对等(全局)模式下精确标识符臂逐库联邦化的回退开关。开着时问题里有可探测
    # 名称才对每个参与库各查一次、按库以整节轮转交错并以 GLOBAL_ASK_CANDIDATE_LIMIT
    # 封顶(不切断一节);关掉即回到「对等模式整条不跑」。仍受 EXACT_LOOKUP_ENABLED
    # 总闸约束;单库问答不读它。
    global_ask_exact_arm_enabled: bool = Field(
        True, validation_alias="GLOBAL_ASK_EXACT_ARM_ENABLED",
    )
    # 对等(全局)模式下原文元素检索臂(reasoning 的 search_elements 动作与首轮全空
    # 时的自动补腿)逐库联邦化的回退开关。开着时每个参与库各跑一次同一套单库元素
    # 检索、各带冻结天花板,按库轮转合并并以单库元素上限封顶;关掉即回到「对等模式
    # 整条不跑、动作不提供」。单库问答不读它。
    global_ask_element_arm_enabled: bool = Field(
        True, validation_alias="GLOBAL_ASK_ELEMENT_ARM_ENABLED",
    )
    document_overview_max_elements: int = Field(
        64, ge=2, validation_alias="DOCUMENT_OVERVIEW_MAX_ELEMENTS",
    )
    # 大库 chunk 暴力回退守卫:ANN 不可用(未建 scale 索引/embed 失败/ANN fail-open)
    # 时,chunk 数超过该阈值的库不再「全表拉文本+全量纯 Python 分词」(生产 55 万 KG
    # 级库曾因 .env 丢失走到这里,单问磨半小时),改走 FTS 词法候选+有界打分并发
    # chunk_bruteforce_skipped 事件;真解仍是建 scale 索引(chunk ANN)。
    # 0 = 关守卫(任何规模都保留全量暴力)。
    chunk_bruteforce_max_chunks: int = Field(
        20000, validation_alias="CHUNK_BRUTEFORCE_MAX_CHUNKS")
    # P3 查询改写/扩展: 多子查询上限(0=禁用多子查询); 开关(false→单查询 MMR 原路径)。
    chunk_max_subqueries: int = Field(4, validation_alias="CHUNK_MAX_SUBQUERIES")
    query_rewrite_enabled: bool = Field(True, validation_alias="QUERY_REWRITE_ENABLED")
    # P4: 摄取默认不抽 KG(只建 chunk);要严格推理时经"建图"端点/离线 CLI 按需构建。
    # True 恢复旧"每次摄取整库自动抽"行为(迁移/测试逃生口)。base 库复用 tier='base'。
    kg_auto_extract: bool = Field(False, validation_alias="KG_AUTO_EXTRACT")
    # 冲突消解(conflict resolution): 默认关闭(opt-in)。开启后建图末尾跑一遍 KG
    # 矛盾三元组检测+LLM裁决+写回(keep/discard/modify)。设计见
    # docs/superpowers/specs/2026-06-17-kg-conflict-resolution-design.md。
    kg_conflict_resolution_enabled: bool = Field(False, validation_alias="KG_CONFLICT_RESOLUTION_ENABLED")
    # 自动应用阈值: 裁决 confidence ≥ 此值才自动写回; 低于则入评审队列等人工确认。
    # 设 1.0 = 纯评审模式(只检测不自动改图)。
    kg_conflict_auto_apply_threshold: float = Field(0.95, validation_alias="KG_CONFLICT_AUTO_APPLY_THRESHOLD")
    # 语义候选阈值: 端点对象 embedding 余弦 ≥ 此值才作为 semantic 冲突候选(高=更稀疏)。
    kg_conflict_sim_threshold: float = Field(0.8, validation_alias="KG_CONFLICT_SIM_THRESHOLD")
    # 语义策略的规模分派阈值: 同类型组内节点数 ≤ 此值走原逐对暴力余弦(逐位保持既有
    # 行为); 超过则改 hnswlib cosine ANN 近邻(近似召回,登记接受的行为差异——阈值以下
    # 一字不差,阈值以上的库在改造前根本跑不完 O(N²))。
    # 512 不是 2000: C(512,2)≈13 万次 1024 维点积尚在秒级,而 C(2000,2)≈200 万次
    # 是分钟级的纯 Python 二次方窗口——数百节点的典型库仍整段走精确分支。
    kg_conflict_semantic_bruteforce_max: int = Field(
        512, gt=0, validation_alias="KG_CONFLICT_SEMANTIC_BRUTEFORCE_MAX"
    )
    # ANN 分支每个节点取的近邻数(不含自身)。
    kg_conflict_semantic_ann_k: int = Field(
        10, gt=0, validation_alias="KG_CONFLICT_SEMANTIC_ANN_K"
    )
    # 进入 LLM 裁决的候选总上限;按信号类(边策略 / 节点策略)各分一半配额,某类
    # 用不满的额度让给另一类,类内保留检测器产出序。纯前缀截断会让一个 hub 产生的
    # shared_head 边候选吃光预算、判别类候选整类消失。分类截断数进返回值与事件日志。
    kg_conflict_max_candidates: int = Field(
        800, gt=0, validation_alias="KG_CONFLICT_MAX_CANDIDATES"
    )
    # 规模准入: 活跃知识对象数超过此值时拒绝触发冲突检测(409/建图末尾跳过),不把
    # 超大库放进注定跑不完的后台任务。内存依据: 向量以一整块 (N, dim) float32 装载,
    # 20 万 × 1024 维 ≈ 0.8 GB;判别索引每个对象只留 (组号, 余量哈希) 整数对。
    kg_conflict_max_objects: int = Field(
        200000, gt=0, validation_alias="KG_CONFLICT_MAX_OBJECTS"
    )
    # Relation-side admission is independent of the object ceiling: a sparse
    # object set may still carry a very dense relation graph.  The resolver
    # refuses the whole pass (never a partial candidate set) above this rail.
    kg_conflict_max_relations: int = Field(
        1000000, gt=0, validation_alias="KG_CONFLICT_MAX_RELATIONS"
    )
    # chunk×graph mix: 叠加 KG 子图 block 和源 chunk 进候选池(默认开)。关闭后退化为纯 chunk 检索。
    chunk_kg_overlay_enabled: bool = Field(True, validation_alias="CHUNK_KG_OVERLAY_ENABLED")
    # Candidate widths for the optional chunk×KG overlay. They are retrieval
    # budgets (not protocol constants), and therefore must be named/tunable.
    chunk_kg_node_seed_top_n: int = Field(
        DEFAULT_CHUNK_KG_NODE_SEED_TOP_N,
        ge=1,
        validation_alias="CHUNK_KG_NODE_SEED_TOP_N",
    )
    chunk_kg_relation_seed_top_n: int = Field(
        DEFAULT_CHUNK_KG_RELATION_SEED_TOP_N,
        ge=1,
        validation_alias="CHUNK_KG_RELATION_SEED_TOP_N",
    )
    chunk_kg_max_depth: int = Field(
        DEFAULT_CHUNK_KG_MAX_DEPTH,
        ge=1,
        validation_alias="CHUNK_KG_MAX_DEPTH",
    )
    chunk_kg_fan_out: int = Field(
        DEFAULT_CHUNK_KG_FAN_OUT,
        ge=1,
        validation_alias="CHUNK_KG_FAN_OUT",
    )
    # Final mix selection reserves this many slots for graph-only chunks when
    # they clear the existing relevance floor.  It never enlarges the token
    # budget or changes the historical oversized-first-chunk exception.
    chunk_graph_reserve: int = Field(0, validation_alias="CHUNK_GRAPH_RESERVE")
    # Selected-source graph snapshots are an internal, read-only preparation
    # surface until a later rollout PR wires them into Ask/Report. Every
    # projection query probes LIMIT+1 and disables only the affected channel
    # when a rail is crossed; none may fall back to a whole-notebook scan.
    source_subgraph_max_sources: int = Field(
        32, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_SOURCES"
    )
    source_subgraph_max_objects: int = Field(
        20_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_OBJECTS"
    )
    source_subgraph_max_relations: int = Field(
        40_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_RELATIONS"
    )
    source_subgraph_max_chunks: int = Field(
        20_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_CHUNKS"
    )
    source_subgraph_max_facts: int = Field(
        20_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_FACTS"
    )
    source_subgraph_max_fact_elements: int = Field(
        60_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_FACT_ELEMENTS"
    )
    source_subgraph_max_memberships: int = Field(
        60_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_MEMBERSHIPS"
    )
    source_subgraph_max_cluster_memberships: int = Field(
        20_000, gt=0, validation_alias="SOURCE_SUBGRAPH_MAX_CLUSTER_MEMBERSHIPS"
    )
    source_subgraph_cache_max_entries: int = Field(
        64, gt=0, validation_alias="SOURCE_SUBGRAPH_CACHE_MAX_ENTRIES"
    )
    # The artifact PPR lane shares the selected-source graph row rails above.
    # Its separate iteration ceiling bounds request-time full-CSR passes.
    source_partitioned_ppr_max_iterations: int = Field(
        30, gt=0, le=100, validation_alias="SOURCE_PARTITIONED_PPR_MAX_ITERATIONS"
    )
    # 精确标识符 fast path(exact_lookup):问题里出现 `_`/`-`/`.` 连接的完整命令名
    # (set_db、place_opt_design)时,先精确定位它所在的小节,再把整节的 chunk 一次
    # 取齐并入候选——手册小节被 600 字分块切成主描述/参数表/示例,普通检索只召回
    # 其中最相关的一块,答案就缺参数细节。零模型调用、零 embedding;查询里没有标识符
    # 时整条通道零 IO(总闸在 identifier_terms)。
    exact_lookup_enabled: bool = Field(True, validation_alias="EXACT_LOOKUP_ENABLED")
    # 一次问答最多用前 N 个标识符探测(粘贴整页命令表时的上界)。
    # 正值约束保证启用的通道始终能探测标识符;禁用使用 EXACT_LOOKUP_ENABLED。
    exact_lookup_max_identifiers: int = Field(
        3, ge=1, validation_alias="EXACT_LOOKUP_MAX_IDENTIFIERS")
    # 每个标识符的精确命中窗口(用于统计哪个小节命中最多,不是最终结果数)。
    exact_lookup_fts_k: int = Field(50, validation_alias="EXACT_LOOKUP_FTS_K")
    # 最多取齐几个小节 / 每个小节最多取几块 —— 通道的结构性硬界。
    exact_lookup_max_sections: int = Field(
        3, validation_alias="EXACT_LOOKUP_MAX_SECTIONS")
    exact_lookup_max_chunks_per_section: int = Field(
        12, validation_alias="EXACT_LOOKUP_MAX_CHUNKS_PER_SECTION")
    # mix 最终选择为精确小节 chunk 预留的席位数。与 chunk_graph_reserve 同构:
    # 只在既有 token 预算内预留,绝不扩预算,也不制造第二个 oversize 例外。
    exact_section_reserve: int = Field(4, validation_alias="EXACT_SECTION_RESERVE")
    # reasoning 合成装配里为精确通道 chunk 预留的**前缀席位**数:排序之后、装进
    # 合成上下文之前,把至多这么多条带 `exact_lookup` 标记的块稳定地提到最前。
    # 刻意不与 `exact_section_reserve` 共用一个旋钮——那个是 mix **最终选择**里的
    # token 席位(对 rerank 序生效),这个是**合成上下文**里的字符前缀(对相关度序
    # 生效);量纲(token / 字符)、作用对象(选择 / 装配)、候选规模(mix 单次 ≤36,
    # reasoning 一个 run 可到 144)三样都不同,把它们绑在一起等于用一个数字同时
    # 回答两个不同的问题。0 = 完全惰性(与 `chunk_graph_reserve` 同一条惰性合同:
    # 关掉之后这条通路逐字节回到接入之前)。席位只改顺序,绝不扩预算。
    reasoning_exact_reserve: int = Field(
        4, validation_alias="REASONING_EXACT_RESERVE")
    # chunk×graph mix token 预算(照 LightRAG 6000/8000/30000)。
    max_entity_tokens: int = Field(6000, validation_alias="MAX_ENTITY_TOKENS")
    max_relation_tokens: int = Field(8000, validation_alias="MAX_RELATION_TOKENS")
    max_total_tokens: int = Field(30000, validation_alias="MAX_TOTAL_TOKENS")

    # LLM interaction logging. Records every chat/embedding call (request,
    # response, latency, token usage, errors) to a JSONL file plus a brief
    # console line. Defaults on; no-op when the LLM is not configured.
    llm_log_enabled: bool = Field(True, validation_alias="LLM_LOG_ENABLED")
    llm_log_path: str = Field(".local/logs/llm.jsonl", validation_alias="LLM_LOG_PATH")
    llm_log_max_chars: int = Field(4000, validation_alias="LLM_LOG_MAX_CHARS")
    # Strict JSON remains the fast path. Approved interactive workloads may
    # conservatively recover complete object-shaped responses with quote/comma
    # defects; shadow measures repairability without changing acceptance.
    model_json_repair_mode: Literal["off", "shadow", "on"] = Field(
        "on", validation_alias="MODEL_JSON_REPAIR_MODE"
    )

    # General event logging: HTTP requests, async pipeline stages, status
    # transitions. Written to <event_log_dir>/<channel>.jsonl plus the console.
    event_log_enabled: bool = Field(True, validation_alias="EVENT_LOG_ENABLED")
    event_log_dir: str = Field(".local/logs", validation_alias="EVENT_LOG_DIR")
    # Live-process diagnostics: the runtime.json heartbeat, thread-dumps.log and
    # incident.lock (see docs/operations.md). Relative paths anchor to the repo
    # root like storage_dir; blank falls back to this default. The incident
    # collector resolves the same setting via scripts/diag_common.py.
    diagnostics_dir: str = Field(".local/diagnostics", validation_alias="DIAGNOSTICS_DIR")
    # Requests slower than this (ms) are flagged SLOW so "stuck" calls stand out.
    slow_request_ms: int = Field(3000, validation_alias="SLOW_REQUEST_MS")

    # Read-only debug log viewer endpoints (/api/debug/logs/...). Local dev tool;
    # opt in with DEBUG_LOGS_ENABLED=true because full records may contain
    # prompt/response text from private source material.
    debug_logs_enabled: bool = Field(False, validation_alias="DEBUG_LOGS_ENABLED")

    # /dev/logs "Activity" view (default tab). Distinct from debug_logs_enabled:
    # this gates the three admin activity endpoints (own/other users' asks,
    # source lists, ask detail incl. full question/answer text), not JSONL log
    # file reads. Defaults on because Activity is the default tab; deployments
    # that care about cross-user question/answer visibility can opt out.
    user_activity_view_enabled: bool = Field(
        True, validation_alias="USER_ACTIVITY_VIEW_ENABLED"
    )
    # Deleting a notebook removes its corpus, answers and traces immediately,
    # but the administrator's content-minimal activity snapshot remains for a
    # bounded audit window. The deletion path stamps each snapshot with its
    # exact expiry; reads exclude expired rows even before physical GC runs.
    user_activity_retention_days: int = Field(
        180,
        ge=1,
        le=3650,
        validation_alias="USER_ACTIVITY_RETENTION_DAYS",
    )

    # Reasoning-mode professional spreadsheet analysis. Upload-time compilation
    # is deterministic and cached; Ask pays the planner cost only when both a
    # selected spreadsheet and an analytical question are present.
    spreadsheet_analysis_enabled: bool = Field(
        True, validation_alias="SPREADSHEET_ANALYSIS_ENABLED"
    )
    spreadsheet_analysis_max_cells: int = Field(
        200_000,
        ge=1_000,
        le=2_000_000,
        validation_alias="SPREADSHEET_ANALYSIS_MAX_CELLS",
    )
    spreadsheet_analysis_max_sheets: int = Field(
        32,
        ge=1,
        le=256,
        validation_alias="SPREADSHEET_ANALYSIS_MAX_SHEETS",
    )
    spreadsheet_analysis_max_cell_chars: int = Field(
        20_000,
        ge=256,
        le=1_000_000,
        validation_alias="SPREADSHEET_ANALYSIS_MAX_CELL_CHARS",
    )
    spreadsheet_analysis_result_rows: int = Field(
        100,
        ge=1,
        le=1_000,
        validation_alias="SPREADSHEET_ANALYSIS_RESULT_ROWS",
    )
    spreadsheet_analysis_result_cells: int = Field(
        2_000,
        ge=10,
        le=20_000,
        validation_alias="SPREADSHEET_ANALYSIS_RESULT_CELLS",
    )
    spreadsheet_analysis_result_bytes: int = Field(
        262_144,
        ge=1_024,
        le=2_097_152,
        validation_alias="SPREADSHEET_ANALYSIS_RESULT_BYTES",
    )
    spreadsheet_analysis_prompt_rows: int = Field(
        20,
        ge=1,
        le=100,
        validation_alias="SPREADSHEET_ANALYSIS_PROMPT_ROWS",
    )
    spreadsheet_analysis_prompt_bytes: int = Field(
        65_536,
        ge=1_024,
        le=524_288,
        validation_alias="SPREADSHEET_ANALYSIS_PROMPT_BYTES",
    )
    spreadsheet_analysis_planner_catalog_bytes: int = Field(
        32_768,
        ge=1_024,
        le=262_144,
        validation_alias="SPREADSHEET_ANALYSIS_PLANNER_CATALOG_BYTES",
    )
    # How many tables ONE planner call may name (user ruling 2026-10-19:
    # "at most 2-3", cap 3).  Still one planner call; execution and the
    # result cards grow with it, the synthesis table-block budget does not.
    spreadsheet_analysis_max_targets: int = Field(
        3,
        ge=1,
        le=3,
        validation_alias="SPREADSHEET_ANALYSIS_MAX_TARGETS",
    )
    spreadsheet_analysis_planner_timeout_seconds: float = Field(
        8.0,
        ge=1.0,
        le=60.0,
        validation_alias="SPREADSHEET_ANALYSIS_PLANNER_TIMEOUT_SECONDS",
    )
    analysis_failure_retention_days: int = Field(
        30,
        ge=1,
        le=3650,
        validation_alias="ANALYSIS_FAILURE_RETENTION_DAYS",
    )

    # PDF parsing via MinerU (decoupled from GPU). Modes:
    #   "off"  -> use local PyMuPDF4LLM (pypdf last resort; no GPU, offline)
    #   "http" -> call a remote MinerU service (mineru-api) at mineru_api_url
    #   "cli"  -> run MinerU's Python API in an isolated subprocess
    mineru_mode: str = Field("off", validation_alias="MINERU_MODE")
    mineru_api_url: str = Field("", validation_alias="MINERU_API_URL")
    mineru_backend: str = Field("pipeline", validation_alias="MINERU_BACKEND")
    # Only used by the VLM *client* backends (vlm-http-client / vlm-sglang-client):
    # the URL of a standalone VLM inference server (vllm/sglang serving MinerU's VLM).
    mineru_vlm_server_url: str = Field("", validation_alias="MINERU_VLM_SERVER_URL")
    mineru_parse_method: str = Field("auto", validation_alias="MINERU_PARSE_METHOD")
    mineru_lang: str = Field("", validation_alias="MINERU_LANG")
    mineru_model_source: str = Field("huggingface", validation_alias="MINERU_MODEL_SOURCE")
    mineru_timeout_seconds: int = Field(600, validation_alias="MINERU_TIMEOUT_SECONDS")
    # Extra attempts after a transient remote HTTP failure. Shared by the
    # self-hosted /file_parse adapter and mineru.net cloud requests.
    mineru_max_retries: int = Field(
        2,
        ge=0,
        le=5,
        validation_alias="MINERU_MAX_RETRIES",
    )
    mineru_formula_enable: bool = Field(True, validation_alias="MINERU_FORMULA_ENABLE")
    mineru_table_enable: bool = Field(True, validation_alias="MINERU_TABLE_ENABLE")

    # MinerU 内嵌图片保留（pdf/docx/pptx 抽图落盘为可见资产）。默认开；护栏
    # 让内网 mineru-api 回传载荷与磁盘占用有界，可整体关停回到「只文字」。
    mineru_return_images: bool = Field(True, validation_alias="MINERU_RETURN_IMAGES")
    mineru_max_image_bytes: int = Field(5 * 1024 * 1024, validation_alias="MINERU_MAX_IMAGE_BYTES")
    mineru_max_images_per_source: int = Field(200, validation_alias="MINERU_MAX_IMAGES_PER_SOURCE")

    # MinerU.net cloud (v4) — parse a public PDF URL or an uploaded file via the hosted service.
    # 独立于上面的 MINERU_MODE(off/http/cli)；URL 来源与上传文件在本地 MinerU 未配置时都用它作云端兜底。
    mineru_api_token: str = Field("", validation_alias="MINERU_API_TOKEN")
    mineru_api_base: str = Field("https://mineru.net", validation_alias="MINERU_API_BASE")
    mineru_cloud_model_version: str = Field("vlm", validation_alias="MINERU_CLOUD_MODEL_VERSION")
    mineru_cloud_language: str = Field("ch", validation_alias="MINERU_CLOUD_LANGUAGE")
    mineru_cloud_formula_enable: bool = Field(True, validation_alias="MINERU_CLOUD_FORMULA_ENABLE")
    mineru_cloud_table_enable: bool = Field(True, validation_alias="MINERU_CLOUD_TABLE_ENABLE")
    mineru_cloud_timeout_seconds: int = Field(600, validation_alias="MINERU_CLOUD_TIMEOUT_SECONDS")
    mineru_cloud_poll_interval_seconds: int = Field(5, validation_alias="MINERU_CLOUD_POLL_INTERVAL_SECONDS")

    database_url: str = Field(
        "sqlite:///.local/silicon_notebook.db",
        validation_alias="DATABASE_URL",
    )
    # Reserved for the later shadow-sync phase. It never changes the active backend.
    shadow_database_url: str | None = Field(None, validation_alias="SHADOW_DATABASE_URL")
    # This deployment's name in cross-environment notebook sync (e.g. "prod-shanghai").
    # `scripts/cli.sh sync export` defaults to it as source_env; empty means the
    # operator must pass --source-env explicitly on every export.
    sync_env: str = Field("", validation_alias="SILICON_NOTEBOOK_SYNC_ENV")
    # Whether `sync export` carries the Knowhow edit history
    # (knowhow_milestones / knowhow_changes). Off by default (user ruling
    # 2026-10-19): a mirror gets the tables' current state only, and the
    # history it already holds is left as it is. Read by the EXPORTING side
    # only; the package declares the choice and the importer follows it.
    # See docs/incremental-sync-design.md §3.2/§11.
    sync_knowhow_history: bool = Field(
        False, validation_alias="SILICON_NOTEBOOK_SYNC_KNOWHOW_HISTORY"
    )
    postgres_pool_min_size: int = Field(1, validation_alias="POSTGRES_POOL_MIN_SIZE")
    postgres_pool_max_size: int = Field(10, validation_alias="POSTGRES_POOL_MAX_SIZE")
    postgres_pool_acquire_timeout_seconds: int = Field(
        10,
        validation_alias="POSTGRES_POOL_ACQUIRE_TIMEOUT_SECONDS",
    )
    postgres_statement_timeout_seconds: int = Field(
        30,
        validation_alias="POSTGRES_STATEMENT_TIMEOUT_SECONDS",
    )
    # 通用 chunk FTS 是 fail-open 补召回/回退臂，不得占满整个全局
    # statement timeout。适配器在一个 savepoint 内仅缩短该词法语句。
    # 默认 3.0 而不是原来的 1.0(2026-09-14 用户裁决):1.0 正压在语料门控后实测的
    # 0.96s 尾部上,没有余量;生产 7 天 283 次词法探针里 34 次超时、再连带 108 次
    # 同轮熔断跳过,丢的是向量臂补不回来的标识符与跨语言关键词召回。3.0 仍远低于
    # 全局 statement timeout(30),超时时提问最多慢 2 秒。根治是给 chunks 补
    # (notebook_id, text) 复合 trgm 索引,那是另一件事。
    postgres_chunk_fts_timeout_seconds: float = Field(
        3.0,
        gt=0,
        le=10,
        validation_alias="POSTGRES_CHUNK_FTS_TIMEOUT_SECONDS",
    )
    # Only a supplementary KG lexical read with usable ANN candidates spends
    # this budget. Zero restores unbudgeted recall; the adapter never widens
    # a stricter caller/pool statement timeout.
    postgres_kg_lexical_timeout_seconds: float = Field(
        5.0,
        ge=0,
        le=30,
        validation_alias="POSTGRES_KG_LEXICAL_TIMEOUT_SECONDS",
    )
    postgres_lock_timeout_seconds: int = Field(
        5,
        validation_alias="POSTGRES_LOCK_TIMEOUT_SECONDS",
    )
    storage_dir: str = Field(".local/storage", validation_alias="SILICON_NOTEBOOK_STORAGE_DIR")
    # Notebook 分享拷贝阈值:超过任一阈值的库仅可只读共享(Phase 2),不可深拷贝。
    notebook_copy_max_bytes: int = Field(50 * 1024 * 1024, validation_alias="NOTEBOOK_COPY_MAX_BYTES")
    notebook_copy_max_rows: int = Field(5000, validation_alias="NOTEBOOK_COPY_MAX_ROWS")
    # 深拷贝纵深护栏:整本拷贝会把「所有」参与表(relations/embeddings/elements/knowhow…)
    # 的行一并读进内存做 id 重映射,而上面的 copyable 闸只界定 chunks+nodes——一个
    # 图/向量扇出远超其 chunk+node 数的源(极少节点、百万关系)会通过 copyable 闸却在
    # 此物化出数 GB。本上限对「快照全部表的总行数」封顶,超了在任何 fetchall 之前拒绝
    # (改只读共享),使深拷贝的峰值内存与病态扇出解耦(codex PR#353 r5 P2)。
    notebook_copy_max_snapshot_rows: int = Field(200_000, validation_alias="NOTEBOOK_COPY_MAX_SNAPSHOT_ROWS")
    notebook_copy_stale_seconds: int = Field(3600, validation_alias="NOTEBOOK_COPY_STALE_SECONDS")
    # 笔记本导入(.snbk)的 importing 哨兵心跳超时:导入进程每写一批刷新一次
    # updated_at(远短于本值),服务启动时把心跳停了这么久的哨兵交给删除作业收割
    # (sweep_stale_imports)。只收 sync_origin='' 的导入哨兵,跨环境同步的镜像
    # 永不在此列。下限 60s:比一批写入还短会把活着的导入当成崩溃。
    notebook_import_stale_seconds: int = Field(
        3600, ge=60, le=7 * 86400, validation_alias="NOTEBOOK_IMPORT_STALE_SECONDS")
    # 网页导出/导入(.snbk)的单文件上限(MB,1 MB = 1024 × 1024 字节):导入上传在
    # 流式落盘时按它 413,导出在提交时按笔记本原文件总量 413、写入时按导出文件大小
    # 中止。浏览器经 /system/config 取同一解析值;Next 反代的请求体上限取「来源上传
    # 包络」与「本值 + 1 MiB」中较大者(frontend/next-upload-limit.mjs)。上限 1024
    # 与 SOURCE_UPLOAD_MAX_MB 同:上传方向经 Next 反代时整段缓存在内存里。更大的
    # 笔记本走管理员命令行(scripts/cli.sh notebook export/import)。
    notebook_transfer_web_max_mb: int = Field(
        512, ge=1, le=1024, validation_alias="NOTEBOOK_TRANSFER_WEB_MAX_MB")
    # 网页导出/导入作业结束后保留多久(秒):导出文件在此期间可下载,之后作业记录、
    # 导出文件一并删除;启动时与每次读写作业时按它清理过期作业、残留的 .part 文件和
    # 没能交给作业的上传文件。下限 600s:比一次下载的往返还短会让刚完成的导出来不及取。
    notebook_transfer_ttl_seconds: int = Field(
        86400, ge=600, le=7 * 86400, validation_alias="NOTEBOOK_TRANSFER_TTL_SECONDS")
    ppt_allowed_group_name: str = Field("演示文稿权限组", validation_alias="PPT_ALLOWED_GROUP_NAME")
    ppt_engine_mode: Literal["auto", "harness", "legacy"] = Field("auto", validation_alias="PPT_ENGINE_MODE")
    ppt_harness_permission_mode: Literal["workspace-write", "danger-full-access"] = Field(
        "workspace-write", validation_alias="PPT_HARNESS_PERMISSION_MODE",
    )
    ppt_harness_timeout_seconds: float = Field(
        3600.0, gt=30.0, le=7200.0, validation_alias="PPT_HARNESS_TIMEOUT_SECONDS",
    )
    ppt_harness_base_timeout_seconds: float = Field(
        300.0, ge=0.0, le=3600.0, validation_alias="PPT_HARNESS_BASE_TIMEOUT_SECONDS",
    )
    ppt_harness_per_slide_timeout_seconds: float = Field(
        300.0, gt=0.0, le=1800.0, validation_alias="PPT_HARNESS_PER_SLIDE_TIMEOUT_SECONDS",
    )
    ppt_harness_idle_timeout_seconds: float = Field(
        300.0, gt=15.0, le=1800.0, validation_alias="PPT_HARNESS_IDLE_TIMEOUT_SECONDS",
    )
    ppt_harness_max_continuations: int = Field(
        3, ge=0, le=10, validation_alias="PPT_HARNESS_MAX_CONTINUATIONS",
    )
    ppt_harness_model: str = Field("", validation_alias="PPT_HARNESS_MODEL")
    ppt_master_skill_dir: str = Field(
        "/Users/huzhifeng/workspace/ref/ppt-master/skills/ppt-master",
        validation_alias="PPT_MASTER_SKILL_DIR",
    )
    ppt_master_python_bin: str = Field("", validation_alias="PPT_MASTER_PYTHON_BIN")
    ppt_master_cli_timeout_seconds: float = Field(
        180.0, gt=5.0, le=900.0, validation_alias="PPT_MASTER_CLI_TIMEOUT_SECONDS"
    )
    ppt_master_max_repair_rounds: int = Field(
        2, ge=0, le=5, validation_alias="PPT_MASTER_MAX_REPAIR_ROUNDS"
    )
    ppt_master_max_slides: int = Field(18, ge=3, le=30, validation_alias="PPT_MASTER_MAX_SLIDES")
    ppt_master_plan_max_tokens: int = Field(
        32768, ge=2048, le=131072, validation_alias="PPT_MASTER_PLAN_MAX_TOKENS"
    )
    ppt_master_svg_max_tokens: int = Field(
        32768, ge=2048, le=131072, validation_alias="PPT_MASTER_SVG_MAX_TOKENS"
    )
    # NoDecode 让 pydantic-settings 不把环境变量当 JSON 解析（否则逗号串会崩），
    # 改由下面的 split_cors_origins(mode="before") 处理逗号分隔；validation_alias
    # 才能真正读到 SILICON_NOTEBOOK_CORS_ORIGINS（v2 下 Field(validation_alias=...) 会被忽略）。
    cors_origins: Annotated[List[str], NoDecode] = Field(
        [
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:3001",
            "http://127.0.0.1:3001",
        ],
        validation_alias="SILICON_NOTEBOOK_CORS_ORIGINS",
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def split_cors_origins(cls, value):
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def validate_database_url(cls, value):
        if isinstance(value, _InvalidDatabaseUrl):
            raise ValueError(value.reason)
        return normalize_database_url(value)

    @field_validator("shadow_database_url", mode="before")
    @classmethod
    def validate_shadow_database_url(cls, value):
        if isinstance(value, _InvalidDatabaseUrl):
            raise ValueError(value.reason)
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return normalize_database_url(value)

    @model_validator(mode="after")
    def validate_scale_build_backoff_ceiling(self):
        """封顶必须 ≥ 起步(codex #627 R3 P2)。两个字段各自 ge=1 校验后仍可能组合出
        `max < base`——运行侧 `_scale_record_failure` 的 `min(..., max(base, cap))` 会把
        实际封顶静默抬到 base,与文档宣称的封顶语义相悖(如 base=600、max=60 实得 600s)。
        与其静默改语义,不如在启动期把矛盾配置响亮拒绝。"""
        if (
            self.scale_build_failure_backoff_max_seconds
            < self.scale_build_failure_backoff_seconds
        ):
            raise ValueError(
                "SCALE_BUILD_FAILURE_BACKOFF_MAX_SECONDS 必须 ≥ "
                "SCALE_BUILD_FAILURE_BACKOFF_SECONDS(封顶不能低于起步延迟)"
            )
        return self

    @model_validator(mode="after")
    def validate_chunk_fts_timeout_ceiling(self):
        if (
            self.postgres_chunk_fts_timeout_seconds
            > self.postgres_statement_timeout_seconds
        ):
            raise ValueError(
                "POSTGRES_CHUNK_FTS_TIMEOUT_SECONDS 不得大于 "
                "POSTGRES_STATEMENT_TIMEOUT_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def validate_notebook_delete_finalize_timeout_ceiling(self):
        """D-4 的三条硬约束之一（批 3·W1 PR-3 设计规格 §D-4）：完全同形沿用
        ``validate_chunk_fts_timeout_ceiling`` 的既有先例，同一族
        model_validator，不另起一套写法。

        0（默认，"不设置"）永远合法——绝不默认改动任何事务的超时。非零值必须
        满足 ``0 < 值 ≤ min(120, postgres_statement_timeout_seconds)``：120 是
        §T-3.2 时长估算模型的上限帽，超过说明估算模型本身错了，该回来改设计
        而不是继续调大这个数；不得大于池的 statement_timeout 是因为这个旋钮的
        语义是「比池更严」，设成比池还大是自相矛盾的配置（事务局部值大于会话
        值时真正生效的是谁取决于两者的先后顺序，是容易误读的陷阱）。"""
        value = self.notebook_delete_finalize_timeout_seconds
        if value == 0:
            return self
        ceiling = min(120, self.postgres_statement_timeout_seconds)
        if value > ceiling:
            raise ValueError(
                "NOTEBOOK_DELETE_FINALIZE_TIMEOUT_SECONDS 必须满足 "
                "0 < 值 ≤ min(120, POSTGRES_STATEMENT_TIMEOUT_SECONDS)"
                f"（当前上限 {ceiling}）"
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def sanitize_invalid_database_url_inputs(cls, values):
        if not isinstance(values, dict):
            return values
        prepared = dict(values)
        for key in (
            "DATABASE_URL",
            "database_url",
            "SHADOW_DATABASE_URL",
            "shadow_database_url",
        ):
            raw = prepared.get(key)
            if raw is None or ("SHADOW" in key.upper() and isinstance(raw, str) and not raw.strip()):
                continue
            try:
                prepared[key] = normalize_database_url(raw)
            except ValueError as exc:
                prepared[key] = _InvalidDatabaseUrl(
                    sanitize_database_url_for_error(raw),
                    str(exc),
                )
        return prepared

    @model_validator(mode="after")
    def _validate_runtime_dim(self) -> "Settings":
        """EMBED_RUNTIME_DIM 越界即硬错(呼应 PR#175 预检哲学:配置错误出声,
        不静默降级)。收口在 Settings 构造处 → 后端 create_app、离线 CLI
        (batch_ingest)、eval 三类入口一处全覆盖。"""
        if self.embed_runtime_dim < 0:
            raise ValueError(
                f"EMBED_RUNTIME_DIM={self.embed_runtime_dim} 非法(须 ≥0;0=关闭截断)")
        if self.embed_runtime_dim > 0 and self.embed_runtime_dim > self.embed_dim:
            raise ValueError(
                f"EMBED_RUNTIME_DIM={self.embed_runtime_dim} > EMBED_DIM={self.embed_dim} —— "
                f"运行时维不能超过存储/原生维。若想提高运行时维,先确认存量向量原生维;"
                f"绝对不要反过来改小 EMBED_DIM(存量按 EMBED_DIM 过滤,改小=全库向量被当异维残留丢光)")
        return self

    @model_validator(mode="after")
    def _validate_production_credentials(self) -> "Settings":
        if self.environment.strip().lower() in {"prod", "production"}:
            if not self.admin_password.strip() or self.admin_password == "admin":
                raise ValueError(
                    "production requires a non-default SILICON_NOTEBOOK_ADMIN_PASSWORD"
                )
        return self

    def validate_authentication_bootstrap(self) -> None:
        """Refuse a production seed of the default built-in admin password.

        Both database initializers call this before the password seed. The
        built-in admin stays a local account even under unified auth: switching
        the provider plugin off is the way back to it.
        """
        if self.environment.strip().lower() in {"prod", "production"}:
            if not self.admin_password.strip() or self.admin_password == "admin":
                raise ValueError("production requires a non-default SILICON_NOTEBOOK_ADMIN_PASSWORD")

    @field_validator("public_web_base_url")
    @classmethod
    def _validate_public_web_base_url(cls, value: str) -> str:
        from urllib.parse import urlsplit

        value = value.strip()
        if not value:
            return ""
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or "?" in value
            or "#" in value
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError("PUBLIC_WEB_BASE_URL must be an http(s) URL without credentials, query or fragment")
        return value.rstrip("/")

    @field_validator("auth_public_base_url", "auth_frontend_base_url")
    @classmethod
    def _validate_auth_base_url(cls, value: str) -> str:
        from urllib.parse import urlsplit

        if not value:
            return ""
        parsed = urlsplit(value)
        # Scheme policy (HTTPS unless loopback or the explicit intranet opt-in)
        # needs AUTH_ALLOW_INSECURE_HTTP, so it lives in the model validator below.
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or any(ord(char) <= 32 for char in value)
        ):
            raise ValueError("authentication base URL must be an HTTPS origin")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _require_https_auth_origins(self) -> "Settings":
        from urllib.parse import urlsplit

        if self.auth_allow_insecure_http:
            # The browser-proof cookie follows the public scheme; an http
            # frontend never receives a Secure one, so every login would fail.
            frontend = self.auth_frontend_base_url or self.auth_public_base_url
            if self.auth_public_base_url and urlsplit(frontend).scheme != urlsplit(self.auth_public_base_url).scheme:
                raise ValueError(
                    "AUTH_PUBLIC_BASE_URL and AUTH_FRONTEND_BASE_URL must use the same scheme"
                )
            return self
        for value in (self.auth_public_base_url, self.auth_frontend_base_url):
            parsed = urlsplit(value)
            if value and parsed.scheme != "https" and parsed.hostname not in {
                "localhost", "127.0.0.1", "::1"
            }:
                raise ValueError(
                    "authentication base URL must be an HTTPS origin "
                    "(set AUTH_ALLOW_INSECURE_HTTP=true for an http-only intranet)"
                )
        return self

    @model_validator(mode="after")
    def _resolve_core_bound_defaults(self) -> "Settings":
        """核绑定旋钮的按核数默认。仅在未显式设置(<=0 哨兵)时生效;显式值原样保留。
        封顶 32:HNSW 图构建争用 + rep 矩阵内存带宽,超 ~32 线程收益递减。"""
        if self.kg_cluster_ann_threads <= 0:
            self.kg_cluster_ann_threads = min(os.cpu_count() or 1, 32)
        return self

    @model_validator(mode="after")
    def _anchor_relative_paths_to_repo_root(self) -> "Settings":
        """storage_dir、diagnostics_dir 与 SQLite database_url 的相对路径统一锚定到仓库根。

        - 绝对路径（默认或 env 覆盖）原样保留，不重锚。
        - PostgreSQL URL 在这里仅接受、规范化和保留；正式 backend 仍由后续
          repository factory 选择，不能静默回落到 SQLite。
        - sqlite:/// 的拼写规则：`sqlite:///relative/path`（三斜杠+相对路径）
          与 `sqlite:////abs/path`（三斜杠分隔符 + 绝对路径本身以 / 开头，
          视觉上四个斜杠）；判断标准是把 `sqlite:///` 前缀去掉后剩余部分是否
          是绝对路径，而非数斜杠。
        """
        if self.storage_dir and not Path(self.storage_dir).is_absolute():
            self.storage_dir = str(_ROOT_DIR / self.storage_dir)

        diagnostics_dir = Path(self.diagnostics_dir.strip() or ".local/diagnostics")
        self.diagnostics_dir = str(
            diagnostics_dir if diagnostics_dir.is_absolute() else _ROOT_DIR / diagnostics_dir
        )

        if self.model_services_config and not Path(self.model_services_config).is_absolute():
            self.model_services_config = str(_ROOT_DIR / self.model_services_config)

        if self.extensions_config and not Path(self.extensions_config).is_absolute():
            self.extensions_config = str(_ROOT_DIR / self.extensions_config)

        if database_identity(self.database_url).scheme != "sqlite":
            return self

        prefix = "sqlite:///"
        raw_path = self.database_url[len(prefix):]
        if raw_path and not Path(raw_path).is_absolute():
            self.database_url = f"{prefix}{_ROOT_DIR / raw_path}"
        return self

    @property
    def mineru_enabled(self) -> bool:
        mode = (self.mineru_mode or "off").lower()
        if mode == "http":
            return bool(self.mineru_api_url)
        if mode == "cli":
            return True
        return False

    @property
    def source_upload_max_bytes(self) -> int:
        """Configured per-source upload cap in bytes (1 MB = 1024 × 1024 bytes)."""
        return self.source_upload_max_mb * 1024 * 1024

    @property
    def notebook_transfer_web_max_bytes(self) -> int:
        """The web export/import file cap in bytes (1 MB = 1024 × 1024 bytes)."""
        return self.notebook_transfer_web_max_mb * 1024 * 1024

    @property
    def mineru_cloud_enabled(self) -> bool:
        return bool(self.mineru_api_token)

    @property
    def sqlite_path(self) -> str:
        if database_identity(self.database_url).scheme == "sqlite":
            return database_identity(self.database_url).database
        raise ValueError("DATABASE_URL is not a SQLite URL")

    def __repr_args__(self):
        for name, value in super().__repr_args__():
            if name in {"database_url", "shadow_database_url"} and value:
                value = redact_database_url(value)
            yield name, value


@lru_cache
def get_settings() -> Settings:
    return Settings()
