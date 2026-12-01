import asyncio
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.errors import QueryCanceled

from app.api.auth_routes import auth_router
from app.api.sso_routes import sso_router
from app.api.auth_stream import AuthenticationStreamGuard
from app.api.agent_mcp_onboarding import (
    AGENT_MCP_ONBOARDING_PATH,
    agent_mcp_onboarding_router,
)
from app.api.debug_logs import router as debug_logs_router
from app.api.extension_routes import mount_extension_routers
from app.api.deps import (
    USER_MESSAGE_HEADER,
    get_current_user,
    mcp_memory_repository,
    model_provider_if_initialized,
    repository,
    shutdown_repository_if_initialized,
    stream_credential_is_valid,
)
from app.api.ask_routes import public_router as public_conversation_router
from app.api.knowhow_agent_routes import agent_router as knowhow_agent_router
from app.api.report_routes import public_router as public_report_router
from app.api.notebook_transfer_routes import download_router as notebook_transfer_download_router
from app.api.mcp_server import (
    create_memory_mcp,
    mcp_public_tools,
    validate_mcp_deployment,
)
from app.api.routes import router
from app.core import diagnostics_runtime as diagnostics
from app.core import readiness
from app.core.config import Settings, env_file_diagnosis, get_settings
from app.core.event_logging import EventLogger, new_id
from app.core.log_paths import loggable_path
from app.domain.indexing_pipeline import IndexingPipelineUnavailableError
from app.bootstrap import (
    application_extension_admin_projection,
    application_extension_runtime,
    application_extension_ui_projection,
    application_plugin_router_specs,
)
from app.services.model_provider import validate_process_local_scheduler_deployment
from app.services.pending_bus import pending_bus

logger = logging.getLogger("silicon_notebook.startup")

# The one thing a non-binding model-configuration failure is allowed to say.
# Fixed text on purpose: the loader's own messages can carry the configured
# absolute path, a service id, an api_key_env name or a fragment of the file,
# and this string goes to BOTH the log and stderr (which prod.sh/backend.sh
# append to the backend log).  Which line is wrong is read from the file.
_MODEL_CONFIG_INVALID = "模型服务配置无效（MODEL_SERVICES_CONFIG 指向的文件解析失败）"

# Routes reachable BEFORE warm-up finishes (everything else 503s until ready):
# the anonymous liveness/readiness probes + API docs. CORS preflight (OPTIONS)
# is always allowed so the browser can even learn about the 503.
_READINESS_OPEN_PATHS = frozenset(
    {
        "/",
        "/api/ready",
        AGENT_MCP_ONBOARDING_PATH,
        "/docs",
        "/redoc",
        "/openapi.json",
        "/favicon.ico",
    }
)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Run migration + cache warm-up OFF the event loop (daemon thread) so uvicorn
    # binds and serves /api/ready immediately; the readiness gate keeps app routes
    # at 503 until run_startup() flips readiness. See app/services/startup_warmup.
    from app.services.startup_warmup import (
        LIFESPAN_PASSTHROUGH,
        LifecycleAlreadyActiveError,
        begin_lifecycle_or_passthrough,
        close_repository,
        run_startup,
    )

    # Classify this lifespan atomically under the ONE lifecycle lock (see
    # begin_lifecycle_or_passthrough). Reserve ownership before resetting
    # readiness or touching the composition factory; an overlapping lifespan
    # fails before yield so it cannot become an unowned server context that
    # outlives the actual repository owner. Tests may mark readiness ready
    # up-front and drive a preconstructed repository — that context passes
    # through and must not reset/replace the fixture-owned state.
    #
    # This MUST be one decision, not readiness.is_ready() composed with
    # is_lifecycle_active(): those took two separate locks, so the ready/owner
    # verdict could straddle two moments (TOCTOU) — a pass-through entered after
    # readiness stopped, or another lifecycle reserved before the yield and this
    # branch's shutdown then closed the winner's cached repository.
    decision = begin_lifecycle_or_passthrough()
    if decision is None:
        raise LifecycleAlreadyActiveError(
            "cannot enter ASGI lifespan while the repository lifecycle is active"
        )
    if decision is LIFESPAN_PASSTHROUGH:
        try:
            yield
        finally:
            shutdown_repository_if_initialized()
        return

    lease = decision
    started = {"repository": None}

    def _start() -> None:
        started["repository"] = run_startup(lease)

    startup_thread = threading.Thread(
        target=_start, name="startup-warmup", daemon=True
    )
    startup_thread.start()
    try:
        yield
    finally:
        # Do not close a PostgreSQL pool while the migration/warmup thread may
        # still be borrowing it. Production shutdown is rare and correctness
        # is more important than a short shutdown timeout.
        await asyncio.to_thread(startup_thread.join)
        close_repository(lease, started["repository"])


def _diagnostic_concurrency_snapshot(*, models=None) -> dict:
    from app.services.kg import scheduler

    result = {"kg": scheduler.stats()}
    if models is None:
        models = model_provider_if_initialized()
        if models is None:
            return result
    registry = getattr(models, "registry", None)
    if registry is None:
        return result

    # runtime.json 保持有界、无凭据的类别级视图；按物理服务的
    # 调度细节和故障定位由管理员模型服务状态接口提供。
    groups: dict[str, dict[str, int]] = {}
    group_for_kind = {"chat": "llm", "embedding": "embedding", "rerank": "rerank"}
    for service in registry.services():
        group = group_for_kind.get(service.kind)
        if group is None:
            continue
        snapshot = models.scheduler_snapshot(service.id)
        aggregate = groups.setdefault(
            group, {"active": 0, "maximum": 0, "waiting": 0}
        )
        aggregate["active"] += snapshot.active
        aggregate["maximum"] += snapshot.maximum
        aggregate["waiting"] += snapshot.queued
    result.update(groups)
    return result


def _env_file_preflight() -> None:
    """缺 .env 时提前出声,不让整站静默跑在默认空配置上(embed/LLM 未配置 →
    chunk 检索静默落进全库暴力路径,大库表现为半小时级「思考中」假死)。

    - 缺 .env 且根目录有改名残骸(如 .env.local)→ 硬报错并点名(Next.js 启动
      打印的「Environments: .env.local」只代表前端自己读到了,后端只读 .env);
      纯环境变量部署可设 ALLOW_NO_ENV_FILE=1 显式跳过(降级必须 opt-in)。
    - 单纯缺失(全新 checkout / 容器注入环境变量)→ 仅告警,可启动。"""
    env_path, exists, lookalikes = env_file_diagnosis()
    if exists:
        return
    if lookalikes and os.environ.get("ALLOW_NO_ENV_FILE") != "1":
        raise RuntimeError(
            f"缺 {env_path},但发现疑似改名残骸: {', '.join(lookalikes)} — "
            f"后端只读仓库根 .env(Next.js 的「Environments: .env.local」只代表前端)。"
            f"请改回,例如: mv {env_path.parent / lookalikes[0]} {env_path};"
            f"若确要仅用系统环境变量启动,设 ALLOW_NO_ENV_FILE=1。")
    logger.warning(
        "缺 %s — 仅用系统环境变量+默认值启动(模型未配置时检索/问答会退化);"
        "参照 .env.example 创建,或忽略本警告(容器纯环境变量部署)。", env_path)


def _document_read_band_preflight(settings: Settings) -> None:
    """`read_document` 的号段(k7001 起,每次读取占一个元素池宽)必须整体落在论文
    卡片段(k9001+)之下;``REASONING_MAX_DOCUMENT_READS × DOCUMENT_OVERVIEW_MAX_ELEMENTS``
    超过 2000 时检索侧会把这个动作整体关掉(``document_read_active``)。那是配置
    错误、不是运行期状态,所以在启动时说一次,不靠运行期的静默缺席去猜。"""
    from app.services.paper_card_answer import (
        DOCUMENT_READ_BAND_WIDTH,
        document_read_band_overflow,
    )

    reads = int(settings.reasoning_max_document_reads)
    elements = int(settings.document_overview_max_elements)
    if document_read_band_overflow(reads, elements):
        logger.warning(
            "REASONING_MAX_DOCUMENT_READS × DOCUMENT_OVERVIEW_MAX_ELEMENTS = %d × %d "
            "超过 %d:read_document 的号段会越进论文卡片段,该动作本次部署不提供;"
            "请调小其中一个。", reads, elements, DOCUMENT_READ_BAND_WIDTH)


def _model_bindings_preflight(settings: Settings) -> None:
    """启动期硬校验 MODEL_SERVICES_CONFIG 的绑定表,缺/多都拒绝启动。

    用户裁决:「不配模型会静默降级,影响最终用户的使用。应该在服务启动的时候
    check 模型配置文件,如果有没有配置的,则直接失败并报错。」

    为什么在这里而不是等仓库构造时抛:`run_startup` 把任何异常都收进 readiness,
    进程照样活着、对外 503,日志里只剩一句被脱敏成「database initialization
    failed」的 ValueError——运维既拿不到原因也拿不到非零退出码。放在 create_app
    里,同一条 `SystemModelServiceRegistry.load` 先跑一遍:进程以非零码退出,同时
    留下一行可读的原因。

    **逃逸启动的异常本身就是日志**:`scripts/prod.sh` 与 `scripts/backend.sh` 都把
    uvicorn 的 stderr 追加进后端日志文件,所以一条 traceback 等于把异常文本写进了
    日志——而 `ModelBindingGapError` 的消息刻意带着 MODEL_SERVICES_CONFIG 的绝对
    路径和文件里原样的陈旧 id(键名可以含换行,足以在日志里伪造出一整行)。因此这里
    不重抛它,而是 `raise SystemExit(exc.loggable()) from None`:退出码仍是 1,
    stderr 只有脱敏后的那一行,没有 traceback、没有异常链,与写进 logger 的那行
    同一口径(AGENTS.md:private paths、exception text 不进日志)。

    异常对象本身仍然带路径——`load()` 的其它调用方(eval CLI、热重载)需要它,
    热重载那侧已经改用 `loggable()` 记日志。只是**不让它从 main 逃出去**。

    其余模型配置错误(密钥缺失、TOML 语法错、服务字段非法)走同样的形状:一行固定
    文案 + `SystemExit`。文案是**固定**的,因为那些异常可能带路径、服务 id、
    api_key_env 名甚至文件片段,一个字都不能进 stderr;具体是哪一条,运维照着
    MODEL_SERVICES_CONFIG 去看文件。一份解析不了的模型配置本来也不该把服务拉起来
    再对外 503。

    作用范围要留意:`app = create_app()` 是模块级的(这正是 `uvicorn
    app.main:app` 必定触发预检的原因),所以任何 `import app.main` 都会跑这个
    预检,包括测试收集期。本机直接跑 `pytest` 且 `.env` 指向一份不完整的
    `model-services.toml` 时,失败会出现在 collection 期并报 model-bindings;
    `scripts/check*.sh` 已经 export 空的 MODEL_SERVICES_CONFIG,不受影响。
    """
    from app.services.model_registry import (
        ModelBindingGapError,
        ModelCapacityConfigurationError,
        SystemModelServiceRegistry,
    )

    try:
        SystemModelServiceRegistry.load(settings)
    except ModelBindingGapError as exc:
        message = exc.loggable()
        logger.error("%s", message)
        raise SystemExit(message) from None
    except ModelCapacityConfigurationError as exc:
        message = str(exc)
        logger.error("%s", message)
        raise SystemExit(message) from None
    except ValueError:
        # 固定文案:loader 的其它 ValueError 可能带路径、服务 id、api_key_env
        # 名甚至文件片段,一律不进日志、也一律不进 stderr。
        logger.error(_MODEL_CONFIG_INVALID)
        raise SystemExit(_MODEL_CONFIG_INVALID) from None


def create_app() -> FastAPI:
    from app.core.auth_logging import install_authentication_access_filter

    install_authentication_access_filter()
    validate_process_local_scheduler_deployment()
    _env_file_preflight()
    settings = get_settings()
    _model_bindings_preflight(settings)
    _document_read_band_preflight(settings)

    bind_host = os.environ.get("BACKEND_HOST", os.environ.get("HOST", "127.0.0.1"))
    mcp_public_url = os.environ.get(
        "MCP_PUBLIC_URL", f"http://{bind_host}:8000/mcp"
    )
    # Product default: DO NOT require HTTPS for MCP. This is an intranet-friendly
    # default — remote plain HTTP is allowed and Host/Origin (DNS-rebinding)
    # checks are relaxed — accompanied by a loud startup warning. Set
    # MCP_REQUIRE_HTTPS=1 on any public deployment to restore the fail-closed
    # guard (HTTPS enforced + Host/Origin validated).
    require_https = os.environ.get("MCP_REQUIRE_HTTPS", "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    validate_mcp_deployment(bind_host, mcp_public_url, require_https=require_https)
    extension_runtime = application_extension_runtime()
    mcp_server, mcp_app = create_memory_mcp(
        mcp_memory_repository,
        allowed_origins=settings.cors_origins,
        public_url=mcp_public_url,
        require_https=require_https,
    )
    public_agent_tools = mcp_public_tools(mcp_server)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Mounted Starlette applications do not have their lifespan entered by
        # FastAPI automatically.  Explicit composition is required by the MCP
        # SDK's stateful Streamable HTTP session manager.  Compose that manager
        # with the repository migration/cache warm-up readiness lifecycle.
        inner = mcp_server.streamable_http_app()
        async with inner.router.lifespan_context(inner):
            with diagnostics.activate_runtime(
                Path(settings.diagnostics_dir),
                readiness_provider=readiness.snapshot,
                concurrency_provider=_diagnostic_concurrency_snapshot,
            ):
                async with _lifespan(_app):
                    yield

    # 日志归档：启动时后台扫一遍「非今天」的天文件并 gzip，best-effort、不阻塞启动。
    from app.core.event_logging import archive_stale_days, _archive_pool
    try:
        _archive_pool.submit(archive_stale_days, settings)
    except Exception:  # pragma: no cover - 归档接线绝不阻断启动
        logger.warning("log archive sweep 提交失败（不影响启动）", exc_info=False)

    # 启动路径日志：一眼可查 DB/storage/日志目录实际解析到哪里（uvicorn 控制台
    # 可见），根治「CLI 建索引 vs 服务启动」CWD 不一致导致数据分裂却无从察觉
    # 的问题。storage_dir/database_url 经 config.py 的 model_validator 锚定到
    # 仓库根后此处一定是绝对路径；event_log_dir 独立锚定（event_logging._ROOT_DIR）。
    from app.core.database_url import database_status

    database = database_status(settings.database_url)
    storage_dir = settings.storage_dir
    log_dir = settings.event_log_dir
    if not Path(log_dir).is_absolute():
        from app.core.event_logging import _ROOT_DIR as _LOG_ROOT_DIR
        log_dir = str(_LOG_ROOT_DIR / log_dir)
    logger.info("paths: %s storage=%s log_dir=%s", database, storage_dir, log_dir)

    # 启动 autotune 报告：一眼可查本次进程实际解析到的核绑定旋钮值（KG_CLUSTER_ANN_THREADS
    # 未显式设时按 min(cpu,32) 自动推导；回填进程池默认值同理）。模型服务容量
    # 由 MODEL_SERVICES_CONFIG 的 max_concurrency 管理，不随本机核数缩放。
    from app.services.batch_ingest import _BACKFILL_DEFAULT_WORKERS
    logger.info(
        "autotune: kg_cluster_ann_threads=%d backfill_default_workers=%d "
        "(模型服务 max_concurrency 与本机核数无关,不自动缩放)",
        settings.kg_cluster_ann_threads, _BACKFILL_DEFAULT_WORKERS,
    )

    app = FastAPI(
        title="silicon-notebook API",
        version="0.1.0",
        description="Local beta API for semiconductor knowhow notebooks.",
        lifespan=lifespan,
    )
    app.state.extension_registry = extension_runtime.registry
    # API routes receive only this sanitized projection seam, never the registry
    # or SDK topology as a service locator.
    app.state.extension_ui_projection = application_extension_ui_projection(
        extension_runtime
    )
    # Admin-only sanitized view of the loaded extension topology
    # (GET /admin/extensions). Same seam discipline as the UI projection above:
    # the route never touches the registry or SDK topology directly.
    app.state.extension_admin_projection = application_extension_admin_projection(
        extension_runtime
    )

    @app.exception_handler(IndexingPipelineUnavailableError)
    async def indexing_pipeline_unavailable_handler(
        _request: Request, _exc: IndexingPipelineUnavailableError
    ) -> JSONResponse:
        # The selected id and loader failure are intentionally not projected.
        return JSONResponse(
            status_code=409,
            content={
                "detail": "所选索引管线当前不可用；旧索引仍可读取。请切回内建管线后重试。"
            },
            headers={USER_MESSAGE_HEADER: "1"},
        )

    request_log = EventLogger(settings, channel="requests")

    @app.exception_handler(QueryCanceled)
    async def query_canceled_handler(
        request: Request, _exc: QueryCanceled
    ) -> JSONResponse:
        # T-W4-4: a PostgreSQL statement-timeout cancellation that reaches this
        # top-level handler previously fell through to a bare, unobservable
        # 500. The existing savepoint-bounded probes (e.g. knowledge_store.py's
        # chunk lexical-recall budget) catch and convert their own
        # QueryCanceled into a domain-specific exception before it ever
        # propagates this far, so this handler never sees those. No 4xx
        # semantics apply here (this is not a client error, and 408/413 are
        # not this error's real meaning), so this stays a 503 with a
        # machine-readable `code` — the frontend already generalizes every
        # 5xx into one "service unavailable" copy (deliberate anti-spoofing
        # design in frontend/app/errors.ts), so no Chinese user copy is
        # minted here and X-User-Message is deliberately not set.
        # Rollback is deliberately NOT done here: the connection pool's
        # return-to-pool path already does ROLLBACK + RESET + an IDLE
        # verification before a connection is reused (PostgresDatabase), so a
        # handler-level rollback would be redundant, not a safety net for a
        # "poisoned" connection.
        # Boundary (T4 质量评 P2-1): once a StreamingResponse has sent its
        # response-start frame, Starlette refuses handled exceptions
        # ("response already started") and this handler is unreachable — that
        # leg is accounted for by ``_QueryTimeoutStreamObserver`` below
        # instead, so the ``query_timeout`` event is emitted on both legs.
        event: dict[str, object] = {
            "kind": "query_timeout",
            # Same ``id`` as the paired ``kind=http`` row (set by
            # ``log_requests`` before dispatch) so the two lines correlate.
            "id": getattr(request.state, "request_id", ""),
            "method": request.method,
            "path": loggable_path(request.url.path),
        }
        # Only the dominant `{notebook_id}` path-param spelling is read here —
        # "拿不到不硬凑": guessing at other id spellings (`{id}`, `{nb}`, ...)
        # risks attributing the event to the wrong resource, which is worse
        # than omitting the dimension.
        notebook_id = request.path_params.get("notebook_id")
        if notebook_id:
            event["notebook_id"] = notebook_id
        request_log.emit(event)
        # The detail wording does not assert the cause: psycopg raises
        # QueryCanceled (SQLSTATE 57014) for statement_timeout AND for
        # administrative cancels (pg_cancel_backend) alike.
        return JSONResponse(
            status_code=503,
            content={
                "detail": "query cancelled by the database "
                          "(statement timeout or administrative cancel)",
                "code": "query_timeout",
            },
        )

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        request_id = new_id("req")
        # Exposed on request.state so the QueryCanceled handler above can
        # stamp the same id onto its ``query_timeout`` event (correlation
        # with this middleware's ``kind=http`` row).
        request.state.request_id = request_id
        start = time.perf_counter()
        client = request.client.host if request.client else ""
        with diagnostics.request_scope(
            request_id, request.method, request.url.path
        ):
            try:
                with diagnostics.diagnostic_phase("http.dispatch"):
                    response = await call_next(request)
            except Exception as exc:
                latency_ms = round((time.perf_counter() - start) * 1000)
                request_log.emit(
                    {
                        "id": request_id,
                        "kind": "http",
                        "method": request.method,
                        "path": loggable_path(request.url.path),
                        "status": "error",
                        "latency_ms": latency_ms,
                        "client": client,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                raise
            latency_ms = round((time.perf_counter() - start) * 1000)
            slow = latency_ms >= settings.slow_request_ms
            status = "slow" if slow else (
                "ok" if response.status_code < 500 else "error"
            )
            request_log.emit(
                {
                    "id": request_id,
                    "kind": "http",
                    "method": request.method,
                    "path": loggable_path(request.url.path),
                    "status_code": response.status_code,
                    "status": status,
                    "latency_ms": latency_ms,
                    "client": client,
                }
            )
            response.headers["X-Request-Id"] = request_id
            return response

    @app.middleware("http")
    async def readiness_gate(request: Request, call_next):
        # Until startup warm-up finishes, every app route (incl. login) returns
        # 503 so the frontend shows a "服务启动中" screen instead of hanging on a
        # cold path — and no request constructs the repo mid-migration. Fast path
        # once ready (the overwhelmingly common case) is a single flag read.
        if (
            readiness.is_ready()
            or request.method == "OPTIONS"          # CORS preflight
            or request.url.path in _READINESS_OPEN_PATHS
        ):
            return await call_next(request)
        snap = readiness.snapshot()
        return JSONResponse(
            status_code=503,
            content={
                "detail": "service starting",
                "ready": False,
                "phase": snap["phase"],
                "progress": snap.get("detail", ""),
                "warmed_notebooks": snap.get("warmed_notebooks", 0),
                "total_notebooks": snap.get("total_notebooks", 0),
                "error": snap.get("error"),
            },
            headers={"Retry-After": "2"},
        )

    class _QueryTimeoutStreamObserver:
        """T-W4-4 streaming leg, pure-ASGI on purpose: once a streaming
        response has sent its start frame, Starlette refuses handled
        exceptions ("response already started" → re-raised as RuntimeError
        with the original QueryCanceled as ``__cause__``), and the
        exception funnels through BaseHTTPMiddleware's app_exc re-raise at
        body-consumption time — OUTSIDE both the QueryCanceled exception
        handler and ``log_requests``'s except branch. Only a raw ASGI layer
        outside the BaseHTTPMiddleware stack still sees it, so the
        ``query_timeout`` accounting for this leg lives here. The
        non-streaming leg never raises this far (the handler returns a 503
        response), so the two emits are disjoint. No notebook dimension:
        path params are not resolved at this layer — 拿不到不硬凑. The
        request id set by ``log_requests`` is read back off the shared
        scope state for correlation with that middleware's ``kind=http``
        row (which, for this leg, recorded the already-sent status).
        """

        def __init__(self, inner) -> None:
            self.inner = inner

        async def __call__(self, scope, receive, send) -> None:
            if scope["type"] != "http":
                await self.inner(scope, receive, send)
                return
            try:
                await self.inner(scope, receive, send)
            except Exception as exc:
                cancelled = (
                    exc if isinstance(exc, QueryCanceled) else exc.__cause__
                )
                if isinstance(cancelled, QueryCanceled):
                    request_log.emit(
                        {
                            "id": scope.get("state", {}).get(
                                "request_id", ""
                            ),
                            "kind": "query_timeout",
                            "method": scope.get("method", ""),
                            "path": loggable_path(scope.get("path", "")),
                            "streaming": True,
                        }
                    )
                raise

    # Registered AFTER the @app.middleware("http") decorators above so it
    # wraps them (last added = outermost).
    app.add_middleware(_QueryTimeoutStreamObserver)
    app.add_middleware(AuthenticationStreamGuard, is_valid=stream_credential_is_valid)
    from app.api.collab_pulse_middleware import CollabPulseMiddleware
    app.add_middleware(CollabPulseMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # X-User-Message 是错误层的信任标记（见 api/deps.py 的 user_error）：
        # 不 expose 的话跨源部署时 JS 根本读不到它，后端所有中文用户文案都会被
        # 前端当成「没标记」而压平成通用文案。同源开发和单测都察觉不到这个坑，
        # 故在此显式登记（test_user_error.py 有守卫）。
        # Content-Disposition 同理：下载（如记忆导出）的文件名在这个头里，跨源部署
        # 时不 expose，前端只能退回一个猜出来的文件名（test_memory_exit_routes.py 守卫）。
        expose_headers=["X-Request-Id", USER_MESSAGE_HEADER, "Content-Disposition"],
    )

    @app.get("/")
    def root() -> dict:
        return {
            "service": "silicon-notebook",
            "status": "ok",
            "docs": "/docs",
            "api": "/api",
        }

    @app.get("/api/ready")
    def ready() -> dict:
        """Anonymous readiness probe the frontend polls before showing the app.
        Reports migration / warm-up progress; ``{"ready": true}`` once fully
        warm. Never constructs the repository (reads the process readiness flag),
        so it answers instantly even while migration is still running."""
        return readiness.snapshot()

    app.include_router(auth_router, prefix="/api")  # 公开：注册/登录/登出
    app.include_router(sso_router, prefix="/api")  # Fixed core routes check their own purpose/session.
    # 机器可读的接入说明不含 token，也不要求先有浏览器 session。用户把这条
    # URL 与另行签发的一次性明文 token 一起交给 Agent，Agent 才能在尚未接通
    # MCP 的前提下先读取配置步骤。MCP_PUBLIC_URL 是说明里唯一的服务地址真源。
    app.include_router(
        agent_mcp_onboarding_router(
            mcp_public_url, public_agent_tools, require_https=require_https
        ),
        prefix="/api",
    )
    # 网页导出的一次性票据下载:浏览器带着票据直接导航过去,没有 session,所以同样
    # 不能挂在下面那个带 router 级 get_current_user 的主 router 上;票据即全部授权
    # (app.services.notebook_transfer.jobs)。挂在主 router **之前**:主 router 的
    # `/notebook-transfers/{job_id}` 会先把 `download` 当成作业 id 匹配走。
    app.include_router(notebook_transfer_download_router, prefix="/api")
    app.include_router(
        router, prefix="/api", dependencies=[Depends(get_current_user)]
    )  # 其余全部需登录（router 级依赖：零逐路由遗漏）
    # 公开分享的深度报告：唯一不需要 session 的读取，所以不能挂在上面那个带
    # router 级 get_current_user 的 router 上。token 本身就是全部授权。
    app.include_router(public_report_router, prefix="/api")
    # 公开分享的问答会话:同理,唯一不需要 session 的会话读取,token 即全部授权,
    # 不能挂在带 router 级 get_current_user 的主 router 上(T3)。
    app.include_router(public_conversation_router, prefix="/api")
    app.include_router(debug_logs_router, prefix="/api")
    # Knowhow-tables agent surface (PR-2+3 Task 10): session OR Agent Bearer
    # token, NOT the blanket get_current_user router dependency above — an
    # Agent token is not a valid session token, so it must never reach that
    # guard first. Every route resolves its own auth (app.api.deps.
    # require_user_or_agent / user_or_agent_scope).
    app.include_router(knowhow_agent_router, prefix="/api")
    # 部署插件的 HTTP 面(X4):**唯一**的挂载点。零部署插件时 specs 为空、
    # mount_extension_routers 立即返回,一条路由都不注册——所以冻结的 api_contract
    # 对默认部署仍逐字成立。每个 router 都挂在 `/api/extensions/{plugin_id}` 下,
    # 并带 router 级 `Depends(get_current_user)`:插件面没有任何匿名路由,
    # 与上面那条公开分享 router 的例外刻意不同。
    mount_extension_routers(app, application_plugin_router_specs(extension_runtime))
    app.mount("/mcp", mcp_app, name="memory-mcp")

    # 待确认中心事件总线：注入 recompute，供后台 job（mark_dirty）与流式端点
    # 复用同一份快照计算口径（app.api.system_routes 里初始 snapshot 直接调
    # repository().pending_actions，不走这个私有 _recompute）。
    pending_bus.set_recompute(lambda uid: repository().pending_actions(uid))

    return app


app = create_app()
