# scripts/ 使用说明

仓库运维 / 开发 / 评测脚本。**除非特别说明,都在仓库根目录运行**,Python 用装好
`backend/requirements.txt`(带哈希的运行依赖锁;跑测试再加 `backend/requirements-dev.txt`)依赖的解释器(激活对应环境,或用 `PYTHON_BIN=...` 覆盖脚本默认)。

## 离线包原地升级

`bash scripts/pack.sh` 生成的包包含 `upgrade.sh`。停止原部署及其它写入者，备份数据库、
存储和配置后，将新包解压到原目录之外，从新包目录运行
`./upgrade.sh --target /原安装目录`，然后回原目录启动并验证。升级保留原配置与数据路径，
先用完整 wheelhouse 准备独立环境；失败不联网回退。中断后保持停服，用同一命令加
`--recover` 恢复程序和环境再重试。首次安装可用 `OFFLINE=1 ./install.sh`。
发行目录替换清单、备份和数据库回退边界见 [包内说明](../packaging/DEPLOY.md#已有安装原地升级)。

## 符号级代码导航

先查看符号目录，再读取相关的完整符号；需要扩展到调用方时，明确指定检索目录。
支持 Python、TypeScript 和 TSX，源码按需解析，不导入目标模块、不执行应用代码，
也不写入持久索引。Python 使用项目解释器（可设置 `PYTHON_BIN`）；TypeScript/TSX
使用 PATH 中的 Node.js 和 `frontend/node_modules` 中现有的 TypeScript 编译器。

```bash
# 大纲纯逻辑的符号目录：
bash scripts/code_context.sh outline backend/app/services/reasoning_outline.py
# 一个函数的完整源码、语法引用的 import 和本地依赖候选：
bash scripts/code_context.sh symbol backend/app/services/reasoning_outline.py parse_outline_sections
# 嵌套函数使用完整限定名；同名短名称有歧义时会报错：
bash scripts/code_context.sh symbol frontend/app/use-source-intake.ts useSourceIntake.confirmUploadInner
# 回答引用卡的真实实现（core 只负责阶段编排与提交）：
bash scripts/code_context.sh symbol backend/app/services/response_drafting.py DefaultResponseDraftStage._draft_citation_cards
# 引用搜索必须显式限定范围；可重复 --root：
bash scripts/code_context.sh references backend/app/services/reasoning_outline.py OutlineSection \
  --root backend/app/services --root backend/tests
```

`outline` 输出限定名称、种类及诊断用的行范围，不展开函数体；`symbol` 输出所选
声明的完整源码，不静默截断。导入和依赖是语法候选，仍需按作用域核对。大纲类型与
函数的实现已在 `reasoning_outline.py`，旧 `reasoning_retrieval.py` 导入路径保持兼容。

`references` 分别列出可通过显式 import/别名和词法访问确认的引用，以及文本候选。
文本候选可能是定义、注释、字符串或未解析的接收者，输出仅给位置，不展开整行正文。
这不是完整调用图：动态分派、实例类型推断、反射与间接重导出不能据此判定不存在引用。
TypeScript 仅解析相对模块路径；路径别名、星号导入及复杂闭包/推导式等未覆盖形态
仍需用定向搜索核对。普通常量不属于本轮声明索引，按文本搜索定位。
默认排除依赖、构建输出、`.git`、`.local` 及符号链接；没有默认的全仓扫描。
缺少符号、歧义、语法错误、缺失依赖或不可读输入会以非零退出码报错，不能当作空结果。

职责与测试入口见[架构导航](../architecture.md#代码导航入口)，导航工具本身的验证在
`backend/tests/test_code_context.py` 与 `frontend/tests/unit/code-context.test.mjs`；启动真实
CLI 子进程的用例属于 `process_contract`，其余解析测试留在普通验证通道。

## Agent 验证摘要

```bash
# 同一个完整 G1 门，仅减少控制台输出：
PYTHON_BIN=/opt/homebrew/Caskroom/miniconda/base/bin/python bash scripts/check.sh --summary
# 编辑期间只跑指定 lane；不能代替完整 G1：
bash scripts/check.sh --summary --lane contracts --lane frontend
```

不加 `--summary` 时保留原有详细输出。摘要显示每个 lane 的实际退出码、耗时、
测试运行器报告的计数（无法识别时明确标为 `unavailable`）及完整日志路径；不同
运行器或多次测试的计数分别展示，不猜测一个合计数。失败显示最后 80 行、最多
16,000 字符的摘录，完整诊断以日志为准。lane 失败时整个门失败，中断仍以 130/143
退出并清理后代进程；摘要生成失败也会报错并给出原始日志目录。

`--summary` 的原始日志、退出码和耗时文件保留在 gitignored 的
`.local/check-logs/run.XXXXXX/` 唯一目录中，包括失败和中断的运行；诊断时按摘要给出的
路径读取，需要保留证据时保留该目录，不再需要后手动清理。PR 评审原始输出的留存
要求仍由[开发流程](../docs/development_zh.md#pr-评审与合入)负责。

## 协作脉搏本机压测（T10，无模型）

```bash
# 默认仅输出 prepared 方案，不导入应用或配置、不连接数据库：
python scripts/bench_collab_pulse.py
python scripts/bench_collab_pulse.py --help
# 后端脉搏端点接线完成后，经本机 heavy-gate 全局锁串行执行：
python scripts/bench_collab_pulse.py --execute --repo /path/to/final-checkout --output /tmp/collab-pulse-receipt.json
```

`--execute` 仅在 localhost 上为当前系统用户创建独有随机临时 PostgreSQL 库，安装
`pg_trgm` / `btree_gin`，使用干净的 Settings 和临时存储；退出时关闭池并删除该库。
不接受现有数据库 URL，不绑定 HTTP 端口，不调用模型，拦截并计数任何外部 HTTP 尝试。
需要本机 `createdb` / `dropdb` 和后端依赖。请勿与门禁、build 或其它重负载并行。

默认 300 个独立合成账号/会话打开同一本群组库，首次到达均匀分散在一个默认间隔内，
随后按真实脉搏响应的 `next_interval_s` 继续。间隔来自 Settings（默认 15 秒，约
20 次/秒），默认测 3 个间隔；同机真实详情与列表 GET 交替，先测相同持续时间的 baseline，
再随负载测量，分别报告两条读接口的差分。
公共库和 everyone 库各 300 个只读标签页完全依据真实详情响应的 `collab_pulse`
启动，验收实际零脉搏；两个库的 owner / 编辑者仍实际发请求。`--tabs`、`--cycles`
与 `--read-rate` 是压测协议参数，不是生产上限。完整默认运行约 2–3 分钟。

JSON 包括被测 HEAD、配置、场景实际请求数、请求延迟与读接口分位差、真实池 checkout
等待 p99、调度迟到、返回间隔、非计时 SQL 预算探针、HTTP 尝试数和清理状态。
SQL 探针只保存语句摘要，不保存参数或原始 SQL；新鲜会话的业务预算是鉴权 2 条、
读权档位 1 条，额外业务 SQL 为零。池健康检查在真实 checkout 回调边界单独归为
`pool_check`，客户端状态恢复单列 `client_reset`；`driver_sql_counts` 保留全部计数，
不按 SQL 文本忽略查询。池 checkout 计时包含健康检查与可能的建连成本，不能解释成纯服务器锁等待。
prepared / 单元测试通过不表示完成实测；只有 `status=measured` 且 `pg_cleanup=true`、
`external_http_attempts=0` 的实际收据才是测量结果。脚本不自动重试或按阈值判绿。

## 统一 CLI 入口

推荐从统一目录选择命令，不再为日常操作手动拼 `PYTHONPATH=backend`：

```bash
bash scripts/cli.sh --help
bash scripts/cli.sh batch --help
bash scripts/cli.sh batch ingest --input-dir ./papers --notebook-name "资料库"
bash scripts/cli.sh scale inspect --notebook nb-xxx
bash scripts/cli.sh diag incident
bash scripts/cli.sh extensions check
bash scripts/cli.sh extensions services status
# npm 等价入口（npm 自身按项目根运行）：
npm run cli -- batch ingest --input-dir ./papers --notebook-name "资料库"
```

| 命令组 | 收拢的现有功能 |
| --- | --- |
| `batch`（兼容名 `batch-ingest`） | 原 `batch_ingest.py` 的所有阶段和参数 |
| `scale` | 原 `build_scale_index.py` 的 inspect/build/export/import |
| `kg` | 原 `app.scripts` 中的 build/recluster/reembed/backfill-relations；rewrite-descriptions（换描述模型或提示词后按库重写概念描述，可与服务同时运行） |
| `maintain` | chunks、kg-embeddings、reextract、denoise、knowhow、promotion-targets、delete-leftovers、global-attribution、navigation、selected-source |
| `database` | migrate（把库迁到本构建的 schema：只迁移不 seed，须停服）、migrate-postgres、shadow、merge、retrieval-indexes、hotpath-indexes |
| `diag` / `diagnose` | 原统一只读诊断；另有 postgres、retrieval、mineru 专项诊断 |
| `source` | mineru-batch、embed-images |
| `audit` | source-facts、kg-edges、kg-quality |
| `eval` | replay、selected-source、trace-export、trace-analyze、shadow |
| `migrate` | model-env 配置迁移 |
| `extensions` | check 导入/配置预检；parity 部署前后端插件对等检查；services 配套服务管理 |
| `notebook` | export 把笔记本导出为单个 `.snbk` 文件（只读）；inspect 校验导出文件（不打开数据库）；import 把导出文件导入为新的独立笔记本（写库） |

解释器优先取显式 `PYTHON_BIN`，其次仓库 `.venv/bin/python`，否则 PATH 中的
`python3`。显式解释器无效时直接报错，不悄悄换环境。也可直接运行
`python scripts/cli.py ...`。Shell/Python 入口保留调用者工作目录、后续参数、退出码和
信号语义；数据参数中的相对路径仍相对于调用目录。完整参数继续由原命令的 `--help`
维护，顶层/分组帮助不加载应用、插件或 `.env`。

应用命令与独立工具的环境选择、插件检查边界及不同维护操作的锁语义，统一见
[运维约定](../docs/operations_zh.md#统一命令入口)；Python 路径合并优先级见
[部署配置](../docs/deployment-and-configuration_zh.md#统一-python-启动环境)。
原脚本路径继续可用，需要部署环境和插件路径时优先使用统一入口。
不得靠清空 `EXTENSIONS_CONFIG` 或跳过失败插件使批处理继续。

**只有服务启动与 `database migrate` 会迁移 schema。** 其余打开数据库的命令（`batch`、
`maintain`、`kg`、`scale`、`eval replay` 等）都是 schema guest：从不迁移、从不 seed（不会改写
admin 密码）；库不是本构建的 schema 时以退出码 3 拒绝（`scale` 保留它原有的 2），提示同时给出
原因和解决办法，什么都不创建。升级后要做离线维护：停服 → 升级代码 →
`bash scripts/cli.sh database migrate --confirm-service-stopped`（或启动再停一次服务）→ 维护。
全新库（服务从未启动过）只能由服务建：先启动一次服务。细节见
[运维约定](../docs/operations_zh.md#schema-归属只有服务和-database-migrate-迁移)。

```bash
bash scripts/cli.sh database migrate --confirm-service-stopped
# 只按某个部署 env 文件选库（忽略 shell 导出的变量）：
bash scripts/cli.sh database migrate --env-file /path/to/deployment.env --confirm-service-stopped
# 退出码：0 已迁移或已是当前版本；2 缺确认参数 / --env-file 读不了 / 维护锁被占用 / 连不上库；
#         3 本构建迁不了（从未初始化、比本构建新、账本对不上）
```

连不上 PostgreSQL 时（URL 写法有误、凭据不对、主机不可达），所有 guest 与迁移命令都以退出码 2 退出，
只打印一条固定提示，不含用户名、密码、主机、端口或库名。`database migrate-postgres`、
`database shadow start-forward`、`database merge` 是作用于新目标或副本的转换工具，不在这条规则内。

---

## 一、服务启停(最常用)

`dev.sh`、`prod.sh`、`backend.sh start/restart` 和离线包 `start.sh` 会先启动
`EXTENSIONS_CONFIG` 声明的配套服务，按依赖顺序检查就绪，再启动主应用。开发启动退出
会清理本次创建的服务；后台启动交接后由 `stop.sh` / `backend.sh stop` 停止。
已复用的服务不会被另一次失败启动的回滚误停。生产启动仍只负责拉起主应用，后端就绪
由 `/api/ready` 验证；它不承诺主应用后续退出时自动停止插件服务。

```bash
bash scripts/cli.sh extensions services validate
bash scripts/cli.sh extensions services start
bash scripts/cli.sh extensions services status
bash scripts/cli.sh extensions services logs
bash scripts/cli.sh extensions services stop
```

`validate` 检查服务配置、命令和插件导入；`logs` 仅显示无内容生命周期事件。
普通批处理不会自动启动服务。插件作者需提供前台命令及就绪检查，完整配置与可运行示例见
[部署扩展 SOP](../docs/deployment-extensions-sop_zh.md)。

### `backend.sh` —— 后端及插件配套服务启停 + 健康自检
```bash
scripts/backend.sh status     # 看 :8000 现在跑的是什么 + notebook 数
scripts/backend.sh start      # 后台启动后端到 :8000(日志落 .local/logs/backend.log)
scripts/backend.sh stop       # 停掉 :8000 上的服务
scripts/backend.sh restart    # 停当前 + 启 silicon-notebook
```
**何时用:**
- **"重启后 notebook 全没了 / 一直 404"** —— 多半是 :8000 被**别的服务**(如 `EDA Agent`,它有 `/v1/chat/completions` 但没有 `/api/notebooks`)占了。先 `scripts/backend.sh status`:若显示不是 silicon-notebook,`scripts/backend.sh restart` 一键换回。**数据不会丢**——notebook 都在 `.local/silicon_notebook.db`,这只是"端口上跑错了服务"。
- 改了 `.env`(模型 / `CHUNK_MMR_K` / DB 等)需要让后端重新加载 → `restart`(后端**没带 `--reload`**,改 config/代码必须重启才生效)。

**关键:** DB / storage / `.env` 的相对路径已在代码层锚定到**仓库根**(见 `backend/app/core/config.py` 的 `_ROOT_DIR`),从哪个目录启动 uvicorn 都指向同一套 `仓库根/.local` 与根 `.env`——后端启动日志首行会打印解析后的绝对路径,可一眼核对。脚本仍从 `backend/` 目录启动只是为了模块导入(`app.main`)。注意:多 worktree 时各 worktree 锚各自的根(`.local` 互相独立)。生产启动用仓库根的 `npm run start`（`scripts/prod.sh`：先按带哈希的 `backend/requirements.txt`(`--require-hashes`)安装后端依赖、按 lockfile 安装前端依赖，再前端 build、从 git 历史重新生成 `release-manifest.json`（更新通知清单；失败只警告并删除旧清单，不阻断启动），最后 `nohup` 后台 start，后端固定 `--workers 1`）；两个后台进程拉起后它立即退出，不做 readiness/HTTP 校验，服务在关闭 terminal 后仍运行，由运维方自行校验并用 `npm run stop` 停止。只有预装环境用 `SKIP_INSTALL=1` 跳过安装。交接完成前中断会同时 TERM 两个直接子进程，最多等待 `START_CLEANUP_GRACE_SECONDS` 后强制清理并回收（等待期间再次中断则立即强制清理，配套服务照常停止）；端口占用以监听行为准，不依赖 PID 可见性。模型调度容量位于单个后端进程内，禁止以多 worker 乘大 TOML 声明的容量。

大库默认在 `/api/ready` 前加载全部已发布 scale 索引、启用的 ANN handle 与可安全复用的单索引 PPR core；不会启动时全量复制跨库 mounted 组合图，以免千万节点图成倍常驻导致 OOM。`backend.sh start` 会打印 `warming` / `preloading_indexes` 的进度，默认最多等 1,800 秒，避免原 40 秒窗口误杀正常的大索引加载；极慢磁盘用 `START_TIMEOUT_SECONDS=3600 scripts/backend.sh start` 覆盖。若显示 `error`，脚本会立即清理本次进程并提示看日志。索引数不得超过 `SCALE_IDX_CACHE_MAX`，否则无法保证“全部加载后仍常驻”。

系统模型服务由维护人员统一配置：

```bash
cp model-services.example.toml .local/model-services.toml
vi .local/model-services.toml   # 服务、workload 绑定、每服务 max_concurrency
vi .env                         # MODEL_SERVICES_CONFIG + api_key_env 引用的密钥
scripts/backend.sh restart
```

`max_concurrency` 是每个物理模型服务唯一的并发容量；批处理 `--workers`、KG 来源任务数和本地 CPU/ANN 线程都不会覆盖它。普通用户的「模型服务」面板只读，页面加载不会自动探测；admin 可在面板显式测试单个或全部服务。用户遇到模型错误时应提交界面中的 support id，维护人员据此关联 `.local/logs/` 与只读服务状态，定位具体故障服务。修改 TOML 或密钥后必须重启后端；配置路径留空是明确离线模式，非空但无效会启动失败。

旧部署仍使用逐角色模型变量时，先运行迁移助手：

```bash
python scripts/migrate_legacy_model_env.py --env .env --context-window general=131072 --max-output-tokens general=32768          # 只预览
python scripts/migrate_legacy_model_env.py --env .env --context-window general=131072 --max-output-tokens general=32768 --apply  # 备份后写入
```

已配置 chat 角色还必须显式提供实际服务容量（角色名沿用旧配置，例如 `general`、`reasoning`、`kg`）：

```bash
python scripts/migrate_legacy_model_env.py --env .env \
  --context-window general=131072 --max-output-tokens general=32768
```

两个选项均可重复，对每个已配置 chat 角色各填一次；不根据模型名称猜测，缺失则拒绝生成。合用同一物理端点的角色取所填容量的较小值。`--apply` 前先检查预览；已有 TOML 的 chat 服务也须在升级前补齐 `context_window_tokens` 和 `max_output_tokens`（可选独立 `max_input_tokens`），否则服务拒绝启动。

脚本从旧值生成 `.local/model-services.toml`，把密钥迁移到新的 `.env` 槽位，并移除已废弃的模型/并发字段；不会在 TOML 或终端中泄露密钥，当前 `.env` 与含密钥备份都会收紧为 `0600`。推算出的 `max_concurrency` 只是初始值，应按真实服务容量复核；可用可重复的 `--max-concurrency ROLE=N` 覆盖。安装流程生成且未改动的示例 TOML 可直接替换；其他已有配置只有显式 `--force` 才会替换，且都会先备份。

环境变量:`PYTHON_BIN` `HOST`(默认 127.0.0.1) `PORT`(默认 8000) `LOG_FILE` `START_TIMEOUT_SECONDS`(默认 1800)。
例:换端口 `PORT=8001 scripts/backend.sh start`。

### `npm run restart` —— 重启生产服务

在仓库根运行 `npm run restart` 可重启生产服务。它按顺序执行 `npm run stop` 和 `npm run start`，停止命令成功后才会启动。

### `dev.sh` —— 前后端一起跑(前台开发)
```bash
scripts/dev.sh                # 默认 backend(:8000)+ frontend(:3000),Ctrl+C 一起停
```
全栈本地开发用。前台运行、看实时日志、退出即清理两个进程。需先在 `frontend/` 跑过 `npm install`。
与 `npm run start` 一样读取根 `.env` 的 `PORT`（后端，默认 `8000`）和
`FRONTEND_PORT`（前端，默认 `3000`），未设置或为空时使用默认值；根 `.env` 中的
赋值覆盖继承环境变量，未赋值的变量可由进程环境提供。修改后端端口时，使用 `/api`
同源反代还需同步修改 `BACKEND_PROXY_TARGET`；浏览器直连时同步修改
`NEXT_PUBLIC_API_BASE_URL` 和允许的前端 CORS 来源。示例见
[部署与配置](../docs/deployment-and-configuration_zh.md#3--运行)。先停止旧进程，修改后重新启动。
启动前端前先同步 UI 插件(原 `predev` 钩子,失败则不启动前端、停掉后端并以其退出码退出)。
退出(Ctrl+C / TERM / HUP,退出码 130 / 143 / 129)与 `prod.sh` 共用 `launcher_cleanup.sh`:先同时给 uvicorn 和
`next dev` 发 SIGTERM,最多等 `START_CLEANUP_GRACE_SECONDS`(默认 10 秒),仍未退出的发 SIGKILL;
等待期间再按一次 Ctrl+C 则立即 SIGKILL 残留进程,配套服务仍照常停止。
(只需要后端、或要后台常驻 + 明确 stop/status,用 `backend.sh`。)

### `example_mcp_memory_client.py` —— 外部 Agent MCP/Memory 接入示例

用官方 Python MCP client 连接已经启动的 `/mcp`，完成工具发现、默认/指定 notebook
概况读取、正式上下文检索与 Agent Memory 检索；加 `--propose` 后提交一条幂等 candidate 并
立即从 Agent Memory 召回。token 只从 `SILICON_NOTEBOOK_AGENT_TOKEN` 读取且不打印。

```bash
export SILICON_NOTEBOOK_AGENT_TOKEN='<从 Agent 接入页复制的 token>'
python scripts/example_mcp_memory_client.py --query '有哪些可复用经验？' --propose
```

token 签发后可以在 Agent 接入页的「已签发 Token」列表里随时再次复制（本版本之前签发的除外，需要时重新签发）。
完整的界面签发、权限档位、Codex/Claude 配置、人审与撤销步骤见
[`docs/agent-mcp-memory-sop_zh.md`](../docs/agent-mcp-memory-sop_zh.md)。

### `check.sh` —— 本地全量自检(提交/PR 前)
```bash
PYTHON_BIN=/path/to/python bash scripts/check.sh
```
contracts + 后端测试/离线 smoke + 前端测试/tsc/build 三条 lane 并行执行。脚本会强制 `MODEL_SERVICES_CONFIG=""`，不读取开发者真实密钥，也不会访问付费/网络模型服务；EXIT=0 即过。

本地 backend 与直接运行 backend pytest 均默认 4 个 worker，与 CI 一致；耗时对比固定使用 4 个 worker。

GitHub G1 仍用两个 job：第一台执行较大的 backend 份，第二台先执行较小份，再执行
`bash scripts/check.sh --lane contracts --lane frontend`（这两条 lane 仍彼此并行）。
backend 与前端在第二台上不重叠，每台 runner 各用 4 个 backend worker。
CI 专用的两份命令是：

```bash
BACKEND_PYTEST_WORKERS=4 bash scripts/check_backend.sh --shard-index 0 --shard-count 2
BACKEND_PYTEST_WORKERS=4 bash scripts/check_backend.sh --shard-index 1 --shard-count 2
```

分片参数必须成对，只接受 index 0/1 和 count 2；正常 G1 选择后的全部用例按模块与
实际 xdist 分组分配，真实收集守卫证明两份没有重漏。耗时提示仅平衡负载，新增模块自动
使用默认成本。CI 两份分别生成 `backend-shard0-junit.xml` / `backend-shard0-metrics.json`
和 index 1 的对应文件，不会相互覆盖，也不向子 pytest 传递分片。
`scripts/check_backend.sh` 不带参数仍执行完整后端，`scripts/check_contracts.sh` 也可单独执行，
仍隔离部署环境并在 `backend/.local` 生成 JUnit 耗时文件，CI 上传保留七天。完整验收仍执行
不带参数的 `check.sh`，job 划分见
[`docs/development_zh.md`](../docs/development_zh.md#github-actions-ci)。

### `lock_python_deps.sh` —— 重新生成带哈希的 Python 依赖锁

```bash
bash scripts/lock_python_deps.sh                          # 改了 backend/requirements*.in 后重锁(保留仍满足范围的钉版)
bash scripts/lock_python_deps.sh --upgrade-package NAME   # 只升指定包;--upgrade 全部升级
bash scripts/lock_python_deps.sh --check                  # 重锁到临时副本,锁会变化则失败
```

需要 CPython 3.13(`LOCK_PYTHON`,默认 `python3.13`)与包索引访问;规则见
[`docs/development_zh.md`](../docs/development_zh.md#python-依赖)。

### `check_backend_lint.py` —— 后端 lint 门(ruff + 只降不升的基线)

```bash
python scripts/check_backend_lint.py           # 门禁本身(contracts lane 也跑这一条)
python scripts/check_backend_lint.py --prune   # 修掉违反或删了文件后把过期的基线格调低
python scripts/check_backend_lint.py --rename OLD NEW   # 改名/挪动有基线条目的文件后搬条目
```

需要按测试锁装好的环境(ruff 版本钉在 `backend/requirements-dev.in`)。新违反一律修掉,
不进基线;规则、基线与降基线流程见
[`docs/development_zh.md`](../docs/development_zh.md#后端-lint-门)。

### `check_postgres.sh` —— 独立 PostgreSQL 门禁

本地串行运行需显式 `TEST_POSTGRES_URL` 指向专用 `silicon_notebook_*_test` 数据库。
非 C UTF8 与非 UTF 辅助库分别由 `TEST_POSTGRES_NON_C_URL`、`TEST_POSTGRES_NON_UTF_URL`
提供；权威 CI 要求三者齐全。可选的四 worker 模式改用 `TEST_POSTGRES_TARGETS_JSON`：
四个 `{ "primary": "URL", "non_c": "URL", "non_utf": "URL" }` 对象组成的数组，
数据库须由管理员预建，同一显式服务端上的十二个目标互不相同，不得与串行 URL 变量混用。
运行方式为 `PYTHON_BIN=/path/to/python bash scripts/check_postgres.sh`；launcher
预检全部目标并隔离凭据，每条用例仍使用独立 schema。慢测试计时直接输出，JUnit 写入
`backend/.local/postgres-junit.xml`。完整隔离与 CI 约定见[开发说明](../docs/development_zh.md#验证)。
同时生成 `backend/.local/postgres-metrics.json`，汇总墙钟、各 worker 阶段累计耗时、
CPU 与单进程峰值内存；指标故障不影响测试结果，CI 将其与 JUnit 一起保留七天。

CI 使用显式 `--shard-index 0|1 --shard-count 2` 将同一选择集合分为两份：index 0
在专用 PG runner 执行，index 1 在另一台 runner 的 backend 完成后执行。两台各用
独立 PG16 服务和十二个目标，每份仍为 4 worker、每条用例独立 schema／真实迁移。
报告分别使用 `postgres-shard0-*`／`postgres-shard1-*`，参数不传给嵌套 pytest；非法或
不成对参数立即失败。不带参数的本地命令保持完整 PG 泳道，不会自动启用分片。

### `migrate_sqlite_to_postgres.py` —— SQLite 存量迁移到 PostgreSQL

默认只预检；目标必须是空的 PostgreSQL 16 UTF-8 数据库，URL 从环境变量读取而不出现在 CLI 参数：

```bash
export POSTGRES_MIGRATION_URL='postgresql://USER:PASSWORD@HOST:5432/EMPTY_DB'
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/.local/silicon_notebook.db
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/.local/silicon_notebook.db --apply
```

导入按表提交并记录 checkpoint(run 头绑定 sealed snapshot hash):中途失败(崩溃/远程连接断开/重启)后重跑同一条命令即从最后完成的表**续跑**,不必整体重来;显式传 `--snapshot` 复用本工具生成的 sealed snapshot 可省去重新快照数 GB 源库(重新检查目录、文件名/hash、`quick_check`、schema 版本和 WAL/SHM sidecar,且 hash 必须匹配该 run,不接受任意 SQLite 文件或异源 checkpoint)。大库可传会话级批量装载调优:`--maintenance-work-mem 2GB`、`--max-parallel-index-workers N`(加速建索引)、`--batch-rows`(默认 1000);详见 `docs/operations_zh.md`「大库的调优与前置条件」。在线运行只得到某一时刻的一致演练快照,不会同步后续写入;正式切换的停写、URL 修改和回滚步骤见 `docs/operations_zh.md`。脚本只迁 DB 行,不复制 `.local/storage`,也不支持 MySQL。

停掉全部 writer 和后端后，可让同一个 CLI 在重新核对 SQLite 快照和 PostgreSQL 全表 checksum
后原子激活本地 `.env`：

```bash
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/.local/silicon_notebook.db \
  --work-dir /absolute/path/postgres-migration \
  --activation-receipt /absolute/path/postgres-migration/migration-TIMESTAMP.receipt.json \
  --activate-env /absolute/path/.env \
  --confirm-service-stopped
```

未来的最终迁移也可把 `--apply`、`--activate-env`、`--confirm-service-stopped` 放在同一条命令。
大目标上可加 `--fast-activation`：只跳过激活阶段第二遍 PostgreSQL 全表 checksum(导入已逐表校验并落
checkpoint),源库重新快照锚点与 schema/清单校验仍执行。CLI 原子替换配置并保存权限受限的回退副本,
但不会自行停止或重启服务。

### `build_postgres_retrieval_indexes.py` —— 在线建立 notebook-aware 词法索引

默认只读检查 `knowledge_objects` / `chunks` 的复合 GIN 是否就绪；`--apply` 才会使用
`CREATE INDEX CONCURRENTLY` 逐条建立。数据库 URL 从 `DATABASE_URL`（或
`--database-url-env` 指定的环境变量）读取且不打印：

```bash
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py --apply
```

工具可续跑，默认保留旧全局 trgm 索引；只有新索引全部验证后，显式
`--apply --drop-legacy` 才会并发删除旧索引。大型活库执行前检查备份、空闲磁盘与副本容量，
低流量窗口运行并监控 `pg_stat_progress_create_index`。完整安全步骤见
`docs/operations_zh.md` 的「PostgreSQL notebook-aware 词法索引」。索引只改变 planner 候选裁剪，
不改变检索谓词、打分或排序。

### `build_hotpath_indexes.py` —— 在线建立热路径修复索引（批 1–批 11，以登记表 `HOTPATH_INDEX_SPECS` 为准）

批 11 的 `idx_knowledge_objects_rank_recount` 是概念排行重算的可选覆盖索引：
`knowledge_objects(id) INCLUDE (notebook_id, object_type, status, source_id)`。
无迁移，仅 `--apply` 建立；缺少它不影响结果。设计实测最坏重算由 0.27–1.23 s
降至约 0.14 s，体积约为主键的两倍；index-only 效果依赖 visibility map，且会增加写放大。

默认只读检查热路径修复登记表 `HOTPATH_INDEX_SPECS` 里的全部索引（各批现存条数见 `backend/tests/hotpath_index_batches.py`；被后续批次取代的条目已移出登记表）：批 1 六组共八条（`concept_clusters` 两条、三条反向 FK 覆盖、
`knowledge_relations` 一条复合、`chunks(source_id, ordinal)`、`sources` 一条 partial），加批 2（迁移 0042）两条——`idx_knowledge_objects_nb_payload_trgm`（notebook 域复合 partial payload 全文 GIN：btree_gin 令 `notebook_id` 前置、`WHERE status != 'deprecated'`，与 `idx_knowledge_objects_nb_name_trgm` 同形，词集中在别的 notebook 时不再建全局位图；服务集合页搜索 knowledge 腿，稀有词从 5.9s 降到毫秒级（5.9s→3.6ms 的对照基准测于评审前的单表达式全局形，复合形是它的严格收窄、量级结论沿用，精确数字未重测）；生产 9.65M 行上体积按合成语料基准外推约为表段 1.5×（真实语料可能更大）、构建数分钟级，属登记过的写放大债，可 `DROP INDEX CONCURRENTLY` 无损回退；`--apply` 会按需安装 btree_gin 扩展）与 `idx_source_elements_nonblank`（体检 H5 的非空元素 partial），再加批 3（迁移 0043）一条——`idx_clusters_nb_canonical_member`：`concept_clusters(notebook_id, canonical_id, member_object_id)` 普通复合 btree，服务概念详情 hub 簇 keyset 分页的 `ORDER BY member_object_id`，秒级构建，无 GIN 那些顾虑；既有的 `idx_clusters_nb_canonical` 现在是它的严格前缀，同样登记为写放大冗余债、本批不下线，再加批 4（迁移 0048）三条——`idx_sources_nb_title_file_trgm`（`sources(notebook_id, lower(title), lower(file_name))` 的 notebook 域复合 partial GIN trgm，按可见来源类型 partial；两个 trgm 键让 `title`/`file_name` 两条 `LIKE` 腿的 `OR` 能对同一条索引扫两次再 BitmapOr）、`idx_source_authors_nb_name_trgm` 与 `idx_source_paper_meta_nb_ptitle_trgm`，服务来源页签服务端检索的三腿 UNION（生产实测：4.9 万 source 的 notebook 上带 q 的 COUNT 363ms，`source_authors` 21 万行、`source_paper_meta` 3.9 万行被整表扫）；索引的是短文本列而非整份 payload，基准语料上分别约为各自表段的 1.0×/0.3×/1.2×，分钟级构建，三条各自独立可 `DROP INDEX CONCURRENTLY` 回退；短 needle（<3 字符）与 planner 选型这两项实测取舍写在迁移 0048 头注释里；批 5（迁移 0049）三条删除作业化 FK/keyset btree、批 6（迁移 0051）三条簇图代次化接替索引（其中两条带 INCLUDE，取代的旧索引要在迁移前 `DROP INDEX CONCURRENTLY`，见部署文档）、批 7（迁移 0084）一条 `source_paper_meta(source_id) INCLUDE (notebook_id, is_paper)` 覆盖索引（缺论文元数据探针与看板计数按「子表行属于 source 所在的库」判时不回表，秒级构建）、批 8（无迁移）一条 `idx_sources_nb_summary_trgm`（`find_sources` 元数据腿的摘要腿，与 `idx_sources_nb_title_file_trgm` 同形的 partial GIN trgm；只有本脚本 `--apply` 建过才存在，没有它查询照样正确，实测见 `docs/superpowers/plans/2026-10-28-find-sources-measurement.md`）、批 9（迁移 0086）两条来源元素阅读顺序接替索引 `idx_source_elements_reading_order` / `idx_source_elements_type_reading_order`（键里带元素序号位数表达式，超过 9 999 个元素的来源按原文顺序读；取代的 `idx_source_elements_source_created` / `idx_source_elements_source_type` 要在迁移前 `DROP INDEX CONCURRENTLY`，见部署文档）——是否
就绪；`--apply` 才会用 `CREATE INDEX CONCURRENTLY`（逐条独立语句，`autocommit=True`，不占
事务）逐条建立。数据库 URL 从 `DATABASE_URL`（或 `--database-url-env` 指定的环境变量）读取
且不打印：

```bash
PYTHONPATH=backend python scripts/build_hotpath_indexes.py
PYTHONPATH=backend python scripts/build_hotpath_indexes.py --apply
```

若 `--apply` 报告某条索引状态是 `INVALID`（此前一次 `CONCURRENTLY` 建索引中途失败留下的
残留），工具打印确切的 `DROP INDEX CONCURRENTLY <name>;` 指引后以退出码 1 结束，重跑前
先手动执行——工具自己绝不会代劳删除，也不会跳过其余仍缺失的索引继续建。若某条索引存在
但列序或谓词与预期不符（同名但形态不同的手建索引），工具同样报错拒绝，绝不把它当成自己
的产物修复或删除。批 1 与批 3 每条都是普通 btree（批 1 其中一条 partial、一条表达式）索引，批 2 的 payload 一条与批 4 的三条是 GIN，单条
建索引通常秒级，但 `CREATE INDEX CONCURRENTLY` 仍要对表做一次全表扫描，繁忙数据库上应
避开高峰期。

与迁移 `0039_hotpath_batch1_indexes.sql`（同理 `0042_hotpath_batch2_search_indexes.sql`、
`0043_concept_cluster_keyset_index.sql`、`0048_source_search_trgm_indexes.sql`）的先后关系：这些迁移在事务里用普通
`CREATE INDEX IF NOT EXISTS` 声明同一批索引，`CONCURRENTLY` 进不了事务，所以已有生产
流量的库应先跑本脚本 `--apply` 在线建好，迁移落地时就是 no-op 的账本记录；全新部署、还
没有生产流量的库，迁移本身已经够用，先跑本脚本是可选项。完整运维步骤见
`docs/deployment-and-configuration_zh.md` 的热路径索引一节。

### `mineru_batch_parse.py` —— 批量 PDF 转 Markdown

独立部署工具，通过 MinerU server 的异步 `/tasks` API 把 PDF 目录批量转成 Markdown，
可使用多台服务，并从各服务 `/health` 的 `max_concurrent_requests` 自动取得并发容量。
输出目录之后可交给 `batch_ingest.py` 摄取；本工具不连接笔记本数据库。

```bash
python scripts/mineru_batch_parse.py --src /path/to/pdf/books --out /path/to/output
# 使用独立配置文件；命令行 > 已导出的环境变量 > 配置文件 > 内置默认值
python scripts/mineru_batch_parse.py --env-file .local/mineru-batch.env
# 预览分配计划（仍会查询服务 /health，但不提交 PDF）
python scripts/mineru_batch_parse.py --env-file .local/mineru-batch.env --dry-run
```

以下是独立脚本的完整可选配置示例。按实际服务器与目录保存到未提交的
`.local/mineru-batch.env`，或按需加入根 `.env`；不指定 `--env-file` 时读取当前目录的 `.env`。
它们不属于后端 `Settings`，不需要加入常用 `.env.example`。

```dotenv
MINERU_BATCH_SERVERS=http://mineru-host:8000,http://mineru-host:8001
MINERU_BATCH_SRC_DIR=/path/to/pdf/books
MINERU_BATCH_OUT_DIR=/path/to/output
MINERU_BATCH_BACKEND=pipeline
MINERU_BATCH_LANG=ch
MINERU_BATCH_FORMULA_ENABLE=true
MINERU_BATCH_TABLE_ENABLE=true
MINERU_BATCH_CONCURRENCY_PER_SERVER=0 # 0 = 使用各服务 /health 返回的容量
MINERU_BATCH_POLL_INTERVAL=10
MINERU_BATCH_MAX_POLL_SECONDS=1800
MINERU_BATCH_RETRY_MAX=3
MINERU_BATCH_SUBMIT_TIMEOUT=120
MINERU_BATCH_RESULT_TIMEOUT=120
MINERU_BATCH_MANIFEST="" # 空值使用输出目录下的 _manifest.jsonl
```

`--only-failed` 只重跑 manifest 中记录失败的文件；`--list` 接受每行一个 PDF 路径的清单，
`--limit` 可限制本次处理数量。更多参数见 `python scripts/mineru_batch_parse.py --help`。

### `batch_ingest.py` —— SQLite / PostgreSQL 离线批处理

`ingest`、`kg`、`index`、`all`、`embed`、`metadata`、`question-index`、`reparse`、
`backfill-source-index` 会通过统一 factory 使用 `DATABASE_URL` 选中的正式后端。
PostgreSQL 必须先停 API 与全部后台 writer，再给命令追加
`--confirm-service-stopped`；该参数不会替你停服务。所有生产维护 wrapper 使用同一
preflight + database-wide advisory lock，锁竞争会以状态码 2 退出；库不是本构建的 schema
（含服务从未建过的库）时以状态码 3 拒绝，不迁移也不 seed。`--dry-run` 不连接
数据库。`vectors-to-blob` 只用于 SQLite 旧文本向量；PostgreSQL 已存 `bytea`，会在连接前拒绝。

`ingest`、`all`、`reparse` 默认跳过笔记本名称和描述的自动刷新，结束时也不补刷，
无需追加开关。来源摘要、论文信息和后续分析仍照常执行；名称／描述的自动状态保留，
后续网页端操作仍可触发刷新。
`ingest`、`all`、`reparse`、`kg` 还会跳过逐源的规模检索索引自动构建／增量排队与
智能体理解整合触发（触发计数照常累加，在该笔记本下一次来源变更或手动重建时整合）；
`ingest` 即使目标笔记本已有知识图谱也不抽取，需随后运行 `kg`。`kg`、`all` 收尾重建统一
知识图谱，仅对 base 层级或已有索引的笔记本重建规模检索索引；`ingest`、`reparse` 在已有
索引未更新时打印提示。

```bash
PYTHONPATH=backend python scripts/batch_ingest.py index \
  --notebook-id nb-xxxx --confirm-service-stopped

# GENERATED_QUESTION_INDEX_MODE=shadow|on，且模型 TOML 已绑定两个 workload 后执行
PYTHONPATH=backend python scripts/batch_ingest.py question-index \
  --notebook-id nb-xxxx --confirm-service-stopped
```

### `build_scale_index.py` —— 与服务并存的离线 / 异机 scale 索引构建

上面 `batch_ingest.py index` 是**停服**通道（数据库级全局 advisory lock）。这条是
**并存**通道：取 per-notebook 跨进程锁、`.tmp` + 原子 rename，服务按既有逐请求探测
自动换代，**不用重启**。只支持 PostgreSQL（SQLite 单进程部署没有跨进程锁，直接拒绝）。
必须用**生产 `.env`** 运行，组装仓库前会用裸连接校验迁移账本与本 checkout 一致；
组合根显式 `migrate=False, seed=False`，绝不对在役库跑迁移、也绝不改写 admin 凭据。

```bash
PYTHONPATH=backend python scripts/build_scale_index.py inspect --notebook nb-xxxx
PYTHONPATH=backend python scripts/build_scale_index.py inspect --notebook nb-xxxx --deep
PYTHONPATH=backend python scripts/build_scale_index.py build   --notebook nb-xxxx [--full|--fold]
PYTHONPATH=backend python scripts/build_scale_index.py export  --notebook nb-xxxx --to DIR
PYTHONPATH=backend python scripts/build_scale_index.py import  --notebook nb-xxxx --from DIR
```

`inspect --deep` 才完整加载主索引并返回 `deep_index_corrupt`；需要图数组和整份主 ANN 的额外内存。
在线体检与可视化状态仅检查元数据，不触发这条深检路径。

`--statement-timeout-seconds`（默认 86400）是全局参数，写在子命令**之前**。`import`
会硬拒 pipeline 身份、embedding 维度和 hnswlib 版本失配（后者可用
`--allow-library-mismatch` 覆盖），numpy/scipy 只告警。退出码：0 成功 / 1 已开始但失败
（锁被占、构建失败、swap 前复验失败）/ 2 未动手就拒绝 / 130 Ctrl-C。
异机三步、两机 pin 清单、连接预算、PgBouncer 前提、`.old` 恢复与 allow_pickle 来源约束
见 `docs/operations_zh.md` 的「离线 / 异机 scale 构建」。

### `sweep_legacy_delete_leftovers.py` —— 存量删除残渣一次性清扫

删除作业化(批 3·W1)之前的同步删除路径崩溃留下的孤儿行(5 张无外键表)与
孤儿目录(5 棵存储根,含 scale 产物的 scratch 兄弟)。默认只读盘点,`--apply`
才动手;在线模式只清孤儿行(有界事务),scale 三根仅 PostgreSQL 可在线清
(真排它 claim,被占跳过留声;SQLite 无跨进程锁,同样只报告),
`notebooks`/`assets` 两根在两后端都必须 `--confirm-service-stopped` 停服
窗口执行(在线只报告不删;时间不是锁),停服下年龄闸 `--min-age-seconds`
是防「没停干净」的皮带。盘点/复核是全表扫,建议低峰执行。

```bash
PYTHONPATH=backend python scripts/sweep_legacy_delete_leftovers.py            # 盘点
PYTHONPATH=backend python scripts/sweep_legacy_delete_leftovers.py --apply    # 清扫
```

退出码 0/1/2/3（3 = 库不是本构建的 schema，本工具不迁移）与细节见 `docs/operations_zh.md` 的「存量删除残渣清扫」。

### `backfill_global_ask_attribution.py` —— 全局问答归因回填

SQLite v98 / PostgreSQL 0078 起，全局问答完成时把归入的笔记本写进
`global_ask_job_notebooks`；升级前已完成的作业没有这些行，服务就绪后会在后台自动补写一遍。本工具用于
手动补跑或 dry run：按作业 id 分页（每页一个事务、从不等待行锁，被锁住的行留到下一次），幂等、可续跑、
可在服务运行时执行；它不迁移、不 seed（不会改写 admin 密码），库不是本构建的 schema 就拒绝（退出码 3）；读不回的
作业只报告、不改动，仍按旧判据计数。

```bash
PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py --dry-run   # 只计数
PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py             # 补写
```

退出码 0/1/2/3 与细节见 `docs/operations_zh.md` 的「全局问答归因回填」。

### `backfill_navigation_chunks.py` —— 导航页标记回填

SQLite v101 / PostgreSQL 0082 起，建块时只凭文档自身的标题结构判定目录、图表清单这类导航页并写
`chunks.navigation`（检索不把它们排进结果）；升级前已分块的来源服务就绪后会在后台自动补判一遍。本工具用于
dry run（逐来源块数/命中数/将改变数，`--show-sections` 列出命中块的章节标签）、手动重跑（默认只判待判来源，
`--rescan` 重判全部）与 `--clear`（数据级回滚：标记清 0、判定凭证清空）。范围必须显式给出（`--notebook-id`
或 `--all-notebooks`）；写库是 compare-and-set，PostgreSQL 上写库要求 `--confirm-service-stopped`；不迁移、不 seed，
库不是本构建的 schema 就拒绝（退出码 3）。统一入口：`maintain navigation`。

```bash
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --dry-run
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --notebook-id <id> --dry-run --show-sections
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --confirm-service-stopped
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --clear --confirm-service-stopped
```

退出码 0/1/2/3 与细节见 `docs/operations_zh.md` 的「导航页标记回填」。

### `notebook_archive.py` —— 笔记本单文件导出（`.snbk`）、校验与导入

把一本笔记本的内容（材料与原文件、附件、元素、切块、向量、知识图谱、Knowhow 表）导出为一个
zip 文件，范围与「复制笔记本」相同：不带 Memory、问答/报告等交互数据、成员与授权、分享链接、挂载的参考库。
导出只读，按 schema guest 打开数据库（可与服务并存，不迁移、不 seed）；不受复制上限约束。
`inspect` 只读文件，校验条目名、manifest、全部 sha256 与行数。`import` 把导出文件导入为一本换新 id、
归 `--owner` 所有的独立新笔记本（不是同步镜像，同一文件可重复导入）：走维护仓库写入，PostgreSQL 上需
`--confirm-service-stopped`；`--dry-run` 只预检与预演、不写入；导入后同步重新投影 Knowhow 表、补齐需重新
嵌入的向量（`--reembed auto|skip`），PostgreSQL 上全量重建 scale 索引（`--rebuild-scale auto|skip`，SQLite
记为跳过）。失败不留任何残留。网页上的导出（笔记本设置的「导出」）与导入（首页「导入」）写的是同一种文件，
但受 `NOTEBOOK_TRANSFER_WEB_MAX_MB` 约束；超过上限的笔记本用本命令。

```bash
bash scripts/cli.sh notebook export --notebook nb-xxx --out ./nb-xxx.snbk
bash scripts/cli.sh notebook export --notebook nb-a --notebook nb-b --out-dir ./exports --json
bash scripts/cli.sh notebook export --notebook nb-xxx --out-dir ./exports --no-vectors   # 不带四类向量表
bash scripts/cli.sh notebook inspect ./exports/nb-a.snbk [--json]
bash scripts/cli.sh notebook import ./exports/nb-a.snbk --owner alice --dry-run
bash scripts/cli.sh notebook import ./exports/nb-a.snbk --owner alice --confirm-service-stopped [--name N] [--json]
```

退出码：0 成功；1 文件校验失败、文件被拒绝或导出/导入失败；2 参数错误 / 笔记本或用户不存在 / 输出已存在 /
PostgreSQL 写库缺 `--confirm-service-stopped`；3 库不是本构建的 schema；130 导入被中断（Ctrl-C）。与 `sync` 的区别、导出时的规范化与
运行代价见 `docs/operations_zh.md` 的「笔记本单文件导出」，导入的运行手册见「笔记本单文件导入」，网页作业的
文件布局、过期清理与重启恢复见「网页导出与导入作业」。

---

## 二、检索 / chunk 运维

### `build_chunks.py` —— 为现有 notebook 回填 chunk + 向量
```bash
PYTHONPATH=backend python scripts/build_chunks.py <notebook_id> [--source <source_id>] [--confirm-service-stopped]
```
chunk-native 检索的 chunk 是摄取时自动建的;**老 notebook**(chunk-native 上线前导入的)需用本脚本补建 chunk 表 + chunk_embeddings,之后默认 chunk 模式问答才有内容。幂等(重跑覆盖该 notebook 的 chunk)。`--source` 只重建该笔记本里的这一个用户来源(嵌入成本只按它的分块数计;不是该笔记本的用户来源则退出码 2、不写任何东西),用于修复单篇来源的分块——例如超过 9 999 个元素、按旧顺序分块的来源(见运维文档)。PostgreSQL 上须先停服并加 `--confirm-service-stopped`。

### `backfill_kg_embeddings.py` —— 补全 notebook 的 KG 对象向量
```bash
PYTHONPATH=backend python scripts/backfill_kg_embeddings.py <notebook_id> [--confirm-service-stopped]
```
KG 对象向量在 `store_kg` 入库时嵌入;并发过高被限流漏掉的,用本脚本低并发补齐。
上述确认参数仅在 PostgreSQL 必需；SQLite 可省略。其他生产维护 wrapper
（`build_kg`、`recluster_kg`、`reembed_kg`、`backfill_relation_embeddings`、
`reextract_notebook.py`、`denoise_reextract_nb.py`）遵循同一规则。
例外是 `kg rewrite-descriptions`（`app.scripts.rewrite_concept_descriptions`）：它只改已发布
概念的描述，发布时按库持派生代认领几秒钟，可以与在线服务同时运行，不需要也不接受
`--confirm-service-stopped`。用法、成本与何时用见 `docs/operations_zh.md` 的「换描述模型或
提示词后重写概念描述」。

---

## 三、生产 DFX 诊断

### 卡顿发生时的首选命令

在卡顿仍发生时，从生产主机仓库根目录运行，先采集再决定是否重启：

```bash
python3 scripts/diag.py incident
# 自动发现无法唯一确定后端进程时，使用已核实的 PID：
python3 scripts/diag.py incident --pid <backend-pid>
```

报告只用于诊断，不执行业务写入或自动修复。采集边界、隐私过滤、缺失证据与
结果解读统一见[运维：现场采集](../docs/operations_zh.md#生产事故即时采集)。

### `diag.py` 七命令矩阵

`incident`、`slow`、`latency`、`locks`、`open`、`db`、`base-recall` 的用途、
示例与运行边界见[运维：七命令诊断速查](../docs/operations_zh.md#七命令诊断速查)。
用 `python3 scripts/diag.py --help` 选择命令，再看相应子命令帮助。
原独立脚本继续兼容既有运维笔记与 cron；基准测试和检索回放另见下文。

### `diag_pg_hotpaths.py` —— PostgreSQL 生产热路径自查（不进上面七命令矩阵）

```bash
python3 scripts/diag_pg_hotpaths.py                    # 默认档
python3 scripts/diag_pg_hotpaths.py --notebook-id nb-xxxxxxxx
python3 scripts/diag_pg_hotpaths.py --deep              # + 四条重探针
```

只对 PostgreSQL 生效（`database_identity(...)` 必须解析为 `postgresql`，否则拒绝运行）；
与上面 `diag.py` 七命令矩阵不同，本脚本会 `import app`、需要真实 `DATABASE_URL` 连接，且
只服务 PostgreSQL 后端，故单独登记，不进那张纯 stdlib / app-free 的矩阵。

只读声明：`SET default_transaction_read_only = on` 是连接后的第一条语句（先于任何其它查询，
包括未指定 `--notebook-id` 时的自动选库）；autocommit、每条语句各自一个隐式事务；只跑
`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`、`SELECT COUNT(*)`、`pg_indexes`/`pg_constraint`
目录查询，不写库、不建索引、不跑 DDL；单条语句失败只记账跳过，不阻断其余语句，但**任一
语句失败会让整体退出码为 1**（0 表示全部语句成功返回一行结果）。

预期时长：默认档也不是纯秒级——热语句族的 EXPLAIN 探针是 notebook 级、走索引，通常秒级，
但随后的全表行数一览对每张热表跑无 notebook 过滤的 `SELECT COUNT(*)`，9M 行级的表这一节
可能是分钟级；未指定 `--notebook-id` 时的自动选库同样是一次 `knowledge_objects` 全表
`GROUP BY`。`--deep` 额外加两条 ILIKE 全文探针 + 两条缺向量反连接 COUNT（这两条正是 Z7
从 backfill-vectors 受理路径拿掉的查询——冷库单条可超 30s），请勿在生产高峰期运行。

### `diag_retrieval_latency.py` —— 检索分段分布（只读、无正文）

```bash
python3 scripts/diag_retrieval_latency.py --since 24
```

该脚本复用 `diag_common` 合并 legacy / 按日 / gzip / per-user 的 `events` 日志，并按本机
scale manifest 的 `n_chunks` 把 `chunk_fts_ms`、ANN/KNN/索引加载、KG 词法等分段聚合成
P50/P95/max；KG 词法会进一步拆分 GiST KNN、复合 GIN 与短页 fallback 耗时，并汇总各路由
词项数；`retrieval_run_stats` 另按 Ask / 报告 planning / 报告 generation 汇总 FTS
timeout 与熔断跳过次数；KG 词法补充另按状态分开统计实际执行与熔断跳过的耗时，按 run kind
汇总 `kg_lexical_timeouts` / `kg_lexical_circuit_skips`，不会把跳过的零毫秒混进实际查询分布。
它只读日志和 manifest，不打开数据库，不输出 notebook id、问题、
来源、正文、SQL 或错误文本。自定义存储目录时显式传
`--index-root /path/to/storage/kg_index`。manifest 规模不含水位后的 delta；缺 manifest 的
事件保留在 `unknown` 桶，不能误当成小库。时间窗口默认先读最新文件并完整解码所有可能落入
窗口的按日文件；需要限制诊断耗时时可传 `--max-input-mb N`，记录超过默认保留量时可调高
`--max-events`。命中任一上限都会在 `log_scan` 中显示 `truncated:true`。

---

## 四、其它(评测 / 迁移 / 一次性,按需)

| 脚本 | 用途 |
|------|------|
| `smoke_backend.py` | 后端 hermetic 冒烟(sqlite 持久化 / KG 抽取边界 / 检索 / 文章 / 反馈);被 `check.sh` 调用 |
| `embed_md_images.py` | 把 markdown 引用的本地图片文件就地内嵌成 base64 data URI,产出可直接上传的自包含单文件(与摄取端 `MINERU_MAX_IMAGE_BYTES` 默认一致的 5MB 单图上限、四种 MIME 白名单) |
| `denoise_reextract_nb.py` | 去噪重抽一个 notebook(**需先停后端**,单写者) |
| `reextract_notebook.py` | 重抽一个 notebook 的所有 source |
| `compare_kg_dbs.py` | 对比去噪前后的 KG,评估成效 |
| `bench_sqlite_writes.py` | 离线 SQLite 写吞吐**基准**(无 LLM/嵌入);非慢因诊断 |
| `bench_scale_build_paging.py` | scale build 图侧 keyset 分页 / 分页 ANN 喂入的**测量台**(批 3·W4 T-W4-3):`seed`(合成多库语料)/ `explain`(六条改动读的 EXPLAIN ANALYZE,判定 range 续扫 vs 每页重扫+Sort)/ `evidence`(在线无参形 vs 构建分页形的双模 A/B,「不降检索性能」红线证据)/ `build`(分阶段耗时,≤10% 门)/ `rss`(每臂独立子进程测 ru_maxrss 与最大存活数组字节)/ `drop`。**绝不进 CI**:需要专用 `BENCH_POSTGRES_URL`(库名必须含 `_test`)、会写库,只用于复现结论 |
| `stress_launcher_signals.py` | 启动器取消信号**压测**(**不进 CI**,改到 `scripts/extension_services.sh` 的启动轮询、收尾重发 TERM 或收尾经 `$!` 找回刚 fork 的控制器这三处后手动跑):在假检出目录里起真实启动器,在控制器 fork 附近 0–4 ms 内打断,20 s 未退出记为挂住、启动器退出却留下控制器记为泄漏(按精确 pid 清掉)。`--load auto` 每核一个忙循环;`--launchers` / `--shards` / `--runs` / `--seed` 可调,默认 2 启动器 × 4 分片 × 1500 次;退出码 0 未挂住也未泄漏、1 检出挂住或泄漏、2 用法错误或分片失败。`--load auto` 实测:修复版 12000 次挂住 0、泄漏 0;改回阻塞 `wait` 两轮各 12000 次挂住 2 次、4 次(约每 3000–6000 次一次,默认一轮约 85–98% 把握抓到);去掉 `$!` 兜底 400 次泄漏 92 次(必然抓到)。详见 [`docs/development_zh.md`](../docs/development_zh.md#压测脚本) |
| `replay_retrieval.py` | 检索**回归/A-B 对照**：固定问题集跑检索管线出 JSON，`--compare` 逐问题 diff；`--report-run` 才会进入报告 retrieval-run 并真实触发 `CHUNK_FTS_WITH_ANN_ENABLED`，`--summary-only` 输出可回帖的无问题/命中 id 汇总；非慢因诊断。 |
| `kg_goldgen.py` / `kg_goldgen_all.py` | 为测试章节生成 gold KG 草稿 |
| `kg_product_smoke.py` | 用真实产品抽取链路对样例 source 冒烟 |
| `kg_strip_attrs.py` | 一次性迁移:从 gold 草稿去掉 `attrs` |
| `qiefen_cv.py` | LLM 原子选择器的交叉验证评测 |
| `kg_quality_audit.py` | 审计现有库的 KG 抽取质量:类型构成 / 重名率 / 文档频次长尾 / 噪声探针 / 连通性(只读、零 LLM),见下 |
| `kg_findings_rehearsal.py` | 图谱分析「问题清单」的**生产只读演练**(规格 §14③):在一个 PostgreSQL 笔记本上跑产品同一套规则引擎,量出定阈值要看的分布与各阶段耗时/RSS;只读、默认不输出标题和概念名,见下 |
| `auto_memory_stats.py` | 自动用户记忆建议的**只读零内容统计**(规格 §7.1):按信号类 × 状态计数、漏斗(原样采纳 / 编辑后采纳 / 忽略 / 过期 / 待处理)、采纳后 30 天弃用率、后台作业终态分布、回答引用次数(取自 `answers.payload.citations[].memory_id`);只出计数、类别与码,不出标题/正文/记忆 id。`--db <SQLite 文件>` 或 `--database-url <PostgreSQL URL>` 二选一,连接只读;可选 `--notebook-id`、`--since`。判据全文见脚本 docstring |
| `validate_concept_filter.py` | 离线试跑 concept 噪声过滤(无 LLM/不写库) |
| `validate_overmerge_fix.py` | 验证 concept 去过度合并 |
| `shadow_sqlite_to_postgres.py` | 显式 SQLite→PostgreSQL 正向 shadow CLI：`preflight` / `start-forward` / `status` / `verify` / 前台 `worker`；单独设置 `SHADOW_DATABASE_URL` 不会启动同步，且不得与停写 importer 共用目标库，完整 runbook 见 `docs/operations_zh.md` |
| `shadow.sh` | 本机 shadow worker supervisor：按 run/work-dir 做 PID identity 校验并提供 `start/status/stop/restart`；生产也必须保持单 worker |
| `git-cleanup.sh` | 清理「PR 已合并」的本地分支 + worktree:默认 dry-run 预演,`--apply` 执行,`--remote` 连带删远程(保护 master / 当前分支 / `eval` / `backup/*`) |
| `export_reasoning_traces.py` / `analyze_reasoning_trace.py` / `reflect_shadow_rig.py` | 只读轨迹导出、离线统计、Legacy 检索及测试库 Ask/Report，见下 |

### 检索轨迹统计与 Legacy 影子运行

`export_reasoning_traces.py` 只读导出 Ask/Report 轨迹，
`analyze_reasoning_trace.py` 离线聚合不含内容的闭集投影，
`reflect_shadow_rig.py` 提供单一 Legacy 流程的测试入口。
V2、多臂 A/B、`prefix-probe`、`state-probe` 及对应选择参数已删除。

```bash
# 导出必须显式给出连接；不隐式读取 .env，也不修改数据库。
python scripts/export_reasoning_traces.py \
  --database-url "$DATABASE_URL" --reports --out .local/trace-export.jsonl

# 聚合不连接数据库或模型；每项指标分别报告可观察样本数。
python scripts/analyze_reasoning_trace.py \
  .local/trace-export.jsonl \
  --out-md .local/trace-analysis.md --out-json .local/trace-analysis.json

# 先检查计划；dry-run 不连接数据库、不启动后端、不调用模型。
python scripts/reflect_shadow_rig.py --dry-run seed
python scripts/reflect_shadow_rig.py --dry-run --limit 2 ask
python scripts/reflect_shadow_rig.py --dry-run --limit 2 search

# 对已有笔记本只读运行检索（不创建库、不建图、不合成最终答案）。
python scripts/reflect_shadow_rig.py \
  --database-url "$DATABASE_URL" \
  --source-notebook-a "$NOTEBOOK_A" --source-notebook-b "$NOTEBOOK_B" \
  --env-file "$MODEL_ENV_FILE" --out-dir .local/legacy-search \
  --limit 2 search
```

`seed` 在一次性测试库中准备语料和临时后端，支持从 `--source-db-url` 的
`--source-notebook` 只读取得 A 语料，以及从 `--corpus-dir` 取得 B 语料。
测试库连接用 `--database-url`，建库维护连接用 `--admin-url`；已有测试库可用
`--skip-create-db`。`--skip-kg` / `--skip-embed` 用于不调模型的解析冒烟。
`--env-file` 选择模型配置，worktree 通常需显式指向已有配置文件。

`ask` 对测试后端调用完整 Ask，包含检索、答案与引用绑定；`report` 对测试库运行
ReportEngine。`restart` 按 `rig-state.json` 中保存的端口、数据库及模型配置重启
该测试后端；`export` 合并本次测试的结果投影；`teardown` 仅处理本 rig 记录的
测试后端和测试库。写路径保留一次性测试库限制，不能用作生产库写入入口。

`search` 只读使用已有笔记本，在同一个生产检索器上准备意图并执行 plan/reflect。
`--no-intent` 改为由各 run 自行规划；`--only-question`、`--only-cell` 先筛选再应用
`--limit`。`--concurrency` 控制本机并发，SQLite 强制为 1，PostgreSQL 受连接池
容量限制；模型服务的并发容量仍由部署配置决定。取消会结束批次，失败保留失败状态。

普通投影只输出闭集维度、计数与耗时，缺失数据记为 unknown。显式保存的原始轨迹、
意图、答案、引用和 `rig-state.json` 可能含来源信息、模型文本或本机配置，留在
`.local/`，不提交仓库。`--keep-raw-trace` 仅用于需要人工核对的检索批次。
模型与事件日志保持本次目录隔离；日志关联工具保留，不再报告 V2 布局或自评指标。
检索投影写入 `search.jsonl`，报告逐步投影写入 `report-trace.jsonl`；
可选原始检索轨迹位于 `raw/<question_key>_<corpus_cell>_<effort>.json`。
`export` 同时关联本次目录内的模型与事件日志，写入 `calls.jsonl`，展示每次调用的
耗时、重试和已知用量；日志缺失时保留 unknown，没有日志时不生成虚假调用样本。
历史轨迹已有的明确终态优先于 Legacy 推断，不能把旧失败重新解释成模型正常作答。

评估速度时以完整 Ask 墙钟为主，同时核对反思轮数、模型失败与答案事实/限定词/引用。
`search` 只覆盖检索阶段，不能代替端到端答案测试。公共前缀长度是输入结构观测，
没有服务端计数时不能换算缓存命中率，也不能单凭它宣布提速。

### `kg_quality_audit.py` —— 「库里的节点都是些什么」

回答「这个库为什么有这么多节点、其中有多少是噪声」。只读、零 LLM、零写库,可以对
生产库直接跑(服务在跑也没关系)。

```bash
# 不指定 notebook 时先列候选,并选来源最多的那个
PYTHONPATH=backend python3 scripts/kg_quality_audit.py --db .local/silicon_notebook.db

# 指定库 + 加大抽样
PYTHONPATH=backend python3 scripts/kg_quality_audit.py \
  --db .local/silicon_notebook.db --notebook nb-xxxxxxxx --sources 200

# 全量(千万级库很慢)
PYTHONPATH=backend python3 scripts/kg_quality_audit.py --db <path> --notebook nb-xxxx --sources 0
```

报告分三节:①对象类型构成(全量,走索引);②内容分析(默认随机抽 `--sources` 个来源,
报告里会写明是抽样还是全量);③连通性与边标注(对节点子样本,含 relink 补边占比)。
`--no-samples` 只出数字:概念名/命题/公式原文、笔记本名称、以及自定义 `object_type`
(knowhow 投影用的是**用户列名**)一律不打印。

要点:

- **判据直接 import 产品代码**(`app.services.kg.filters` / `app.eval.probes`),不重实现
  —— 否则「现有过滤器拦下多少」会因口径漂移失真。所以必须带 `PYTHONPATH=backend`
  并用后端解释器;缺了会直接报错退出,不会静默降级。
- **只读的准确边界**:产品数据一个字节不动(`mode=ro` + `PRAGMA query_only`)。但 WAL 库
  上 SQLite 仍可能创建/触碰 `-wal`/`-shm`(读最新快照的必需品);服务在跑时这两个文件
  本就存在。它不是「一个文件都不碰」。
- **口径与产品一致**:只统计 `USABLE_STATUSES` 内的对象、`review_status != 'rejected'`
  且**两端都可用**的边 —— 合并/弃用的历史对象、被评审否掉的边、以及指向已合并对端的
  边都不进产品图,算进来会让治理做得越多的库看起来质量越差。被排除的数量单独报出,
  不凭空消失。
- **内存闸是 `--max-objects`(默认 30 万),不是来源抽样**:来源数少于 `--sources` 时
  一个都不会被抽掉,单个来源也可能自己就有几百万对象。触到上限会当场声明,绝不静默。
- **触顶就会有偏,两种模式都一样**:截断留下的是库内顺序前缀而非随机样本;`--sources K`
  只随机化了**来源**,截断仍必然落在某个来源中途(一个来源自己超过上限时尤其明显)。
  两条路径触顶时都会打同一句偏差警告。让结论无偏的唯一办法是**别触顶**:调大
  `--max-objects`,或用更小的 `--sources K` 让抽中的来源都能读完。刻意不做蓄水池 /
  `ORDER BY RANDOM` —— 那要把全表 payload 扫一遍,在千万级目标库上是几十分钟到几小时,
  会让「先抽样快速看一眼」这唯一的使用姿势不成立。取舍是**不消除偏差、但绝不隐瞒
  偏差**,有反向护栏钉住那句声明必须出现。
- **无名/坏 payload 的行照样进分母**:它们恰恰是要暴露的低质量行,单独报数而不是从
  统计里悄悄剔掉。
- **连通性只认本 notebook 的可用对端**:关系的端点列既无外键也无 notebook 归属约束,
  跨库的野边不进产品图,也不计入这里的度数。
- **抽样绝不静默**:每一节都标注口径;DF(文档频次)在抽样下被系统性低估,报告里有明说。
  `--sources` / `--degree-sample` 拒绝负数(手滑写成 `-1` 会被当成「全量」而在大库上
  静默全扫),在打开库之前就报错。
- **全量是真全量**:`--sources 0` 按 notebook 直查、不经 `sources` 表,所以挂来源的、
  不挂来源的(晋升 / Memory→KG 刻意写 `source_id=''`)、以及 `source_id` 指向已删来源的
  孤儿对象(该列无外键约束)一并覆盖。抽样模式走 `sources` 表,后两类抽不到 —— 报告会
  报出它们的数量并说明未纳入。晋升为主的 base 库尤其要看这一段,否则会出现「构成几十
  万行、内容分析近乎空」而看不出原因。
- **边的出处只认标注**:只有 relink 会写 `basis`;没有 `basis` 的边归「未标注」,因为
  knowhow 投影写的 `about` 边也是 `evidence='[]'`,与 LLM 抽取的边不可区分 —— 不替它
  们认领出处。
- 两条已知的判据局限会被自动提示:`is_noise_concept` 的 `len(raw) <= 2` 有丢中文双字
  术语的风险(报告按**风险**措辞,不按已确认的丢失 —— 长度直方图证明不了这件事);
  `probes.claim_degraded` 的动词表只覆盖英文,中文库上该数字无效。

### `kg_findings_rehearsal.py` —— 问题清单的生产只读演练

图谱分析「问题清单」(F1 内容错配 / F2 重复导入 / F3 解析残缺 / F4 未合并同名 / F5 孤立内容)
的阈值只在一个 84 个来源的本机库上标定过。规格 §14③ 的裁决是先按本机初值实现,再拿生产
分布定阈值;这个脚本就是那次**生产只读演练**:在**一个**笔记本上跑产品同一套规则引擎,把
定阈值要看的分布量出来。**只支持 PostgreSQL**,交给生产侧错峰运行。

```bash
# 默认(分布 + 引擎各规则的命中数,不含任何标题和概念名)
PYTHONPATH=backend python3 scripts/kg_findings_rehearsal.py \
  --dsn "$DATABASE_URL" --notebook nb-xxxx --out rehearsal.json

# 带上 chunks 的每段对象数与 S1(种子归一)影响面
PYTHONPATH=backend python3 scripts/kg_findings_rehearsal.py \
  --dsn "$DATABASE_URL" --notebook nb-xxxx --with-chunks --s1-impact --out rehearsal.json
```

| 开关 | 作用 |
|------|------|
| `--dsn` / `--dsn-env` | `postgresql://` URL;缺省读环境变量 `DATABASE_URL`(DSN 不会被打印;SQLite 直接拒绝) |
| `--with-chunks` | 多一次 `chunks` 的 GROUP BY,量 F3b 第三信号「每段对象数」 |
| `--s1-impact` | 多一次概念对象名流:S1 拆开/合并多少旧种子组、「只合不拆」变体的风险合并数、已存的驳回/暂缓决定按 v2 撞种子的对数、找不到当前对象的决定数 |
| `--partition-bench` | 在进程内跑 Louvain / Leiden 分区基准(CPU 分钟级,约 1-2 GB RSS,需要 python-igraph);默认不跑 |
| `--show-samples` | 输出来源标题、概念名和问题明细原文。**那是用户数据**,输出文件按 0600 创建,别外发;默认一概不输出 |
| `--j-floor` | F2 的 J 分布默认再多跑一遍把阈值降到 0.30 的连接(量产品阈值以下的一段);`0.45` 跳过 |
| `--max-candidate-pairs` | F2 候选对生成数上限,默认与产品设置 `KG_FINDINGS_MAX_CANDIDATE_PAIRS` 相同 |
| `--statement-timeout-seconds` | 会话 `statement_timeout`,默认 1200(`0` 不限):流式整表读的计时覆盖整个消费期,服务端默认的 30 秒会掐断它;也不取更大,流式读期间一直持着快照、挡着 vacuum |
| `--out` | 把 JSON 写到文件(0600);缺省打印到标准输出 |

要点:

- **只读**:连接一律 `default_transaction_read_only=on` 且 `conn.read_only = True`,服务端拒绝
  任何写;脚本只发 SELECT(测试逐条断言),大结果集一律 `cursor().stream()`,每个阶段后提交以
  释放快照。
- **同口径**:读流的 SQL 复用产品存储层的片段,行序也一样(`ORDER BY kr.id COLLATE "C"`,
  节点下标因此与产品逐字一致);规则与分布调引擎的纯函数,种子归一调 `concept_seed_v1/v2`,
  不重实现。`backend/tests/test_kg_findings_rehearsal.py` 钉住这条:产品 SQL 的 FROM 起的
  文本漂移、引擎内部函数改名改签名都会让它红。
- **成本**:一次关系流(服务端先排序)、一次对象流、一次 concept_clusters 名字流,各是该笔记本
  的整表扫描;随后是引擎的 CPU 和有界的点查轮。点查直接发产品 store 的语句
  (`kg_finding_member_name_rows` 与样例名那条读),按 canonical 每批至多 500 个、走 canonical 与
  主键索引,一轮一条而不是每个键一条;不带 `--show-samples` 时样例名一条都不查(F4 / S1 的可见
  名仍要查,它们决定计数)。`engine.member_seed_statements` / `engine.lookup_name_statements`
  记下实发的语句数。`phases` 标出哪些阶段是产品也要付的成本
  (`product_cost: true`)、哪些只是演练自己的测量;`4b_snapshot_for_distributions` 起的 RSS 含
  一份 tally 快照(约每个概念对象 8 字节),读产品内存成本时请扣除。
- **输出**:一份 JSON,含 `graph` / `objects` / `concepts`(通用概念界要看的 df 分布)/
  `f1`..`f5`(分布与阈值敏感度)/ `engine`(产品那遍的各规则状态与逐条数字证据,无标题)/
  `s1_impact` / `partition_bench` / `phases` / `notes`。
- **出错**:连接或查询失败时 stderr 只有一行固定提示加异常类名(退出码 3),驱动自带的文本
  (服务器地址、socket 路径、SQL 片段)一概不输出;阶段进度行只有阶段名、耗时与 RSS。

---

### `auto_memory_stats.py` —— 只读系统记忆建议统计

```bash
python scripts/auto_memory_stats.py --db .local/silicon_notebook.db
python scripts/auto_memory_stats.py --database-url "$DATABASE_URL" --notebook-id nb-xxx --since 2026-10-01
```

两个数据库参数二选一；脚本只读、零模型，不输出正文或记忆 id。JSON 包含按信号 / 状态计数、
采纳 / 忽略 / 过期漏斗、成熟的弃用观察队列、作业 outcome / 原因码及回答引用卡计数。
未形成引用卡的检索命中和已删除记忆的历史无法追溯；SQLite `--since` 回答时间过滤的混合
时区边界也有已登记限制。口径、运行排查和限制见[自动记忆建议运维](../docs/operations_zh.md#自动记忆建议运维)，
默认预算与算法数值见[产品契约](../docs/product-and-api_zh.md#自动用户记忆建议)。

## 常见坑
- **后端无 `--reload`**:改了 `.env` 或后端代码,必须 `backend.sh restart` 才生效。
- **必须用对的 Python**:没装依赖的 `python` 会 `ModuleNotFoundError`。设 `PYTHON_BIN` 或激活对应环境。
- **`:8000` 起错服务** → 前端 `/api/notebooks` 404、notebook 看似消失。`backend.sh status` 一查便知,`restart` 修复;数据始终在 `.local/silicon_notebook.db`。
- **多 worktree / root 共用一个库**:`.local` 在仓库根;从 worktree 手敲 uvicorn 可能连到 worktree 自己的空 `.local`。用 `backend.sh`(它固定指向仓库根)最稳。
