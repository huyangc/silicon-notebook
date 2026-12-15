# 部署与配置

[返回 README](../README_zh.md) · [English](./deployment-and-configuration.md)

本文是源码 checkout 的详细部署与配置参考。最短本地路径见仓库根 README；离线部署包目标机说明见 [packaging/DEPLOY.md](../packaging/DEPLOY.md)。

## 部署

silicon-notebook 以两个进程运行——FastAPI 后端 + Next.js 前端——并由 `DATABASE_URL`
选择唯一 repository。PostgreSQL 16 是默认部署选项，当前开发和生产环境均使用 PostgreSQL；
部署前准备可访问的数据库，并显式设置 `DATABASE_URL`。SQLite 作为无需数据库服务的可选后端长期保留并受支持
（2026-10-19 产品决定），支持范围是离线、单机与测试，见 3.1 节。
两种后端均不要求 GPU 或本地模型服务。LLM、嵌入和 rerank 仍只通过 URL 服务访问；MinerU 则独立支持
远端 HTTP（`MINERU_MODE=http`）、同机隔离子进程（`MINERU_MODE=cli`）或 PyMuPDF4LLM 回退
（`MINERU_MODE=off`）。未配置模型服务或 MinerU parser 时，整条管线以确定性回退离线运行。

### 前置条件

- **Apple Silicon 上的 macOS 14+，或 glibc ≥ 2.28 的 Linux x86_64/aarch64。** 若干锁定的包
  在更低的平台上没有 wheel：onnxruntime 1.31.0 只有 `macosx_14_0_arm64` 与 `manylinux_2_28`
  wheel、没有源码包；igraph、PyMuPDF、pymupdf-layout 也从 `manylinux_2_28` 起步。不支持
  Intel Mac（onnxruntime 完全没有可用 wheel，cryptography 也得从源码编译），也不支持
  Windows；Windows 请在 WSL 中运行。
- **Python ≥ 3.13**——SQLite 写锁的公平性依赖 CPython 3.13 中 `threading.Lock`（由
  `PyMutex` 支撑）的交接语义；更低版本会静默退化为抢占式（barging），写者饿死无声
  重现（见 `backend/app/repositories/sqlite/database.py`）。
- **Node.js 26** 与 npm——唯一支持的大版本，钉在 `.nvmrc`；`frontend/.npmrc` 的
  `engine-strict` 让 `npm ci`/`npm install` 拒绝其他大版本
- **git**
- 默认部署需要可访问的 **PostgreSQL 16** 数据库；扩展前置条件见 3.1 节。
- **C/C++ 工具链**——`hnswlib` 0.8.0 只发布源码包,pip 每次都要本地编译它:请装 Xcode
  Command Line Tools(macOS)或 `build-essential`(Debian/Ubuntu)。在上面支持的平台上,
  其余锁定的包都从预编译 wheel 安装。

### 1 · 安装

```bash
git clone <repo-url> silicon-notebook
cd silicon-notebook

# 后端 —— 装进一个隔离的 Python 环境
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
# 带哈希锁定的运行依赖（见 docs/development_zh.md「Python 依赖」）
python -m pip install --require-hashes -r backend/requirements.txt

# 前端
( cd frontend && npm install )
```

### 2 · 配置

```bash
cp .env.example .env
mkdir -p .local
cp model-services.example.toml .local/model-services.toml
```

`MODEL_SERVICES_CONFIG` 指向部署者维护的 TOML。编辑其中的 `[services]` 与
`[bindings]`，为每个物理服务设置 `max_concurrency`，并只把 `api_key_env` 引用的密钥
写入 `.env`。删除配置路径或把它置空，会明确进入确定性离线模式（仅关键词检索，无模型
抽取/作答）。用户不能提供或覆盖模型凭据、端点、模型名和容量。

`ASK_POST_COMPLETION_EXTENSION_TIMEOUT_SECONDS` 治理内部的 Ask 终态后扩展点。
超时是协作式的：已经进入同步 callback 的工作不会被遗弃，deadline 之后的后续
contribution 则不再启动。精确默认值与校验范围只在 product/API 合同登记。

`REPORT_POST_COMPLETION_EXTENSION_TIMEOUT_SECONDS` 独立治理 Deep Report 的终态后
observer，不借用 Ask 预算。其语义同样是协作式：已开始 callback 安全完成，deadline
后不再启动后续 report contribution；并且只在持久 `done` CAS 成功后运行。精确默认值
与范围只在 product/API 合同登记。

如果供应商要求固定的核采样值，chat 服务可选配置 `top_p = 0.95`（或 `0` 到 `1` 的
其他有限数值）。该服务级值覆盖所有已绑定 workload 的调用默认值，并同时用于真实请求和
响应缓存键；省略字段则保留历史的逐调用行为。embedding 与 rerank 服务不允许配置
`top_p`。

后端会监视非空的模型服务 TOML，文件变化通常在约 2 秒内生效。watcher 会先连续两次
观察到同一变更签名，解析后再复核读后签名仍相同，才原子发布，避免原地 truncate/write
保存过程中发布移动快照。空或仅含注释的已配置 TOML 在 reload 中按非法版本拒绝；明确
进入离线模式须清空 `MODEL_SERVICES_CONFIG` 并重启。显式强制 reload 会跳过两次观察，
但仍做读后复核。新调用使用新 registry 与 runtime 代际，已提交调用继续在原代际完成。
文件暂时缺失、只写了一半或配置非法时，不会清空线上配置；后端保留上一份有效 registry，
并对稳定的非法文件版本记录不含凭据的诊断。修正并再次保存即可触发下一次 watcher 尝试。仅修改 `.env` 中
的密钥不会被监视；修改引用密钥后需要重启后端，或再保存一次 TOML。`MODEL_SERVICES_CONFIG`
路径本身在启动时选定，因此从 `.env` 删除或改换路径也仍需重启。

- **嵌入维度**——`EMBED_DIM` 必须等于所绑定 embedding 模型的输出维度。可选
  `EMBED_RUNTIME_DIM`（默认 `0`=关）把相似度空间截断到前 N 维 + re-normalize（MRL），
  使进程内矩阵 / ANN 内存约 `EMBED_DIM/N`× 缩减,而库内原生向量保留为真相源。开关它需
  重建 scale 索引,见 [docs/runtime-dim-truncation-runbook.md](./runtime-dim-truncation-runbook.md)。
  **切勿改小 `EMBED_DIM` 来降维** —— 那会把全部存量向量当异维丢弃。
- **PDF 高保真**(可选)—— 一个 MinerU 端点，见[用 MinerU 解析 PDF](./operations_zh.md#用-mineru-解析-pdf)；
  保持 `MINERU_MODE=off` 则走本地 PyMuPDF4LLM 版面/Markdown 兜底。
- **所选来源 PPR shadow 开关**——`SOURCE_SUBGRAPH_PPR_ENABLED` 只控制冻结的所选来源
  snapshot 内部稀疏 PPR producer，默认为不可见 Shadow 观测启用（`true`）。它与 `GRAPH_PPR_ENABLED` 相互独立：
  关闭它不会影响历史全范围 PPR、局部图原语、直接检索或受保护 baseline 通道。只有下述
  所选来源激活门运行在 shadow/active 时，它才会成为候选生产者。
- **超大来源图伴生产物**——`SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED` 让 scale
  rebuild/fold 额外发布按来源直接寻址的 CSR 伴生产物；`SOURCE_PARTITIONED_PPR_ENABLED`
  允许内部 shadow consumer 读取它。两者默认均为 `true`，并可独立回滚。只开 consumer
  而没有 identity 匹配的伴生产物时返回 capability unavailable，绝不回退整图遍历。
  `SOURCE_PARTITIONED_PPR_MAX_ITERATIONS` 限制请求期稀疏迭代，partition 发布复用既有
  `SOURCE_SUBGRAPH_MAX_*` 行数护栏。Ask/深度报告只能通过共用激活门消费；伴生产物
  不可用只产生局部降级原因，绝不授权整图回退。
- **所选来源 rollout 质量门**——active mode 只能读取配对评测命令生成且验证通过、
  不含正文的 attestation。摘要只做完整性检查，不是授权签名：输入与输出必须放在部署
  自己控制的受信工件路径，并用 `SELECTED_SOURCE_GRAPH_EXPECTED_CORPUS_SIGNATURE` 与
  `SELECTED_SOURCE_GRAPH_EXPECTED_MODEL_JSON` 钉住期望语料和模型。运行模式默认为不可见 `shadow`；
  它不进入公开 API payload、轨迹、stream 或 UI，也是唯一可以没有批准 attestation 的模式。`allowlist`、稳定 hash
  `rollout` 与 `on` 都从受信路径读取证明，任何不匹配 fail closed。Ask 与深度报告共用此门。

`.env.example` 是常用部署选项与密钥槽位的精简起点；`model-services.example.toml` 是
服务、绑定与容量模板。未列入示例的高级覆盖项仍然受支持；分类与使用方式见下方[配置](#配置)。

#### 从旧版逐角色 `.env` 升级

已有部署可把废弃的 `OPENAI_COMPAT_*`、`KG_LLM_*`、`EMBED_*`、`RERANK_*`
配置转换为系统统一配置：

```bash
# 默认只预览：读取 .env，不写任何文件。
python scripts/migrate_legacy_model_env.py --env .env --context-window general=131072 --max-output-tokens general=32768

# 检查服务列表和推算容量后，生成 TOML，并只改写 .env 中由脚本管理的模型字段。
python scripts/migrate_legacy_model_env.py --env .env --context-window general=131072 --max-output-tokens general=32768 --apply
```

应用迁移前会备份 `.env`，并把当前文件及所有含密钥的备份权限收紧为 `0600`；密钥会
保留在新命名的 `.env` 槽位中，不会写入 TOML，也不会打印到终端。脚本保留旧版角色
回退关系，并把 endpoint/model/key 完全相同的角色
合并为同一个物理服务。初始容量由旧的 `KG_EXTRACT_WORKERS`、`KG_ASK_RESERVE` 和
`EMBED_CONCURRENCY` 推算，仅作为迁移初值，必须按服务商的真实物理容量复核。可重复传入
`--max-concurrency general=20 --max-concurrency embedding=4` 覆盖推算值。安装流程生成且
尚未改动的示例 TOML 可直接替换；其他已存在的 TOML 应先检查，仅在确认替换时使用
`--force`。被替换的文件都会先备份。

**远程访问——浏览器在另一台机器上**(不是服务器),所以**不能用 `localhost`/`127.0.0.1`**
(那在每个访客自己机器上解析,连不到服务器)。

**单台同机部署推荐(同源反代):** Next.js 前端把 `/api/*` 转发到本机后端
(`frontend/next.config.mjs`),浏览器只跟前端同源通信。前端用相对的 `/api` 即可——
**免 CORS、后端无需对外暴露**:

```bash
# frontend/.env.local (NEXT_PUBLIC_* 构建期烘焙 → 改后要重新 build)
NEXT_PUBLIC_API_BASE_URL=/api
```

后端可留在 `127.0.0.1:8000`(反代在本机转发),只需前端端口对外可达。后端不在
`127.0.0.1:8000` 时用 `BACKEND_PROXY_TARGET` 覆盖。

被转发的请求连不上上游、或连接中断、超时时,前端进程会写一行
`Failed to proxy <上游地址>` 日志并附上错误摘要,随后把同一份摘要单独再写一次。
这个地址只保留上游的协议、主机和端口(`http://127.0.0.1:8000`),用来判断是哪个上游
出了问题。路径、查询串和片段、以及转发目标里的凭据都不会写入:查询串里带着用户输入的
内容(例如检索词),路径里带着分享口令和邀请口令,而口令本身就是凭据,转发目标自带的路径
前缀则属于部署配置。错误摘要只包含错误名、错误码、失败的系统调用、对端地址和端口
(`{ name: 'Error', code: 'ECONNREFUSED', syscall: 'connect', address: '127.0.0.1', port: 8000 }`);
错误的消息文本、调用栈和其它数据都不会写入,因为上游返回的畸形响应可能挂在错误对象上。
要知道具体是哪个请求,看上游自己的日志。前端在服务进程启动时
套用这一处理(`frontend/instrumentation.ts`),开发模式、`npm run start` 和离线包都一样。

**可选——把 auto-canvas 配套服务挂在 `/canvas` 下:** `CANVAS_PROXY_TARGET` 默认不设。
不设或设为空时不增加任何转发规则:前端只转发 `/api/*` 和 `/mcp`,与上文完全一致,本段
其余内容都不适用。设置后,Next.js 还会把 `/canvas` 和 `/canvas/*` 同源转发给同一台机器上
以 silicon-notebook 整合模式运行的 auto-canvas 服务。

- 取值必须是 `http://` 或 `https://`,主机写成 `127.0.0.1` 或 `localhost`,端口可选,例如
  `http://127.0.0.1:4310`。末尾的单个 `/` 会被去掉;不接受路径、查询串、片段和凭据,也不
  接受 IPv6 写法 `http://[::1]:4310`。其他取值是错误,不会被忽略:前端构建、开发服务器启动
  和 `next start`(`npm run start` 使用它,无论是否设置 `SKIP_BUILD=1`)都会直接失败。目标
  只能是回环地址上的配套服务,因为它向本站来源提供页面代码,并会收到已登录用户的
  bearer token。
- 与 `BACKEND_PROXY_TARGET` 一样,该值在前端构建时写入。运行时改成另一个合法取值无效;
  修改后必须重新构建前端。离线包在目标机上不会读取它。
- 请求转发到私有的上游挂载点 `<目标>/@notebook/canvas/…`,只有整合模式的 auto-canvas 应答;
  挂载点和 `/canvas` 前缀都不可配置。路径中含有 `.` 或 `..` 路径段、反斜杠,或编码形式的
  `%2e`、`%2f`、`%5c` 的请求不会被转发。路径中含有控制字符或空格的请求同样不转发,无论是
  原始字符还是转义(`%00`–`%20`、`%7f`):URL 解析器会删掉或裁掉其中一部分,而 auto-canvas
  的路径从不含这些字符(自由文本只走查询串),所以规则把它们全部拒绝。
- 对外入口地址是不带末尾斜杠的 `/canvas`;`/canvas/` 会重定向到它。
- 启用规则而配套服务未运行时,只有 `/canvas` 下的请求失败。笔记本页面、`/api/*` 和 `/mcp`
  不受影响。每个失败的请求按上文所述记录:只有配套服务的协议、主机、端口和错误摘要,
  不含请求的路径和查询串。
- 这两条规则依赖 Next.js 的路径匹配和末尾斜杠重定向行为。Next.js 依赖升级(含补丁版本)
  之后,都要重跑 auto-canvas 的整合联调(它的「阶段 T」,在 auto-canvas 仓库维护)。
- auto-canvas 依赖 notebook 的两项合同,改动其中任何一项都需要那边同步修改:浏览器
  `localStorage` 键 `silicon_notebook_token`(`frontend/app/auth-session.ts`),以及
  `GET /api/me` 的 `id`、`display_name`、`role` 字段。
- 路径限制反过来依赖上游的一项合同:上游先把请求目标按 URL 解析,之后才做百分号解码,
  并且对路径最多解码一次。先解码再解析、或解码两次的上游,可能把被转发的路径读成挂载点
  之外的路径。

**用 `http://<IP>:3000` 访问是受支持的部署,但它不是浏览器的 Secure Context:** 浏览器只在 HTTPS 或
`localhost` 下暴露 `crypto.randomUUID`、`navigator.clipboard`、Service Worker 等 API。产品代码对这些一律
带退路(id 走 `newClientRequestId()`、复制走 `copyTextSafely()`,见 `docs/development_zh.md`),所以功能
不受影响;但 HTTP 下复制走的是隐藏文本框的旧式路径,个别浏览器策略可能拒绝。面向多人长期使用时建议在
前面加一层 TLS(反向代理终止 HTTPS 即可,前端与后端都不需要改配置)。

**另一种——前后端在不同 host(双 origin 直连):** 把前端指向后端可达 URL,并在后端放行前端来源:

```bash
# frontend/.env.local (构建期烘焙)
NEXT_PUBLIC_API_BASE_URL=http://<backend-host>:8000/api
# 后端仓库根 .env — 逗号分隔的允许来源;不能用 `*`(开了 credentials)
SILICON_NOTEBOOK_CORS_ORIGINS=http://<frontend-host>:3000
```

再让 uvicorn 加 `--host 0.0.0.0`(或 `BACKEND_HOST=0.0.0.0 npm run dev`)使 API 对外可达。

### 3 · 运行

不需要手工 schema 步骤——首次启动时后端会迁移当前选中的 SQLite 或 PostgreSQL 数据存储，
并创建 `.local/storage` 与 `.local/logs` 目录，只 seed 本地用户。后端务必**不带 `--reload`**:reload 重启会杀掉
进行中的抽取后台任务,让上传卡在 `extracting`。

只有后端启动和显式的 `bash scripts/cli.sh database migrate --confirm-service-stopped`（须停服、从不 seed）
会迁移 schema。其余命令行工具——`batch_ingest.py` 以及其它维护、回填、评测、诊断命令——都是 schema guest：
从不迁移、从不 seed（因此不会改写 admin 密码）；库不是本构建的 schema（包括后端从未建过的库）时以退出码 3
拒绝，提示同时给出原因和解决办法。首次离线导入前先启动一次后端；升级后做离线维护前先启动一次
（或运行 `database migrate`）。细节见[运维文档](./operations_zh.md#schema-归属只有服务和-database-migrate-迁移)。

所有相对路径(数据库、存储、日志、`.env`)都在**代码里锚定到仓库根**,与启动脚本
`cd` 进哪个目录无关——启动目录从此不重要。后端首行日志会打印解析后的绝对路径
(`paths: db=... storage=... log_dir=...`),不确定某次启动到底用的哪个 `.local/`
时看它即可。离线 CLI(`scripts/batch_ingest.py`)与下面两种服务启动方式,解析到的
都是同一个仓库根 `.local/`。

**启动脚本要求仓库根存在 `.env`**(`npm run dev` / `npm run start`):缺失时直接报错
退出,而不是悄悄用空白默认值启动;如果发现改名残骸(如 `.env.local`)会点名提示改回
——注意 Next.js 自己打印的「Environments: .env.local」只代表**前端**读到了它,后端只读
`.env`。后端进程启动时也做同样检查(仅当存在残骸文件才硬报错;单纯缺 `.env` 只告警并
照常启动,全新 checkout 与容器纯环境变量部署不受影响)。纯环境变量部署可设
`ALLOW_NO_ENV_FILE=1` 显式跳过。

```bash
# 开发 —— 前后端一起，Ctrl+C 停止
npm run dev
```

`npm run dev` 与 `npm run start` 使用相同的端口配置：根 `.env` 中的 `PORT`
控制后端（默认 `8000`），`FRONTEND_PORT` 控制前端（默认 `3000`）；未设置或为空
时使用默认值。两者都先加载根 `.env`，其中的赋值会覆盖同名的继承环境变量；
`.env` 未赋值的变量可由进程环境提供。例如，同机部署可在根 `.env` 中设置：

```dotenv
PORT=8100
FRONTEND_PORT=3100
NEXT_PUBLIC_API_BASE_URL=/api
BACKEND_PROXY_TARGET=http://127.0.0.1:8100
```

`BACKEND_PROXY_TARGET` 不会随 `PORT` 自动变化，使用同源反代时必须同步修改。
若使用浏览器直连后端的绝对 `NEXT_PUBLIC_API_BASE_URL`，则同步修改该 URL 的端口，
并在后端的 `SILICON_NOTEBOOK_CORS_ORIGINS` 中允许新的前端来源。
改配置前先停止旧进程，再重新启动；开发模式重新启动即可，生产模式修改代理目标
或公开 API 基址后必须重新构建前端（不要设置 `SKIP_BUILD=1`）。

```bash
# 生产 —— 先 build 前端,再同时提供两个服务(后端单进程)
npm run start

# 停止前后端(可从任意终端执行,无需回到 start 进程 Ctrl-C)
npm run stop

# 重启生产服务（停止成功后再启动）
npm run restart
```

`npm run start` 调用 `scripts/prod.sh`:先用
`python -m pip install --require-hashes -r backend/requirements.txt` 把带哈希锁定的
后端依赖安装到 `PYTHON_BIN` 所在环境（每个包都换成锁里的精确版本，哈希不符的文件
一律拒装），再用 `npm ci --prefix frontend` 按 lockfile 重建前端依赖树。然后在前台
完成 `next build`，并用 `nohup` 且脱离标准输入的方式后台启动
`next start` 与单 worker Uvicorn，两者日志都落在 `.local/logs/`。
两个脱离 terminal 的进程拉起后，`npm run start` 立即退出，不轮询后端 readiness
或前端 HTTP；运维方需自行校验 `/api/ready` 和前端。两个子进程完成交接前若被中断，
脚本会同时发 SIGTERM，最多等待 `START_CLEANUP_GRACE_SECONDS`(默认 10 秒)，
对残留进程发 SIGKILL 并 `wait` 回收；等待期间再次中断会立即 SIGKILL 残留进程，配套服务
仍照常停止（见[运维文档](./operations_zh.md)）。环境需要
`ss` / `lsof` / `fuser` 之一；目标端口已被占用时会在安装依赖前拒绝，
即使当前用户看不到监听器 PID 也不例外，避免新进程绑定失败后仍由旧服务占着端口。
后台服务用 `npm run stop` 停止。
已同时预装两端依赖的镜像可设 `SKIP_INSTALL=1`；该模式下若缺少
`frontend/node_modules/.bin/next`，仍会在 build 前直接报错，不会带病继续。

后端依赖安装可能留下依赖冲突却不阻断启动：把包换成锁定版本后，若破坏了同一环境里其他已装
包的要求（典型是部署插件想要某个共用包的更新版本），pip 会打印
`ERROR: pip's dependency resolver does not currently take into account all the packages that are installed…`
以及若干行 `… requires …, but you have … which is incompatible`，但退出码仍为 0，
`npm run start` 照常继续。用 `"$PYTHON_BIN" -m pip check` 检查环境（有冲突时退出码 1，
每条坏掉的要求一行），再去修插件的依赖范围或锁文件；修好之前可以用
`SKIP_INSTALL=1 npm run start` 临时跳过重装，环境保持现有版本启动。

启动后端之前，`npm run start` 会用与 `pack.sh` 相同的 `scripts/build_release_manifest.py`
在仓库根目录重新生成 `release-manifest.json`，因此「`git pull` + `npm run start`」的部署方式
也会弹出应用内的「系统已更新」提示。它要求检出是 `master` 的**完整(非浅克隆)克隆**；版本串
为 HEAD 的提交日期加短 sha。与打包不同，这里生成失败(浅克隆、说明文件头缺失或不合法或文件名不合规、
没有 git、检出不是仓库根目录)只会警告并删除旧清单——服务照常启动，只是不弹更新提示。

设 `SKIP_BUILD=1` 可复用已构建好的 `frontend/.next`(如预构建镜像场景)。可用
`BACKEND_HOST` / `PORT` / `FRONTEND_PORT` 覆盖监听地址/端口。后端默认只监听
`127.0.0.1`；显式绑定非 loopback 地址时必须配置非默认
`SILICON_NOTEBOOK_ADMIN_PASSWORD`，否则启动直接失败。

部署 Agent MCP 时，把 `MCP_PUBLIC_URL` 设为客户端真正可达的 `/mcp` 精确地址。该值同时用于
MCP transport metadata，以及新签发 token 旁所链接的匿名机器说明
`GET /api/agent-mcp/onboarding`。公网还必须设置 `MCP_REQUIRE_HTTPS=1`；接入说明链接本身绝不携带
bearer token。由于该值会进入 Agent 指令正文，启动会拒绝 userinfo、query、fragment、非精确
`/mcp` path，以及空白/控制符/反引号。

同机 Nginx → Next.js → FastAPI 部署时，Next.js 还会把公开的 `/mcp` 直接转发到
`${BACKEND_PROXY_TARGET}/mcp/`。在根 `.env` 设置
`MCP_PUBLIC_URL=https://notebook.example.com/mcp`（不带末尾斜杠）和
`MCP_REQUIRE_HTTPS=1`，保留 `BACKEND_HOST=127.0.0.1`、`PORT=8000`，并设置
`NEXT_PUBLIC_API_BASE_URL=/api`、`BACKEND_PROXY_TARGET=http://127.0.0.1:8000`、
`FRONTEND_PORT=3000`。Nginx 将所有路径转发到 `http://127.0.0.1:3000`，保留
`Host`、`Authorization`、`X-Forwarded-Proto`，并关闭流式响应的缓冲和缓存。
公网只需开放 Nginx 的 80/443，关闭 3000/8000 的公网入站。Next.js 代理空闲超时为
300 秒，Nginx 的读取超时应至少同样宽裕；这是空闲超时，不是工具调用的总时限。
修改转发目标或公开 API 基址后需重新构建前端。客户端使用公布的精确 `/mcp` 地址，
转发时才补后端需要的末尾斜杠，不需要客户端重定向。仅可信内网的纯 HTTP 部署可改用
`MCP_PUBLIC_URL=http://notebook.example.com/mcp`、`MCP_REQUIRE_HTTPS=0`；这会放宽
Host/Origin 校验，并明文传输 token。

Agent 的 `ask` / `get_ask` 可以用 `delivery="link"` 把回答发成限时匿名链接（见[产品与 API](./product-and-api_zh.md)
的 MCP `ask` 一节）。要启用它，必须设置 `PUBLIC_WEB_BASE_URL`，即读者浏览器能打开的**前端**公开地址，链接为
`${PUBLIC_WEB_BASE_URL}/c/<token>`。服务端**不会**从请求头（`Host`、`X-Forwarded-*`）推导它：这些头来自客户端或
中间代理，可被伪造，据此拼出的链接可能指向别的站点；也无法保证 MCP 请求走的入口与读者能访问的入口是同一个。
它允许 `http`（生产前端常是 `http://<IP>:3000`）和 `https`，可以带子路径（如
`https://example.com/notebook`），末尾斜杠会被去掉；带 userinfo、query、fragment、空白或控制符时启动失败。
**未配置时** `delivery="link"` 返回 `unavailable`，其余功能不受影响。另有三个可选配置：
`MCP_ANSWER_LINK_TTL_HOURS`（默认 168，范围 1–720，是 `link_ttl_hours` 的缺省值与上限，超过上限的请求被拒绝而
不是被钳制）、`MCP_ANSWER_LINK_GRACE_HOURS`（默认 168，范围 0–720，过期后保留多久：期间读者看到 410「已过期」，
之后才会被签发时顺带的清扫删除，之后变回 404）与 `MCP_ANSWER_PREVIEW_MAX_CHARS`（默认 300，范围 40–2000，
纯文本摘要的字数上限）。每个 token 还需在「Agent 接入」页单独打开「允许签发限时回答链接」。

`PUBLIC_SHARE_EVIDENCE_MAX_CHARS` 限定每条公开原文及其上下文的字符数，默认值与有效范围
由[产品/API 参考](./product-and-api_zh.md#分享原文快照与保存到笔记本)维护。这是高级配置，适用于新发布的会话、报告及 MCP 限时回答链接的
证据快照，不扩大旧链接的公开范围，也不改变模型输入截断配置；引用卡会披露上下文截断。
保存副本沿用普通来源上传大小及笔记本来源数量护栏。

生产诊断支持的目标形态是 Ubuntu 24.04 上按上述 `npm run start` 启动、只含一个
Uvicorn worker 的普通部署。若部署疑似卡住，请保持服务运行，并在**卡顿正在发生时**
采集事故；见[生产事故即时采集](./operations_zh.md#生产事故即时采集)。先重启会丢掉命令需要关联的
活跃请求、锁、进程与线程栈证据。

`npm run stop` 调用 `scripts/stop.sh`:停掉正在监听后端 `PORT` 与前端 `FRONTEND_PORT`
(缺省 `8000` / `3000`)的进程。它与 start 一样先 source 仓库根 `.env` 解析端口,所以若
你用自定义 `PORT` / `FRONTEND_PORT` 启动,停止时也传同样的值。脚本先发 `SIGTERM`,等待
后再对残留进程 `SIGKILL`;没有服务在跑时是空操作。定位监听进程优先用 `ss`(Ubuntu/Linux
的 iproute2 基础包自带),回落 `lsof`(macOS 默认有)再回落 `fuser`——三者至少有其一即可。

> **一次性迁移注意**——如果你此前用 `npm run dev`(或手动 `cd backend && uvicorn ...`)
> 在路径锚定上线之前的版本启动过,数据可能落在 `backend/.local` 而非仓库根的
> `.local`。升级后二选一:①合并进去(在仓库根执行 `mv backend/.local/* .local/`,先
> 检查有无冲突);②用绝对路径 env 显式保留原位置
> (`SILICON_NOTEBOOK_STORAGE_DIR=/abs/path/storage`、
> `DATABASE_URL=sqlite:////abs/path/silicon_notebook.db`——绝对 sqlite 路径注意四条
> 斜杠)——绝对路径的 env 值永远原样尊重,不会被重新锚定。

### 3.1 · 选择 SQLite 或 PostgreSQL

`DATABASE_URL` 是唯一 active backend 选择器，接受 `sqlite:///...`、
`postgresql://...` 和会被规范化的旧别名 `postgres://...`。不支持的 scheme、建连、
migration 或 warmup 失败都 fail closed，不会回落到另一数据库。`SHADOW_DATABASE_URL`
不会选择 active backend，单独设置也不会启动同步；只有显式 forward-shadow CLI 会读取它。
`SILICON_NOTEBOOK_SYNC_ENV` 是另一个独立的配置项，给本部署在**跨环境笔记本同步**里
命名（如 `prod-shanghai`），供 `scripts/cli.sh sync export/import/status` 使用；详见
[运维文档](./operations_zh.md#跨环境笔记本同步)与[同步设计文档](./incremental-sync-design.md)。
它只是 `export` 的默认 `source_env`，其余场景不生效。`SILICON_NOTEBOOK_SYNC_KNOWHOW_HISTORY`
（默认 `false`）只被同一 CLI 的 `export` 读取：为 true 时包里同时带 Knowhow 编辑历史
（`knowhow_milestones`/`knowhow_changes`）；为 false 时只带表的当前态，目标端已有的历史保持不变。
对一个一直收着不带历史的包的目标环境把它打开后，需要对该目标跑一次 `sync export --full` 才能把历史
完整带过去（见同步设计文档 §11）。

```dotenv
# 开发和生产的默认部署；替换为实际连接信息
DATABASE_URL=postgresql://silicon_app:change-me@127.0.0.1:5432/silicon_notebook

# 可选 SQLite 后端；替换上面的 PostgreSQL URL
# DATABASE_URL=sqlite:///.local/silicon_notebook.db

# DATABASE_URL 仍为 SQLite 时可选的单向影子目标
# SHADOW_DATABASE_URL=postgresql://silicon_shadow:change-me@127.0.0.1:5432/silicon_notebook_shadow
```

默认部署选项与未配置时的代码兜底不同：完全省略 `DATABASE_URL` 时，`Settings` 仍使用
`sqlite:///.local/silicon_notebook.db`。开发和生产环境显式配置 PostgreSQL；`.env.example`
也采用这一部署选项。

SQLite 的支持范围：离线（无数据库服务的本地或打包部署）、单机（一台机器、一个服务进程）和测试。
功能与 PostgreSQL 相同，但同一时刻只有一个写者，没有 advisory lock 那样的跨进程协调锁（只有 `BEGIN IMMEDIATE` 写入围栏）。多用户生产部署和大库应使用
PostgreSQL：离线 scale 索引构建（`scripts/cli.sh scale`）只支持 PostgreSQL，SQLite 部署只能在服务进程内构建；
热路径与检索索引构建、PostgreSQL 热路径诊断也只针对 PostgreSQL。两个后端逐项的能力差异见
[架构文档](../architecture.md#222-双后端长期并存与能力对等矩阵)。

PostgreSQL 必须使用 UTF-8，并把 `pg_trgm` 安装在 `public`。数据库 owner 可让 migration
0001 创建，也可由 DBA 预装；同名扩展位于其他 schema 时会被拒绝。自 schema v42 起，
`public` 下的 `btree_gin` 按同样条款成为先决条件：迁移 0042 在迁移角色有权限时自动创建
（trusted 扩展仍需要库上的 CREATE），否则带着「先预装再重试」的明确指引失败——DBA 预装的
`public.btree_gin` 与 pg_trgm 一样直接满足。向量存为 float32
`bytea`，不需要 pgvector。生产仍保持单 backend worker（`--workers 1`）。

大型 PostgreSQL 数据库还应建立两条 notebook-aware
词法索引。以 database owner 运行时，运维工具可创建该扩展；默认只检查，只有 `--apply`
才改数据库：

```bash
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py --apply
```

这些索引刻意采用在线运维发布，而不塞进启动 migration：在数百万行活表上建立 GIN
会消耗显著 CPU、I/O、临时磁盘和时间。缺少索引时应用结果仍正确，但常见词可能先扫描
全库 trgm 命中再按 notebook 过滤，最终撞 statement timeout。监控、上线和回退步骤见
[运维文档](./operations_zh.md#postgresql-notebook-aware-词法索引)。

已有数据的 PostgreSQL 库还应在线建好热路径修复索引（批 1 六组共八条 + 批 2 两条：payload 搜索 GIN 与体检 H5 部分索引 + 批 3 一条 keyset 覆盖索引 + 批 4 三条来源检索 trgm 索引 + 批 5 三条删除作业化 FK/keyset 索引 + 批 6 三条代次化簇索引接替者(批 3 W2 PR-1) + 批 7 一条论文元数据覆盖索引 + 批 9 两条来源元素阅读顺序接替索引；批 2 的 GIN 体积按合成低熵语料基准外推约为 knowledge_objects 表段的 1.5×（真实语料 trigram 更杂,可能更大,建后以实际为准），属登记过的写放大债，劣化超阈值可 DROP INDEX CONCURRENTLY 无损回退）
（`concept_clusters(notebook_id, canonical_id)`、其 `lower(canonical_name)` 搭档、三条
反向 FK 覆盖——`extraction_runs`/`knowledge_source_fact_elements`/`memory_items`、
`knowledge_relations(notebook_id, source_object_id, target_object_id, edge_type)`、
`chunks(source_id, ordinal)`，以及一条 partial 的 `sources(notebook_id, source_type)`
索引），加批 3 的 `concept_clusters(notebook_id, canonical_id, member_object_id)`
keyset 覆盖索引，再加批 4 的三条来源检索索引
（`sources(notebook_id, lower(title), lower(file_name))`，按可见来源类型 partial；
`source_authors(notebook_id, lower(name))`；`source_paper_meta(notebook_id, lower(paper_title))`），
形态与上面的词法索引工具一致，同样是 inspect/apply 两档：

```bash
PYTHONPATH=backend python scripts/build_hotpath_indexes.py
PYTHONPATH=backend python scripts/build_hotpath_indexes.py --apply
```

批 1 的八条都是普通 btree（其中一条 partial、一条表达式）索引，大表上单条构建也快；
批 2 的 payload 一条是 notebook 域复合 partial 全文 GIN（btree_gin 令 `notebook_id`
前置、`WHERE status != 'deprecated'`，与运维侧 `idx_knowledge_objects_nb_name_trgm`
同形——词集中在别的 notebook 时不会建全局位图；`--apply` 会按需安装 btree_gin 扩展），
对整个 jsonb-as-text 建索引，在大 `knowledge_objects` 表上单条构建是分钟级，安排窗口
时按此预估。批 3 的 keyset 覆盖索引是普通（非 partial）btree，与批 1 同样是秒级构建，
没有上面 GIN 那些顾虑。批 4 的三条也是 notebook 域复合 GIN trgm，但索引的是标题、
文件名、作者名、论文标题这类短文本列而不是整份 jsonb payload：基准语料上分别约为各自
表段的 1.0×、0.3×、1.2×，在 4.9 万 source 的 notebook 规模上是数十 MB 量级（不是批 2
payload GIN 的双位数 GB），构建是分钟级而非数十分钟。三条各自独立可回退，逐条的
`DROP INDEX CONCURRENTLY` 清单，以及短 needle（<3 字符）这项实测登记的取舍，都写在
`0048_source_search_trgm_indexes.sql` 的头注释里。在新灌数据的库上建完这三条后，先对三张表
`VACUUM`（或等 autovacuum）再判断 EXPLAIN：未合并的 GIN fastupdate pending list 会把 GIN 的
代价估算抬高约十倍，让 PostgreSQL 拒用自己刚建的索引——见
[运维文档](./operations_zh.md#postgresql-notebook-aware-词法索引)。
无论哪条，`CREATE INDEX CONCURRENTLY` 都要对表
做一次全表扫描，繁忙数据库上应避开高峰期。
迁移文件 `0039_hotpath_batch1_indexes.sql`、`0042_hotpath_batch2_search_indexes.sql`、
`0043_concept_cluster_keyset_index.sql` 与 `0048_source_search_trgm_indexes.sql`
用的是普通 `CREATE INDEX IF NOT EXISTS`
（迁移在事务里跑，`CONCURRENTLY` 进不了事务），一旦这个脚本已经把全部索引建好，迁移
落地时就是 no-op 的账本记录；全新部署、还没有生产流量的库，迁移本身已经够用，先跑脚本
是可选项。迁移 0042、0043 与 0048 落地前还会校验同名先存索引：INVALID 残留或异形名字冲突会让迁移带着
确切的在线处置指引响亮失败，而不是被 `IF NOT EXISTS` 静默跳过、账本却记成功。
`--apply` 若报告某条索引状态是 `INVALID`（此前一次 `CONCURRENTLY` 建索引中途
失败留下的残留），工具会打印确切的 `DROP INDEX CONCURRENTLY <name>;` 指引，重跑前先手动
执行——工具自己绝不会代劳删除。每条索引都是纯读路径新增，批 1 与批 2 的 GIN 不改任何查询或服务代码；批 2 的 partial 随行带一处查询文本等价改写（maintenance 资格谓词绑定参数→同值字面量，语义相同、为 generic plan 加固），单独 DROP 该索引仍然安全；建完
之后若该表写延迟劣化超过 20%，`DROP INDEX CONCURRENTLY <name>` 即可无副作用地移除它。

本批已登记、暂不处理的写放大冗余债（删活索引是单独的、需人工拍板的操作）：既有的
`idx_chunks_source`（0003 迁移加的）现在已被上面新增的 `idx_chunks_source_ordinal`
完全覆盖，生产验证新索引稳定后可用 `DROP INDEX CONCURRENTLY idx_chunks_source` 下线。
`knowledge_relations` 另有三条同前缀（`source_object_id` 一侧）的既有索引——
`idx_knowledge_relations_nb_source`、`idx_knowledge_relations_nb_source_id`，加上本批新增的
`idx_knowledge_relations_nb_source_target_edge`——这是本批之前就存在的重叠，不是本批引入、
也不在本批处理。批 3 曾登记:既有的 `idx_clusters_nb_canonical`（0039）被
`idx_clusters_nb_canonical_member` 完全覆盖——该退役债已由批 6 直接收账(见下)。

**批 6(W2 簇图代次化,迁移 0051)给操作流程带来两点变化。**其一,
`scripts/build_hotpath_indexes.py --apply` 现在会在建三条新索引前执行幂等前置
`ALTER TABLE concept_clusters ADD COLUMN IF NOT EXISTS generation ...`(列由迁移
0051 落账,但 builder 先行的生产顺序需要它提前存在;PG11+ 元数据级、schema 限定)。
其二,builder 报三条新索引就绪后、迁移前,在线退役**五条**被取代索引:

```bash
psql "$DATABASE_URL" -c 'DROP INDEX CONCURRENTLY uq_clusters_notebook_type_member;' \
  -c 'DROP INDEX CONCURRENTLY idx_clusters_nb_canonical_member;' \
  -c 'DROP INDEX CONCURRENTLY idx_clusters_nb_created;' \
  -c 'DROP INDEX CONCURRENTLY idx_clusters_nb;' \
  -c 'DROP INDEX CONCURRENTLY idx_clusters_nb_canonical;'
```

(两条裸前缀索引随整改一并退役:实测更窄的前缀会把带 generation 谓词的读者劫成
Index Scan + 回表过滤——恰是 INCLUDE 列要防的回归。)随后迁移 0051 校验形态并
纯落账。不走 builder 先行也能完成,但迁移窗口要付事务内建/删索引的锁代价。

**批 7(迁移 0084,SQLite v103)**新增一条覆盖 btree：`source_paper_meta(source_id)
INCLUDE (notebook_id, is_paper)` 上的 `idx_source_paper_meta_source_nb`。论文元数据的
读者只把「子表自身 notebook_id 就是 source 所在库」的行算作这条 source 的元数据；有了这条
索引，缺元数据探针（补抽排队与「补全论文信息」按钮）和看板的论文元数据计数不用回表就能
判。生产顺序与前几批相同：先 `scripts/build_hotpath_indexes.py --apply` 用
`CREATE INDEX CONCURRENTLY` 在线建（每条 source 一行，秒级），再迁移（0084 校验形态、
纯落账）。不退役任何索引。回退：`DROP INDEX CONCURRENTLY idx_source_paper_meta_source_nb;`
（读者退回回表探针）。SQLite 在 v103 用同名索引建 `(source_id, notebook_id, is_paper)`，
读者用 `INDEXED BY` 指名。

**批 9(迁移 0086,SQLite v105)**让超过 9 999 个元素的来源按阅读顺序读取（元素 id 是
`el-<来源>-NNNN`，四位补零，第 10 000 个元素起字节序就不再是文档序）。读者改按
`created_at`、元素序号的位数、`id` 排序；两条以该表达式为键的 btree 接替两条
`(created_at, id)` 索引：`source_elements(source_id, created_at, <位数>, id)` 上的
`idx_source_elements_reading_order` 接替 `idx_source_elements_source_created`，
`source_elements(source_id, element_type, created_at, <位数>, id)` 上的
`idx_source_elements_type_reading_order` 接替 `idx_source_elements_source_type`（表达式全文见
迁移文件）。有流量的库按批 6 同样的顺序：先 `scripts/build_hotpath_indexes.py --apply`
用 `CREATE INDEX CONCURRENTLY` 在线建两条接替索引（体积与被接替的相当，数百万行的
`source_elements` 上分钟级），再在线退役旧的两条，最后迁移（0086 校验形态、纯落账）：

```bash
psql "$DATABASE_URL" -c 'DROP INDEX CONCURRENTLY IF EXISTS idx_source_elements_source_created;'
psql "$DATABASE_URL" -c 'DROP INDEX CONCURRENTLY IF EXISTS idx_source_elements_source_type;'
```

不走 builder 先行也能完成，但两条索引会在迁移事务里建，建索引期间 `source_elements` 的写入
被阻塞。回退：`CONCURRENTLY` 重建旧的两条（定义见 0003 / 0015）并回退版本。SQLite 在 v105
建同名接替索引、删同名旧索引。已经超过 9 999 个元素的来源，分块、导航判定与抽取当初都按旧
顺序做的，见[运维文档](./operations_zh.md#超过-9-999-个元素的来源按旧顺序生成的派生数据)。

若打算用离线 / 异机通道构建 scale 索引（`scripts/build_scale_index.py`，一个与在役服务
**并存**的独立进程），PostgreSQL 侧有两条前提。其一，它的 per-notebook 互斥是
**session 级** `pg_try_advisory_lock`，所以部署必须走 **session pooling 或直连**——
PgBouncer 的 transaction pooling 会把后续语句挪到别的后端连接，持锁语义静默失效。
其二，这些锁会话是**非池化**连接：`max_connections` 要按「应用池上限 + 服务侧并发构建的
锁会话上限 + 同时在跑的 CLI 条数」来预算。完整步骤、两机 pin 清单与恢复方式见
[运维文档](./operations_zh.md#离线--异机-scale-构建scriptsbuild_scale_indexpy)。

已有全局问答记录的库升级到 SQLite v98 / PostgreSQL 0078 后无需手动操作：服务就绪后会用一次后台回填为升级前
已完成的全局问答补写归因行（启动日志写出待补数）；补完之前，知识分析看板对这些作业走较慢的 payload 判据，
数字相同。`PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py`（统一入口
`maintain global-attribution`）可手动补跑，它与所有维护命令一样从不迁移、不 seed，库不是本构建的 schema
就拒绝（退出码 3）。不涉及任何配置项。细节见
[运维文档](./operations_zh.md#全局问答归因回填scriptsbackfill_global_ask_attributionpy)。

升级到 SQLite v101 / PostgreSQL 0082 同样无需手动操作：服务就绪后会用一次轻量后台回填判定已分块来源里哪些 chunk
是导航页（目录、图表清单）并打上标记（启动日志写出待判来源数）；新建的 chunk 在建块时即判定。写侧开关是
`NAVIGATION_DETECTION_ENABLED`（默认 `true`），读侧开关是 `RETRIEVAL_NAVIGATION_FILTER_ENABLED`（默认 `true`；
`false` 时检索不再剔除被标记的 chunk，无需写库）。`PYTHONPATH=backend python scripts/backfill_navigation_chunks.py
--all-notebooks --dry-run`（统一入口 `maintain navigation`）可预览判定结果；重跑与 `--clear` 见
[运维文档](./operations_zh.md#导航页标记回填scriptsbackfill_navigation_chunkspy)。

改 URL 不会搬运既有行。全新目标可停服务后改 URL、启动并验证空库/bootstrap 状态。
对于存量 SQLite，已交付的 forward-shadow CLI 可在 SQLite 继续 active 时建立并持续维护
PostgreSQL 影子库。它要求 PostgreSQL 16、专用且可恢复的目标库、已验证的源/目标备份、
容量凭据、owner-private 工作目录和一个受监督 worker；它不会修改 `DATABASE_URL`、不会把
流量导向 PostgreSQL，也不会把 PostgreSQL 写入反向复制到 SQLite。完整命令、监控和故障处理
见[运维文档](./operations_zh.md)，离线包 checklist 也见
[packaging/DEPLOY.md](../packaging/DEPLOY.md)。

### 4 · 验证

```bash
curl -s http://127.0.0.1:8000/api/health   # {"status":"ok","llm_configured":...}
bash scripts/check.sh                        # hermetic smoke + 全量 pytest + 前端 test/tsc/build
```

`scripts/check.sh` 同时会跑下列契约守卫;改动它们各自看护的代码时,也可以单独跑:

```bash
PYTHONPATH=backend python scripts/check_ask_modes_contract.py            # 提问模式 id 集合
PYTHONPATH=backend python scripts/check_object_type_labels_contract.py   # object_type 显示名
PYTHONPATH=backend python scripts/check_ui_vocabulary.py                 # 界面词汇
```

后端会把结构化 JSONL 日志写入 `.local/logs/`(`requests` / `events` / `llm`);跟踪一次
上传或排查卡住的 source 见[可观测性 / 日志](./operations_zh.md#可观测性--日志)。

### 5 · 离线打包(目标机没有 npm/node)

要部署到一台**没有 npm/node**、只有 Python 包索引、且**无 root** 的机器:在一台**有 Node、
且 OS/CPU 架构与目标机一致**的打包机上产出自包含 tar 包,再拷过去一键装:

```bash
bash scripts/pack.sh          # → dist/silicon_notebook_<version>_<os>-<arch>.tar.gz
```

`pack.sh` 把前端构建成 Next.js **standalone** 服务,捆绑一份**便携 Node 运行时**(匹配打包机
架构)来跑它,并预编译一个包含全部 Python 依赖的 **wheelhouse**——这样 `hnswlib` / `scipy`
等编译型包在目标机上无需编译器。因为打包机与目标机同 OS/同架构,包内每个二进制都能直接运行。

`pack.sh` 还会在包根目录写 `release-manifest.json`(由 `scripts/build_release_manifest.py`
生成):记录本次构建的主线序号和全部 `release-notes/*.md`,用来驱动应用内的「系统已更新」
提示。它需要**完整(非浅克隆)的 git 历史**——浅克隆、说明文件头缺失或不合法或说明文件名不合规都会让
打包失败。序号以 master 的 first-parent 主线为准,所以**生产包应从 `master` 构建**;从分支
构建可能漏掉说明。没有 git(或源码树本身不是仓库根目录)时打包会响亮警告、不生成清单,该包不会弹出更新提示。

目标机上——无需 npm/node、无需 root:

```bash
tar xzf silicon_notebook_<version>_<os>-<arch>.tar.gz
cd    silicon_notebook_<version>_<os>-<arch>
./install.sh    # 建用户态 venv;优先用 wheelhouse 离线装依赖
                # (缺的再从 pip 源在线补);生成 .env
mkdir -p .local
cp model-services.example.toml .local/model-services.toml
vi .local/model-services.toml  # 服务、workload 绑定、每服务 max_concurrency
vi .env         # MODEL_SERVICES_CONFIG + api_key_env 引用的密钥
./start.sh      # 便携 node 跑 standalone 前端 + venv 的 uvicorn 后端
./stop.sh       # 停止两者
```

打包机可配置项:`NODE_VERSION` / `NODE_DIST_URL` / `NODE_TARBALL`(便携 Node 来源;`NODE_VERSION`
默认取打包机 `node -v`,打包机的 Node 与 `NODE_VERSION` 都必须是 `.nvmrc` 钉的大版本(当前 26),
否则 `pack.sh` 拒绝打包,没有绕过开关)、
`SKIP_WHEELHOUSE=1`(改为目标机在线装依赖)、`PIP_INDEX_URL`、`PACK_PYTHON`。目标机可配置项:
`PYTHON_BIN`、`PIP_INDEX_URL`、`FRONTEND_HOST` / `FRONTEND_PORT` / `BACKEND_HOST` / `PORT`。
打包机的 Python **小版本**应与目标机一致,否则预编译 wheel 装不上(install.sh 会自动回退在线
安装)。目标侧细节见包内 `DEPLOY.md`。

已有安装：停服、停止其它写入者并备份数据库、存储及配置，将新包解压到原目录之外，在新包目录执行
`./upgrade.sh --target /原安装目录`，再回原目录启动并检查 `/api/ready` 和原有数据。升级保留原配置、
业务数据与安装根路径；发行程序目录整体替换，自定义文件须放在其外。先用完整 wheelhouse 准备独立
Python 环境并自检，失败不联网回退、不改旧环境。配置不自动合并模板，新版本要求补齐的字段需编辑原文件。
中断后保持停服，用相同命令加 `--recover` 恢复程序和环境再重试。成功后的程序备份在
`.local/upgrade-backups/`；它不能撤销首次启动的数据库迁移，启动后回退需要升级前数据库与存储备份。
首次安装也可用 `OFFLINE=1 ./install.sh` 禁止联网补依赖。替换清单、环境保留和恢复步骤见
[包内说明](../packaging/DEPLOY.md#已有安装原地升级)。
有效数据/配置路径与发行文件重叠时会在替换前拒绝。原环境额外安装的包（含部署插件及私有依赖）
须用可重复的 `--extra-wheelhouse /离线依赖目录` 提供对应版本 wheel；缺包或不兼容时停止升级。
切换前会用新代码检查原设置及插件导入。
预检与新代码检查复用启动器的环境准备逻辑，保留 `SILICON_NOTEBOOK_ENV_FILE` 选择
（相对原安装目录）及空值禁用语义，被选中的环境文件也受替换保护。

## 配置

所有模型服务均通过 URL 端点接入，不启动本地模型服务。

### 哪些参数需要写入 `.env`

从 [`.env.example`](../.env.example) 起步，仅保留部署需要的赋值。示例有意不枚举全部
`Settings` 字段。后端接受的环境变量名、实际默认值和校验规则由
[`Settings`](../backend/app/core/config.py) 定义；本参考负责部署语义，
[产品与 API 参考](./product-and-api_zh.md) 负责精确产品限制。前端与独立脚本使用的变量
由各自的使用说明解释。

| 分类 | 配置位置 |
| --- | --- |
| 常用部署选项 | 示例包含服务/数据库地址、凭证、模型维度与输出预算、主要并发与内存预算、上传、日志/留存，以及可选外部服务的入口。 |
| 高级调优、恢复与扩展 | 仅在经过评测的调整或有文档说明的操作需要时添加覆盖。检索/PPR/MMR、动作预算、实验灰度、插件边界、表格分析细节与维护间隔见下方所属小节或链接的操作流程。 |
| 固定内部规则 | 协议与结构常量留在代码中，对外合同由产品参考说明；它们不是部署环境变量。 |
| 无效兼容项 | 仍可接受但没有生产消费者的旧变量集中列在下方，便于迁移辨认，不进入常用示例。 |

某项不在 `.env.example` 中，不代表删除了环境变量覆盖能力或修改默认值。高级项未写入本地
`.env` 时会跟随当前版本默认值；复制全部默认值则会在升级后持续固定旧调优参数。
修改示例不会自动重写已有 `.env`。空值后需要注释时，写成 `KEY="" # 说明`，或把注释放在
独立一行，避免 dotenv 把注释当成配置值。

**兼容项与初始化身份。** `EMBED_PERSIST_CHUNK`、`ANSWER_CONTEXT_MIN_ITEMS`、`PROC_MIN`
和 `GLOBAL_MAX_COMMUNITIES` 为兼容旧配置仍由 `Settings` 接受，但没有生产消费者，修改它们
不会改变运行行为，不能用来调优。其中退役的 `global` mode 是 `chunk` 别名，不使用社区数量预算。

`SILICON_NOTEBOOK_SINGLE_USER_EMAIL` 与 `SILICON_NOTEBOOK_SINGLE_USER_NAME` 只提供初始
`user-local` 行的值。SQLite 使用 `INSERT OR IGNORE`，PostgreSQL 使用
`ON CONFLICT DO NOTHING`；修改这两个变量不会更新已有用户的邮箱或显示名。初始化时仍可覆盖，
常用示例不再列出。`SILICON_NOTEBOOK_ENV` 仍用于选择运行环境；管理员认证使用独立配置。

### 演示文稿生成

`PPT_ALLOWED_GROUP_NAME` 默认为 `演示文稿权限组`。服务启动时播种非公开的领域群组，
由最早的系统管理员担任所有者，并在「群组」中维护成员。权限按播种群组的标识判定，
群组更名后继续生效，删除后关闭访问。将 `PPT_ALLOWED_GROUP_NAME` 设为空串可对所有已登录账号开放。

将 `PPT_MASTER_SKILL_DIR` 指向本机可信的 `ppt-master` 工具目录。默认值指向开发环境的
检出路径，设为空串可停用生成。`PPT_MASTER_PYTHON_BIN` 选择工具链的 Python 解释器，空串
时使用服务进程的解释器。工具链依赖应安装到该解释器的环境中。服务在各自的作业工作区
运行工具。
在后端 Python 环境中运行 `pip install deepseek-harness-sdk` 可安装可选的 SDK。
`PPT_ENGINE_MODE=auto` 在可以导入 SDK 时使用 DeepSeek Harness，否则回退到原有引擎。
`PPT_ENGINE_MODE=harness` 要求安装 SDK。`PPT_ENGINE_MODE=legacy` 强制使用原有引擎。

Harness 使用 `model-services.toml` 中分配给 `report_section` 的服务地址、密钥和模型。
`PPT_HARNESS_MODEL` 可覆盖模型名。每次运行由独立工作进程使用环境变量白名单，通过工作区链接加载本地
`ppt-master` Skill。`PPT_HARNESS_PERMISSION_MODE` 默认 `workspace-write`，保持 Harness 工作区沙箱启用；
如宿主沙箱阻止访问共享 Skill 或笔记本检索套接字，管理员可显式设为 `danger-full-access`。两种模式都关闭审批提示。

`PPT_HARNESS_TIMEOUT_SECONDS` 是每次运行的总时长上限，默认 2,400 秒，最高可设为 7,200 秒。
生成和修改文稿框架时，会按 `PPT_HARNESS_BASE_TIMEOUT_SECONDS`（默认 300 秒）与每页
`PPT_HARNESS_PER_SLIDE_TIMEOUT_SECONDS`（默认 240 秒）计算分页预算，并受总时长上限约束。
`PPT_HARNESS_IDLE_TIMEOUT_SECONDS` 默认 300 秒。连续达到该时长都没有心跳、工具活动或预期 SVG 文件更新时，
运行会提前结束。空闲预算受本次运行的总时长预算约束。`PPT_HARNESS_MAX_CONTINUATIONS` 控制单次绘制或框架调整超时后的自动续跑轮数（默认 3，可设为 0 至 10）；每轮仅在上轮有新页面完成或质量错误减少时继续。

原有引擎同时需要 `report_outline` 和 `report_section`。`PPT_MASTER_MAX_REPAIR_ROUNDS`、
`PPT_MASTER_PLAN_MAX_TOKENS` 和 `PPT_MASTER_SVG_MAX_TOKENS` 分别设置修复轮数、
大纲规划和单页绘制请求的输出预算。实际预算受所分配模型服务的容量限制。
在原有引擎中，样式压缩工具可用时会对当轮重绘页执行压缩，工具缺失或执行失败时继续生成。
两个引擎的确定性工具超时和页数上限分别由 `PPT_MASTER_CLI_TIMEOUT_SECONDS` 和
`PPT_MASTER_MAX_SLIDES` 设置。详见[演示文稿 API 限制](./product-and-api_zh.md#从问答回答生成可编辑演示文稿)。

### 系统模型服务、调度与诊断

模型 endpoint、协议、模型名、工作负载绑定与服务容量都由部署者统一管理，不再由用户配置。
把 `model-services.example.toml` 复制为 `.local/model-services.toml`，设置
`MODEL_SERVICES_CONFIG=.local/model-services.toml`，并在 `.env` 中只填写各服务
`api_key_env` 所引用的密钥。仓库中的示例不含凭证；`MODEL_SERVICES_CONFIG` 留空时，
系统明确进入离线 / 确定性降级。

每个 `[services.<id>]` 表配置 `display_name`、`kind`、`protocol`、`base_url`、
`model`、`api_key_env` 与 `max_concurrency`；`[bindings]` 把稳定的 workload id
（如 `ask_answer`、`reasoning_agent`、`knowhow_complete`、`kg_extract`、
`retrieval_query_embedding`、`retrieval_rerank`、`agent_profile_consolidate`——模型
服务状态页里标签为「库理解整理」，即「AI 对这个库的理解」背后的后台巡固调用，
见下面的 `AGENT_PROFILE_ENABLED`——与 `retrieval_experience_distill`（部署级、低频的
离线蒸馏调用，蒸出检索策略经验库的封闭词表条目，见下面的 `RETRIEVAL_EXPERIENCE_ENABLED`；
刻意独立于 `agent_profile_consolidate` 的 workload，好让部署能单独换模型或单独关闭它，
不必连带关掉笔记本理解巡固）映射到物理服务。多个 workload
可以共用一个服务，它们也会共用该服务唯一的调度器和并发预算。`max_concurrency`
是唯一的模型并发容量参数；来源作业数、窗口大小、batch 大小与本地 ANN 线程都不会再创建模型 gate。

每个 chat 服务还必须填写正整数 `context_window_tokens`、`max_output_tokens`，输出上限必须小于总窗口；可选正整数 `max_input_tokens` 不得超过窗口。这些值填写实际服务端允许的 token 容量，不按模型名称猜测，旧配置升级前也必须补齐。非 chat 服务拒绝这些容量字段。容量缺失/无效时拒绝启动，不受 `MODEL_BINDINGS_STRICT` 放行影响；无效热更新保留上一份有效 registry。声明容量仅管理员在「模型服务」面板可见。

统一聊天入口对最终完整请求采用保守 UTF-8 字节估算并保留安全余量，请求输出受服务容量约束；不猜测或下载 tokenizer。服务可能添加隐藏模板，因此明确标为估算。报告默认自动整理/压缩超量材料，额外成本由任务级 `REPORT_CONTEXT_EXTRA_CALLS_MAX`、`REPORT_CONTEXT_COMPRESSION_MAX_LEVELS`、`REPORT_CONTEXT_COMPRESS_MAX_TOKENS` 控制；这些高级质量/成本设置归本文，不扩展入门 `.env`。精确默认值、失败和回执合同归[产品/API 参考](./product-and-api_zh.md#模型上下文容量与报告压缩)。

高级设置 `MODEL_CONTEXT_SAFETY_RATIO` 控制总窗口预留为安全余量的比例，校验范围为 `0 <= ratio < 1`，默认值归[产品/API 上下文护栏](./product-and-api_zh.md#模型上下文容量与报告压缩)。该项不进入入门 `.env`，仅在核对实际端点计数行为后覆盖；同一有效比例随固定的服务快照贯通 provider 准备与最终传输检查。

还须绑定新增 chat workload `report_context_compress`（「报告材料整理」），默认关闭 thinking、使用报告队列优先级；可复用现有服务，不另设模型并发预算。

还须绑定新增 chat workload `memory_suggest`（「记忆建议」）：用户在记忆页开启「系统建议」后，
后台每轮至多一次有界调用，把他本人在该库的提问整理成待确认的记忆草稿。默认关闭 thinking、
使用后台优先级，可复用现有 chat 服务（示例绑到 `general`）。启用后，用户本人的提问、澄清答复与
回答节选会发往这个服务——部署时按数据外发评估它绑定的服务。严格校验是双向的：新版本缺
`[bindings] memory_suggest` 会拒启（`[thinking]` 里可以不写，缺省 `disabled`）；**旧版本看到这一行
同样拒启**（对旧版本它是未知 id）。所以升级必须按这个顺序：

1. 停掉旧版本。
2. 在 `MODEL_SERVICES_CONFIG` 指向的文件里，`[bindings]` 加 `memory_suggest = "<某个 chat 服务的 id>"`；
   有 `[thinking]` 表的可以加 `memory_suggest = "disabled"`。同一次升级还新增了别的工作负载时，在这一步一并补齐。
   若该构建同时引入 `kg_attr_enrich`，两条绑定一起补；未提供该工作负载的构建不能提前写入未知 id。
3. 用**新构建**自检，退出码为 0 才继续（非 0 时最后一行点名缺了或多了哪些绑定）：
   `PYTHONPATH=backend python -c "from app.core.config import get_settings; from app.services.model_registry import SystemModelServiceRegistry; SystemModelServiceRegistry.load(get_settings())"`。
   这条命令只读 `.env` 与模型配置文件，不连数据库、不写文件、不起线程；不要用 `import app.main`
   代替——它会构造整个应用，顺带压缩归档旧日志、装载扩展。
4. 启动新版本。

回滚到旧版本前，先删掉 `[bindings]` 与 `[thinking]` 里的 `memory_suggest` 两行，否则旧版本拒启。
同一次升级带来的数据库迁移（SQLite v106 / PostgreSQL 0087，新增记忆建议的列、索引与四张表）是单向的：
旧版本发现库的版本超前会拒绝启动，回退只能恢复升级前的数据库备份——升级前请先备份。

已有数据的 PostgreSQL 库，在备份后、停旧服务前，用**新 checkout** 的在线工具预建：

```bash
PYTHONPATH=backend python scripts/build_hotpath_indexes.py
PYTHONPATH=backend python scripts/build_hotpath_indexes.py --apply
```

它检查 / 构建累计登记表，包含批 10 的 `idx_ask_jobs_memory_suggest_sample`，没有按批选择参数。
较旧 schema 上会先幂等补齐 `ask_jobs.submitted_via`、`output`、`report_id` 中缺少的列，
沿用已封存迁移的默认值与 `C` 排序规则；已有值不变，未知的历史提问入口仍为未知，工具不推进迁移账本。
应用使用 `CREATE INDEX CONCURRENTLY`，启动迁移可复用形态正确的索引，避免持启动写锁建索引。
同名但形态不同、或遗留 INVALID 的索引会被拒绝，不会静默替换；按工具明确提示修复后再跑。
SQLite v106 在迁移时建立精确 UTC 表达式索引，支持取样与原始会话前序查找。
启动后核对 `/api/system/config` 的接线和模型就绪状态符合预期，
用户开启之前不应出现建议运行。

`AUTO_MEMORY_SUGGEST_ENABLED=false` 停止触发和写建议，已有草稿仍照常过期。
`AUTO_MEMORY_SUGGEST_CLARIFIED_ENABLED`、`AUTO_MEMORY_SUGGEST_REPEATED_ENABLED`、
`AUTO_MEMORY_SUGGEST_CORRECTED_ENABLED` 分别关闭澄清、反复提问、追问纠正类建议，所有类别
全关也会关闭接线门。纠正类开关对应 `Settings.auto_memory_suggest_corrected_enabled`。
它们属于高级部署控制，不是个人偏好，不要求加进
入门 `.env`。成本设置包括 `AUTO_MEMORY_SUGGEST_TRIGGER`、`AUTO_MEMORY_SUGGEST_BACKLOG_MAX`、
`AUTO_MEMORY_SUGGEST_DAILY_CAP`、`AUTO_MEMORY_SUGGEST_ITEMS_PER_RUN`、
`AUTO_MEMORY_SUGGEST_CANDIDATES_PER_RUN`，以及同前缀的 `QUESTION_MAX_CHARS`、
`CLARIFICATION_MAX_CHARS`、`ANSWER_EXCERPT_MAX_CHARS`、`INPUT_MAX_CHARS`、
`OUTPUT_MAX_TOKENS`、`EXPIRY_DAYS`、`DECLINED_TTL_DAYS`、`EXPIRY_SWEEP_LIMIT`。
数值默认值与算法护栏统一见[自动用户记忆建议](./product-and-api_zh.md#自动用户记忆建议)，
数值设置拒绝非正值。近邻 lookup 也可能把有界的问题 / 澄清文本发给已配置的记忆向量服务；
采纳沿既有记忆向量和图谱工作负载执行，数据外发评估应覆盖这些服务。

**绑定表在启动时被硬校验：缺一个工作负载或多一个未知 id，后端直接拒绝启动。**
只要 `MODEL_SERVICES_CONFIG` 非空，`[bindings]` 就必须覆盖全部工作负载（chat / embedding /
rerank 三类都算），且不得出现不是工作负载的 id（拼错的，或版本升级后已退役的，如
`graph_chain_verify`、`kg_community_summary`）。任一条不满足，进程以非零码退出，后端日志（以及 stderr，`prod.sh` /
`backend.sh` 把它追加进同一个日志文件）里是一整句可读的原因，没有 traceback：

```
model-bindings: 缺少绑定的工作负载：库理解整理（agent_profile_consolidate），检索打法总结（retrieval_experience_distill）；已退役、升级后请删除的绑定：graph_chain_verify（[bindings]/[thinking]）；未知、疑似拼写错误的绑定：ask_anwser（[bindings]）。请在 MODEL_SERVICES_CONFIG 指向的文件的 [bindings]/[thinking] 补齐/删除后重启；确需临时放行设 MODEL_BINDINGS_STRICT=false（仅告警）。
```

各段都会列全（按 id 字典序，工作负载带中文标签），所以一次就能改完，不必逐条重启试错。陈旧
id 按「已退役」与「疑似拼错」分开写，因为这两种要做的事相反；每个 id 后面注明它出现在哪张
表——只写在 `[thinking]` 里的陈旧 id，在 `[bindings]` 里是翻不到的。消息里只有 id、中文标签和
表名，不含任何密钥或 endpoint。

部署文件里残留的已退役 id 与其它退役 id 一样被拒启，例如 `kg_community_summary`（主题板块摘要
生成，运行时从未被调用，作为死代码退役）：退役之前从模板生成的 `model-services.toml` 在两张表里都
绑着它。升级前请把 `[bindings]` 与 `[thinking]` 里的这些行删掉（拒启消息会指出每个 id 在哪张表）。
回滚到比这次退役更旧的版本则要反向操作：旧版本仍把它当现行工作负载，须先在 `[bindings]` 里加回
`kg_community_summary = "<某个 chat 服务的 id>"`，否则旧版的启动校验会因缺少这条绑定拒启该文件。
回滚到仍然忽略这些残留行的版本则不需要改文件。

**拒启那一行不会打印配置文件的路径**——它写的是「MODEL_SERVICES_CONFIG 指向的文件」，请照着这个
环境变量去找那份 TOML。原因是后端以 `uvicorn … >>"$BACKEND_LOG" 2>&1` 启动，stderr 就是日志
文件，所以启动失败不再抛 traceback，只打印这一行。同理，来自配置文件的陈旧 id 只有形如
workload id（`^[a-z0-9_]{1,64}$`）时才原样列出，其余折叠成 `<无法显示的键名>×N`（带表名和计数）
——一个含路径或换行的 TOML 键否则就能把私有路径写进日志、甚至伪造出一整行假日志。工作负载 id
与中文标签是代码里的封闭词表，照记。其它模型配置错误（文件读不了、密钥没填、服务字段非法）
同样停进程，但只打印一行固定文案 `模型服务配置无效（MODEL_SERVICES_CONFIG 指向的文件解析失败）`，
异常文本一个字都不出现——具体哪一行错了，照着那个路径去看文件。

这条校验做在注册表加载里，因此**热重载走的是同一把闸**：线上
编辑 `model-services.toml` 删错一行，新配置被拒、旧注册表原样保留，服务不会带着半张绑定表继续
跑（该诊断只进后端日志；`model_config_reload` 事件只带 `code=invalid_configuration`）。

**特性开关不豁免绑定。** `AGENT_PROFILE_ENABLED` 这类开关关着，对应工作负载同样必须绑：开关
可以在运行期改，绑定表只在启动时读一次——现在漏绑、以后把开关打开，就又回到静默降级。这是用户
裁决「有没配置的就失败」的字面含义，也是放行只有一个部署级总闸、没有按工作负载豁免的原因。

这条规则的由来：未绑定的 workload 在注册表里只解析为「无服务」，整条链路 fail-soft，不报错，
表现是对应功能静默不工作（例如 `agent_profile_consolidate` 未绑定时，「AI 对这个库的理解」
的后台巡固每次都落 `failed:模型未配置，无法整理`）。`[bindings]` 文件通常只生成一次就跨版本
沿用，于是每个**新增**的 workload 在既有部署里天生是未绑定状态——静默降级直接落到最终用户
身上。**升级后请重新生成 `.local/model-services.toml`，或手工补齐新增工作负载的绑定；**
`scripts/migrate_legacy_model_env.py` 会遍历全部 workload 生成配置（它只能绑定旧 `.env` 真的
配过的服务，绑不全时会当场警告说明启动会被拒），也可以直接在 `[bindings]` 里补上缺的几行。

`MODEL_BINDINGS_STRICT=false` 把同一条诊断从「拒绝启动」降级为「启动告警」，用于升级期临时
放行——它不是产品默认，也不改变「未绑定的工作负载静默不可用」这个事实。放行档下，后端在
READY 之前用一行 WARNING 点名所有没有绑定的 workload（三类都算，中文标签 + workload id，与拒启
口径一致），再用一行点名被忽略的未知/已退役 id；其中 `agent_profile_consolidate` 与
`retrieval_experience_distill`
在对应特性开关（`AGENT_PROFILE_ENABLED`、`RETRIEVAL_EXPERIENCE_ENABLED`）为开时，各自再单独
一行「特性已开但模型未绑定」。

`MODEL_SERVICES_CONFIG` 留空是另一回事：那是受支持的离线 / 确定性模式，严格闸对它没有意见
（否则所有开发环境与 `scripts/check.sh` 都会起不来），只在 READY 之前打一行 WARNING 说明所有
需要模型的功能将降级为确定性回复。

模型服务状态面板的卡片按**物理服务**组织，未绑定的工作负载不会出现在任何一张卡片上，所以放行档
下面板另在卡片列表上方单列一块（只给管理员）：「未绑定」逐个列出没有绑定的工作负载（中文名），
特性开关开着的那两个标「（功能已开启）」；「已忽略的绑定」列出被忽略的未知 / 已退役 id。这块与
启动告警**同一个计算**（`model_registry.binding_report`，启动告警只是把它渲染成日志行），每次打开
面板读的是现场注册表，所以热重载补齐绑定后它随之消失、不必等重启。没有缺口时不渲染；离线模式与
启动告警一样只说「没有可用的模型服务」（面板显示「暂无模型服务」），不把全部工作负载报成未绑定；
默认的严格档下进程能起来就意味着没有缺口，这块恒不出现。启动失败消息仍是严格档下的唯一出处。
自动模式（简化界面）固定使用逐步推理（`reasoning`）标准档，与高级界面选择 `reasoning` 时走同一条
`/ask/intent` 意图预检（复用 `reasoning_agent` workload），不涉及额外的模型服务配置。该 workload
未绑定或调用失败时，问题理解 fail-open 为空合同、按清晰问题继续以逐步推理执行，不再有通用问答兜底。

可选的 `[thinking]` 表按 **chat workload** 控制思考模式，值只能是 `enabled`、
`disabled` 或 `provider_default`。策略按 workload 而非物理服务配置，因为同一个 chat
服务可能同时承载推理任务与机械的结构化输出任务。解析后的策略是唯一开关：传输层通过
OpenAI SDK 的 `extra_body` 把 `enabled` 或 `disabled` 发送为 `thinking.type`，
`provider_default` 则不发送覆盖。provider 与 transport 两层都不检查配置的模型名。

仓库示例明确列出当前全部默认值：`ask_answer`、`reasoning_agent`、
`report_outline`、`report_sufficiency`、`schema_induction`、
`agent_profile_consolidate` 与 `retrieval_experience_distill` 开启。它们是单次或有界的
规划、判断、合成调用，结果会直接影响用户或持久检索策略。其余现有 chat workload 全部
关闭；尤其是全部 KG 抽取/治理/描述阶段、chunk 问题生成、元数据/摘要抽取、查询/证据
改写、报告分节撰写与最终审计、Memory 预览、Knowhow 格式整理/补全。这些路径要么偏机械，
要么已有上游规划或人工审阅，要么按窗口/chunk/章节放大，隐藏推理的单位 token 质量收益
明显更低。省略某项时使用同一套内建默认值；设为 `provider_default` 则刻意不发送覆盖值。

每个已绑定 chat 服务的显式模式都通过 OpenAI-compatible
`extra_body={"thinking":{"type":"enabled|disabled"}}` 发送，不再附带
`reasoning_effort`。`model` 值只是不透明的 endpoint 路由标识，绝不决定 thinking
是否生效。未知 workload、
非 chat workload 或非法值会使配置校验失败，而非静默忽略。调用提交时会把解析后的模式
与物理路由一起冻结，所以 TOML 热加载只影响新调用，不改变已排队调用。显式模式属于
LLM 响应缓存身份；`provider_default` 请求保留历史缓存键。
chat 健康检查不进入 workload 策略：无论模型名是什么，它都固定发送
`thinking_mode="disabled"`、绕过响应缓存，也不能通过 `[thinking]` 覆盖。

可选生成问题索引使用后台 chat workload `chunk_question_generation` 与既有
`chunk_embedding` workload；执行离线 `question-index` 前必须同时绑定。rollout mode
保持关闭就是零成本默认；语义和全部数值护栏只在[产品与 API 参考](./product-and-api_zh.md#可选生成问题召回补充)登记。

部署问答引擎使用 interactive chat workload `plugin_engine`。仓库示例把它绑定到
`general` 并关闭 provider thinking，因为提示与调用循环由插件掌控。它的 completion
输出预算有意继承所绑定模型客户端的普通回答上限；高级项 `ASK_PLUGIN_ENGINE_*`
限制检索次数、证据与 prompt 大小、模型调用次数和轨迹形态，仅在部署的引擎需要时写入 `.env` 覆盖。
精确默认值与合法范围只登记在
[产品与 API 参考](./product-and-api_zh.md#部署问答引擎askengine)中。

部署索引管线在 PR-1 不新增独立模型 workload。插件可通过 `indexing.pipeline`
贡献按笔记本选择的分块/索引策略；parser 路由仍是自动的。浏览器里的笔记本设置会把
当前管线只读展示给纯 reader，对 owner 与组内容管理员提供带“将重建全库索引”明确
确认的切换入口，同时继续把参考库挂载管理保持为 owner-only。`pending` /
`missing` / `unavailable` 的语义与净化后的 API 面只在
[产品与 API 参考](./product-and-api_zh.md#部署索引管线indexingpipeline)登记。
运维可调 `INDEXING_PIPELINE_MAX_PROPOSALS_PER_SOURCE`、
`INDEXING_PIPELINE_MAX_TEXT_CHARS`、`INDEXING_PIPELINE_MAX_ELEMENT_REFS`、
`INDEXING_PIPELINE_REBUILD_MAX_PROPOSALS` 与
`INDEXING_PIPELINE_REBUILD_MAX_TEXT_CHARS`；精确默认值/范围只在上述产品参考登记。
切换即便没有绑定 KG 模型也复用同一条持久 KG rebuild job。重建工作先持久化到不可见的
notebook stage；模型与 embedding I/O 都在最终事务外，只有精确 job/generation/source-snapshot
CAS 成功才会一起发布全部可见来源的 chunks 与可选 KG 产物。失败、取消、启动恢复或迟到 worker
只丢弃 stage，live generation 完全不动。未绑定 KG 模型时，同一 publisher 会显式保留 live KG、
发布 core chunk 代次，并在笔记本合格时做 scale full 代次。

Knowhow 单行空格补全使用两个 interactive chat workload：`reasoning_agent` 对当前 notebook 与当前有效
挂载参考库的联邦证据做规划和反思检索，`knowhow_complete` 再把这些证据与同表参考合成为结构化建议。
需要此功能时必须把两者都绑定到兼容的 chat 服务；任一未绑定或任一阶段 provider 失败时都不返回建议，
应用不会静默退成同表补全，也绝不伪造离线结果。

深度报告把规划质量与长正文 workload 分开：仓库示例中 `report_outline` 绑定 reasoning 服务，
长正文 `report_section` 与大型结构化终审 `report_summary` 绑定非思考型 general 服务。部署可覆盖，
但所选 provider/model 必须能在配置的 completion 预算内输出普通 content，不得把预算全部消耗于隐藏 reasoning。

调度策略固定在代码中：

- 每个物理服务最多同时运行 `max_concurrency` 个调用；不同服务拥有独立槽位；
- 总队列上限为 `10 × max_concurrency`，单个 actor 最多排队
  `2 × max_concurrency` 项；
- 调度按 8 个 interactive : 2 个 report : 1 个 background 的固定节奏循环，
  每个优先级内按 actor 轮转，因此持续交互流量下后台工作仍会前进；
- 排队截止时间固定为 interactive 30 秒、report 300 秒、background 1800 秒，
  派发前会响应取消；
- 致命 provider 错误立即打开熔断器；连续 3 次瞬态错误也会打开。冷却 30 秒后只允许
  1 个 half-open 恢复探针。畸形模型回复（空正文、坏 JSON、截断）从不计入熔断——那是
  模型行为不是 provider 可用性问题，已有自己的逐调用重试与 run 级降级路径。它仍然被
  记为一条健康观测，但**不改变可用性**：面板上服务状态保持 `ok`（provider 确实答复了
  这一次调用），诊断信息落在 `code`（`malformed_response`）与 `trigger`
  （`observed_failure`）两列；它不会武装恢复探针，也不会覆盖一条尚未被成功调用清掉的
  `error` 行。

调度器与熔断状态只存在于进程内。生产必须只运行一个后端进程：
`scripts/prod.sh` 固定 Uvicorn `--workers 1`。多 worker 会把声明的服务并发度成倍放大，
并把队列、熔断与健康状态分裂到多个进程。

普通用户看到的**模型服务**面板是只读的，展示脱敏后的系统服务身份、绑定 workload、
最近健康状态、active/maximum、排队数、最老等待时间和熔断状态。畸形模型回复在这里只
以观测出现（`ok` + `malformed_response`），不改变可用性。
`GET /api/model-services/status` 只读本地状态，绝不自动探测上游。除每服务一行的 `services[]`
外，响应还带三个绑定缺口字段，只对 admin 填写、对其他用户恒为空：`unbound_workloads[]`（每项
`{id, label, feature_enabled}`，按工作负载目录顺序；`feature_enabled` 为 true 表示它自己的特性开关开着）、
`stale_binding_ids[]`（被忽略的未知 / 已退役 id，与启动日志同一把脱敏：只放行形如工作负载 id 的键名）
与 `stale_binding_hidden_count`（其余无法显示的键名个数，对应日志里的 `<无法显示的键名>×N`）。
`POST /api/admin/model-services/test-all` 的响应同样带这三个字段；单服务测试的响应只是一行服务，不带。
只有 admin 可通过
`POST /api/admin/model-services/{service_id}/test` 或
`POST /api/admin/model-services/test-all` 显式测试一个或全部服务。endpoint、凭证、
provider 响应正文和原始异常只保留在服务端日志。

Ask / 模型错误会尽量携带物理服务、workload、安全模型名与 `support_id`。用户遇到问题时，
应把 support id 提交给维护人员；维护人员结合服务端日志与只读服务面板即可定位坏掉的模型服务。
本地检索 / 索引错误不会把 provider 标为异常。

个人模型配置路由和可编辑配置页面已经删除。schema v24 会在与版本戳相同的事务中，
不可逆地把历史 `user_profiles.model_settings` 全部覆盖成 `{}`，并删除旧的逐用户健康状态。
如需把历史凭证留作外部记录，升级前先备份数据库；应用不会恢复或继续使用这些值。

模型调用超时、重试、输出预算与 batch 大小仍是普通 workload 调优项。`EMBED_DIM` 必须与绑定的
embedding 模型输出维度一致。KG 来源级并行仍由 `KG_JOB_CONCURRENCY` 控制，自适应抽取窗口使用
`kg_extract` 所绑定服务的容量；两者都不能覆盖服务 `max_concurrency`。

`OPENAI_COMPAT_MAX_TOKENS` 是没有工作负载专用覆盖时的生成输出上限；设为零时，这些调用
取消全局覆盖，但仍受模型服务声明的输出上限约束。`ANSWER_MAX_TOKENS` 限制最终答案，
`KG_EXTRACT_MAX_TOKENS` 限制抽取输出；两者设为非正数时，只是不传专用覆盖，仍沿用全局上限。
`REASONING_MAX_TOKENS` 限制规划与反思；`REPORT_SECTION_MAX_TOKENS`、
`REPORT_SYNTHESIS_MAX_TOKENS`、`REPORT_SUMMARY_MAX_TOKENS` 分别限制报告节起草、全篇证据蓝图
与最终编辑。这些推理/报告上限必须为正数。每个工作负载的输入与请求输出之和都必须适配绑定模型的
上下文窗口；这些预算与模型服务并发容量相互独立。

高级重试项 `OPENAI_COMPAT_MAX_RETRIES` 用于普通 chat，`KG_LLM_MAX_RETRIES` 用于 KG 调用，
对应超时分别是 `OPENAI_COMPAT_TIMEOUT_SECONDS` 与 `KG_LLM_TIMEOUT_SECONDS`。
`EMBED_RATE_LIMIT_RETRIES` 与 `EMBED_RATE_LIMIT_BASE_DELAY` 控制 embedding 限流重试次数和
指数退避。增加重试也会增加潜在等待时间，应按端点的实际表现调整。

抽取调优使用 `KG_WINDOW_TARGET_CHARS`（零为自适应，正数为固定目标）、`KG_WINDOW_MIN_CHARS`、
`KG_WINDOW_MAX_CHARS` 与 `KG_WINDOW_OVERLAP_CHARS`。`KG_WINDOW_WARN_THRESHOLD` 只报告窗口数
偏多，不截断文档。`KG_RELINK_ENABLED` 控制确定性孤立节点补连，`KG_INCREMENTAL_FUSION_ENABLED`
控制增量图融合，`KG_CONFLICT_RESOLUTION_ENABLED` 启用模型冲突裁决。合并预审分别使用
`KG_MERGE_CONFIRM_THRESHOLD` 判断自动确认合并、`KG_MERGE_SEPARATE_THRESHOLD` 判断保持分开。
这些效果与成本选择应在评测后作为高级覆盖添加，无需写进每份部署的 `.env`。

**按核数自动调参：** 本地 CPU 工作仍可按机器缩放：

```text
KG_CLUSTER_ANN_THREADS   # 概念聚类 hnswlib 线程；0（默认）= min(cpu核数, 32)
```

`scripts/dev.sh` / `scripts/prod.sh` 会通过 `scripts/autotune.sh` 调整本地 OMP/BLAS
线程，但不会改变任何模型服务容量。启动脚本的 `AUTOTUNE=0` 可关闭这项自动行为。

**数据库：**

PostgreSQL 连接池使用 `POSTGRES_POOL_MIN_SIZE` / `POSTGRES_POOL_MAX_SIZE` 配置大小，
`POSTGRES_POOL_ACQUIRE_TIMEOUT_SECONDS` 限制等待连接的时间；
`POSTGRES_STATEMENT_TIMEOUT_SECONDS` 与 `POSTGRES_LOCK_TIMEOUT_SECONDS` 分别限制单条语句和
数据库锁等待。离线维护的整表操作、知识图谱整理里的两条整表流式读（关系图与按来源的
对象扫描），以及整理时写概念簇的每一页（同一对象类型每 2 万个成员一个事务），会在各自的
事务内把语句超时抬到至少 600 秒（只抬不压：配置的值更大则保持，`0` 仍表示禁用；事务结束
即复原），其余语句仍受这个值约束。按数据库资源与并发工作负载联合调整；这些高级项只用于 PostgreSQL，
`SHADOW_DATABASE_URL` 的迁移用途见前面的后端选择说明。

```text
DB_BUSY_TIMEOUT_MS      # SQLite busy_timeout（毫秒，默认 30000）
DB_WRITE_LOCK_STATS         # 开启进程级 SQLite 写锁 wait/hold 观测（默认 true）
DB_WRITE_LOCK_WARN_MS       # wait/hold 超过此毫秒数即记一条限流的 db_write_lock_slow 事件（默认 200）
DB_WRITE_LOCK_FLUSH_SECONDS # 周期性 db_write_lock_stats 快照的发出间隔（秒），也是 db_write_lock_slow 按调用点的限流窗口（默认 60）
SQLITE_CACHE_SIZE_KB    # 每连接 SQLite 页缓存(KB,负值=KB)。连接按线程复用,总内存≈线程数×|值|（默认 -16384）
DATABASE_URL            # 当前数据库 URL；开发/生产使用 PostgreSQL；未配置兜底：sqlite:///.local/silicon_notebook.db
SILICON_NOTEBOOK_STORAGE_DIR   # 上传文件存储目录（默认 .local/storage）
SILICON_NOTEBOOK_SYNC_ENV      # 本部署在跨环境笔记本同步里的名字（默认空；见运维文档）
SILICON_NOTEBOOK_SYNC_KNOWHOW_HISTORY # sync export 是否同时带 Knowhow 编辑历史（默认 false；只在导出端生效）
```

Ask 同步取消端点可能跨越多个数据库事务，也可能等待进程内写锁或后端特有的连接锁。
现有部署项不能给出可强制的整请求期限，因此浏览器只保留一条取消请求直到服务端响应，
不采用猜测的客户端超时。

**来源文件上传：**

```text
SOURCE_UPLOAD_MAX_MB    # 单个上传来源文件的最大大小（默认 50）
```

`SOURCE_UPLOAD_MAX_MB` 必须是 1–1024 的整数；1 MB 严格等于 `1024 × 1024` 字节。后端从
Settings 派生字节上限，并对 multipart 的每个来源文件权威执行（413 会带当前上限）。
用户登录后，浏览器从 `GET /api/system/config` 取得解析后的字节上限，在添加来源弹窗
显示并即时拒绝超限选择，发送 multipart 前还会复查暂存文件。前后端还会固定限制每次
multipart 请求最多 20 个文件，避免可配置的单文件额度叠加成无界临时 spool。旧标签页和
直接 API 客户端仍始终以后端为准。同源部署下，Next.js external rewrite 还需要整次请求的
传输上限：其独立默认值只有 10 MiB，会在后端执行 `SOURCE_UPLOAD_MAX_MB` 之前截断合法的
multipart 上传。前端构建从同一个单文件设置、固定批量数和有界 multipart 余量推导该传输
上限，不增加第二个用户可见配置。离线 standalone 包按协议允许的最大值构建传输层，因此
目标机运行时 `.env` 仍可选择任一合法的 `SOURCE_UPLOAD_MAX_MB`。

**URL 来源导入：**

```text
URL_IMPORT_TRUSTED_PROXY_HOSTS  # URL 导入 SSRF 公网地址检查的受信插件代理 origin 豁免名单，逗号分隔（默认空 = 不豁免）
```

URL 导入链路拒绝解析到私网/回环/保留地址的出站 URL。与本服务同机部署的插件代理
（例如 `http://127.0.0.1:8100` 上的签名 PDF 下载代理）天然落在这类地址上；把它的
origin 写进此名单后 URL 导入才能触达。每项必须带 `http://` 或 `https://` scheme——
裸 `host:port` 会被整项静默忽略。匹配按 origin 精确进行（`scheme://host:port`，
统一小写、默认端口显式归一——不同端口就是不同 origin），命中只跳过导入探测与解析
下载中的「公网地址」检查；协议/凭证/端口形态检查照常生效。名单只来自本部署配置——
请求输入永远改不了它。浏览器和插件端口导入的探测都会用部署名单检查初始 URL；
命中 origin 后，只有仍指向同一归一化 origin 的重定向继续享有内网豁免；跨 origin
跳转即使目标也在名单内，仍须通过公网地址检查。解析下载半程也按名单对
所有匹配的 URL 来源生效，含重解析。受信代理可返回 `text/markdown` 快照：普通界面
「导入」按钮也能将其作为 `.md` 来源交给内建 Markdown 解析器，不经过 MinerU；
其它 origin 仍只接受 PDF 直链。只把你信任到这个程度的 origin 写进名单。

逐步推理 Ask 的可选外扩先用 `gap_consult_query` 选择已描述的站外来源并为每源准备
检索词，有摘要时再用 `external_evidence_answer` 生成独立、未经核验的补充段。示例
把两项都绑定到 `general`，关闭 thinking。查询 workload 未绑定或失败时不会调用
站外 contributor；补充 workload 未绑定时已草拟正文保持原样。来源描述、两次可选
模型阶段和 contributor 调用共用 `ASK_GAP_CONSULT_TIMEOUT_SECONDS`（默认 4 秒，
`0 < x ≤ 30`），各阶段没有独立预算。

**检索：**

高级排序项中，`PPR_DAMPING`、`PPR_TOL`、`PPR_TOP_CHUNKS`、`PPR_VARIANT_EDGE_WEIGHT`
分别控制图传播、收敛、结果选择与别名边权重；`PPR_EMB_SYNONYM_ENABLED`、
`PPR_EMB_SYNONYM_THRESHOLD`、`PPR_EMB_SYNONYM_TOPK`、`PPR_EMB_SYNONYM_MAX_ENTITIES`
控制合成同义边及其构建成本。`CHUNK_MMR_LAMBDA` 平衡文本块相关度与多样性，
`EVIDENCE_TAU_LOW` / `EVIDENCE_TAU_HIGH` 控制接地阈值。这些项不进入常用示例，覆盖前应
评测效果与成本；实际检索路径决定哪些参数生效。
`KG_ISOLATED_RANK_PENALTY` 降低孤立节点的排序分数，不改变其相关度值；
`QUERY_REWRITE_ENABLED` 控制问答前的查询改写/扩展。

全局问答的 `GLOBAL_ASK_CANDIDATE_LIMIT` 控制跨库合并证据，
`GLOBAL_ASK_HISTORY_TURNS` 控制允许进入上下文的既往完成对话。
`GLOBAL_ASK_KEYWORD_ARM_ENABLED`（默认 `true`）让全局问答的双语关键词补召回逐库各跑一次；
设为 `false` 是回退，全局问答重新关闭这条臂（见产品参考）。
`GLOBAL_ASK_EXACT_ARM_ENABLED`（默认 `true`）对精确标识符查找臂做同样的事（仍受 `EXACT_LOOKUP_ENABLED`
约束）；设为 `false` 时全局问答关闭这条臂。
`GLOBAL_ASK_ELEMENT_ARM_ENABLED`（默认 `true`）对 `reasoning` 的原文元素检索臂（`search_elements` 动作与
首轮全空时的自动补腿）做同样的事，合并总数以单库元素上限封顶；设为 `false` 时全局问答关闭这条臂，
`search_elements` 也重新从动作目录里移除。
`GLOBAL_ASK_MAX_NOTEBOOKS`、`GLOBAL_ASK_MAX_CONCURRENT`、`GLOBAL_ASK_RETRIEVAL_CONCURRENCY`、
`GLOBAL_ASK_RETRIEVAL_TIMEOUT_SECONDS`、
`GLOBAL_ASK_NOTEBOOK_TIMEOUT_SECONDS` 和 `GLOBAL_ASK_SHUTDOWN_TIMEOUT_SECONDS` 分别控制范围
受理、进程容量、跨库检索并行度及检索/关闭预算。`GLOBAL_ASK_RETRIEVAL_CONCURRENCY` 是所有全局
run 共用的那**一个**进程级执行器的大小；`GLOBAL_ASK_RETRIEVAL_TIMEOUT_SECONDS` 约束的是**一次**
联邦检索调用而不是整次作业，`reasoning` 每轮检索各花一份。`GLOBAL_ASK_MAX_NOTEBOOKS` 的产品上限是 8，
配置更大的值不通过校验。**升级须知：** 此前把它设成大于 8 的部署（旧默认值是 32）升级后 Settings 校验会失败、后端起不来；升级前请删除该变量或改成不大于 8。PostgreSQL 连接池预算要同时计入这两个并发旋钮：任务线程自身做权限
复核与进度保存各占一条连接，进程级共享的检索线程池每个忙碌执行位再占一条，因此启动告警按
`GLOBAL_ASK_MAX_CONCURRENT + GLOBAL_ASK_RETRIEVAL_CONCURRENCY` 计。chunk 臂自己的扇出
（`CHUNK_FANOUT_MAX_WORKERS`）同样计入：它的每个工作位各发一次数据库查询，漏算会把一个仅靠
库内 chunk 臂就能打穿的配置误判为安全。
`GLOBAL_ASK_MIN_RELEVANCE` 和 `GLOBAL_ASK_RELATIVE_RELEVANCE` 在逐库保底前过滤弱候选，
应按代表性问题评测后调节。没有语义召回的库使用有界词法降级。
`CHUNK_FEDERATION_ENABLED=0` 既不关掉全局问答，也不让它回到单库短路：全局 run 退化为只检索
第一个解析库的单腿联邦。
模型上下文复用 `CHUNK_ANSWER_BUDGET_CHARS`；`query_rewrite` 和 `ask_answer`
沿用既有模型服务配置，无需新增模型端点。精确默认值与边界见
[全局问答](./product-and-api_zh.md#全局问答)。

通用问答的文档介绍复用 `CHUNK_ANSWER_BUDGET_CHARS` 限制证据上下文。
`DOCUMENT_OVERVIEW_MAX_ELEMENTS`（默认 64，最小 2）限制单篇文档读取的原始解析元素数，
取样包含最后一个位置。这是部署侧成本与覆盖预算，不保证完整章节覆盖。
库内文档介绍复用请求已有的枚举预算。这个旋钮现在同时约束逐步推理 `read_document`
动作的按篇取样元素池（见下方 `REASONING_MAX_DOCUMENT_READS`）——两条路径共用同一个
部署成本上限，不是各自独立的预算。

```text
RETRIEVAL_TOP_N         # 推理/报告合成证据预算下界（默认 20）
REASONING_PER_QUERY_LIMIT # 不带检索档位的兼容调用每查询取数
REASONING_TOP_N_PER_QUERY  # 自适应预算：每个方面（子查询，含社区兄弟）保底席位（默认 3）
REASONING_TOP_N_CAP        # 自适应预算上限；对比题按方面数扩容（默认 36）
ASK_RELATED_KNOWLEDGE_LIMIT # Ask 响应中展示的相关 KG 条目上限
QUERY_REFINE_MAX_ITEMS / ASK_CONTEXT_RELATION_LIMIT # Ask 上下文中的精炼要点和排序关系条目上限
CHUNK_KG_NODE_SEED_TOP_N / CHUNK_KG_RELATION_SEED_TOP_N / CHUNK_KG_MAX_DEPTH / CHUNK_KG_FAN_OUT # chunk×KG overlay 护栏
CHUNK_GRAPH_RESERVE        # 为已过相关度门槛的纯图路径 chunk 预留席位（默认 0；评测后可设 1）
EXACT_LOOKUP_ENABLED       # 精确标识符通道：按 `set_db` 这类完整命令名整节取齐（默认 true）
EXACT_LOOKUP_MAX_IDENTIFIERS       # 每个问题最多探测几个名称（默认 3）
EXACT_LOOKUP_FTS_K                 # 每个标识符的精确命中采样窗口，用于挑选小节（默认 50）
EXACT_LOOKUP_MAX_SECTIONS          # 每个问题最多取齐几个小节（默认 3）
EXACT_LOOKUP_MAX_CHUNKS_PER_SECTION  # 每个小节最多取几块（默认 12）
EXACT_SECTION_RESERVE      # mix 最终选择为这些块预留的席位，仍在既有预算内（默认 4）
REASONING_EXACT_RESERVE    # reasoning 合成装配为精确通道 chunk 预留的前缀席位，只改顺序不扩预算（默认 4，0=关闭）
```

**行为变化——这几项不再决定深度报告逐节深挖的预算。** 逐节深挖现在把报告自己的
「研究深度」映射到与逐步推理「检索档位」同一张五档预算表，并整行下传；数值契约在
`docs/product-and-api_zh.md`（「大纲便签与按节合成」与档位表），不在这里重复。

* `REASONING_TOP_N_PER_QUERY` / `REASONING_TOP_N_CAP`——报告路径完全不再读取，
  该节的最终相关性预算由档位的每方面席位与上限决定。
* `RETRIEVAL_TOP_N`——不再是报告节的证据预算下界（改由档位的 floor 决定）；它仍然
  约束「按已确认检索方向补检索」那一路的有界取数。
* `REASONING_MAX_SUBQUERIES`——报告路径不再读取。它连**默认**的深度 2 也受影响：该
  档每节首轮子查询为 5，而按配置推导的旧路径是 `REASONING_MAX_SUBQUERIES + 1`
  （默认值下为 6）。

所以调大这四项已经不会让报告更宽，要更宽请调高研究深度。逐步推理的 `mix`
模式，以及任何不带档位的推理调用，仍照旧读取它们。

报告节此前从配置取的两项**上下文装配**预算同理，改由档位自己的数值决定：

* `ANSWER_CONTEXT_BUDGET_CHARS`——不再是报告节的 KG 上下文预算（改由档位的
  `kg_context_chars` 决定：4000/6000/8000/12000/16000）。它仍然决定逐步推理答案
  上下文的预算。
* `REPORT_SECTION_CHUNK_BUDGET`——报告带研究深度时不再读取（改由档位的
  `chunk_context_chars` 决定：12000/30000/50000/80000/120000；直接原文段的字符
  子预算仍按同一比例从它派生）。不带深度的调用方仍用它。

报告节进入 prompt 的直接原文段条数同样按档位的 `answer_element_items` 封顶
（4/6/8/12/16），并按检索相关度择优而非插入序切片。

**精确标识符通道：**问题里点到可精确查找的名称（`set_db`、`place_opt_design`、
`config.yaml`）时，检索先精确定位它所在的小节，再把整节取齐，避免一条命令的参数表
和示例被切散后又被预算截掉。

这条通道的闸比普通词法召回用的标识符抽取更窄，差别是一个成本决定：带 `_` 或 `.`
的名称一律放行，而只用连字符连接的词必须含数字。于是 `GPT-4`、`v1-2` 会探测，
`state-of-the-art`、`real-time`、`end-to-end` 不会。后面这批词出现在相当大比例的
分析型问题里（实际上深度报告的每一节问题都含一个），而每个词都要付一次真实的子串
探测——2 万块规模的库上实测 16 毫秒 / 50 命中——一旦命中还可能把整整一章推进答案的
证据预算。它们仍留在词法召回里，那边多一个 OR 词项几乎不花钱。

「整节取齐」依赖标题面包屑，而面包屑是 Markdown 解析路径才有的东西。MinerU 解析的
来源（PDF/DOCX）没有面包屑，通道在那里退回到「精确返回命中的那些块」。这仍然是本
特性要的效果——参数表能被救回来——但它不是整节补全，所以手册是 PDF 的库，收益会
小于手册是 Markdown 的库。

通道自身零模型调用、零 embedding；但在 mix 回答路径上它取回的 chunk 会一并进入既有
的一次 rerank 调用，最多给那一次请求多加
`EXACT_LOOKUP_MAX_SECTIONS × EXACT_LOOKUP_MAX_CHUNKS_PER_SECTION` 篇文档。所有查询
都受上面这些参数硬界约束；问题里没有这类名称时不会多发一次查询。只作用于当前笔记本，
挂载的参考库刻意不在范围内。

**有界 KG 关系补全：**这是默认严格关闭的部署实验。它按来源代次绑定的持久
`(source_id,id)` keyset 水位逐页推进，每页只做索引化关系检查和有界的同源 FTS/ANN 候选，
绝不全扫整本书或整个 notebook。`shadow` 仅记录 proposal / verifier 聚合统计而不写库；`write`
把通过双阶段校验的关系以 `pending` 写入。两个启用模式仍必须命中 notebook allowlist 或稳定哈希灰度。每次调用只 hydrate 当前有界页中受限的证据 ID；pending 水位会另行重新入队，进程重启后由启动恢复再次调度当前来源代次。水位按模式隔离：两个启用模式互切时会在同一事务内先发布新模式的可恢复游标，再把旧 pending 游标标为 `stale`；切到 `off` 时只标旧游标且不排替代任务。

```text
KG_RELATION_COMPLETION_MODE              # off（默认）| shadow | write
KG_RELATION_COMPLETION_NOTEBOOK_ALLOWLIST # 逗号分隔 notebook id；* 匹配全部
KG_RELATION_COMPLETION_ROLLOUT_PERCENT    # 未命中 allowlist 的稳定灰度（默认 0）
KG_RELATION_COMPLETION_MAX_OBJECTS        # 每个 keyset 页的 anchor 上限（默认 160）
KG_RELATION_COMPLETION_MAX_PAIRS          # 下发的有向候选对上限（默认 120）
KG_RELATION_COMPLETION_SECTION_QUOTA      # 每个来源 section 的候选上限（默认 24）
KG_RELATION_COMPLETION_BATCH_PAIRS        # 每个 proposer/verifier batch 的候选数（默认 24）
KG_RELATION_COMPLETION_MAX_BATCHES        # 每轮最多模型 batch 数（默认 4）
KG_RELATION_COMPLETION_EXCERPT_CHARS      # 每个候选证据摘录字符上限（默认 800）
KG_RELATION_COMPLETION_MAX_PAGES_PER_RUN  # 每次调用最多 keyset 页数（默认 4）
KG_RELATION_COMPLETION_NEIGHBOR_TOP_K      # 每个 anchor 的 FTS/ANN 邻居数（默认 8）
KG_RELATION_COMPLETION_CANDIDATE_OVERFETCH # 候选 ID hydration 总上限（默认 64）
KG_RELATION_COMPLETION_BATCH_CHARS         # 每个模型 batch 的序列化字符上限（默认 48000）
```

该阶段复用已有 `kg_extract` proposer 与 `kg_refine` verifier workload。最后一个短事务会复核
source/run 代次仍是当前值，并确认所有对象与证据元素仍归属该来源，然后保存 verifier 看到的同一段服务端 excerpt，因此 reparse/delete 竞态写入零行。上述数值护栏均必须为正数（batch 字符至少 512）；非法配置无法启动，运行时零值也会 fail-closed 且不推进水位。上线应先用显式 allowlist + `shadow`，观察 `kg_relation_completion` 聚合事件，再只把选中的
notebook 切到 `write`；聚合事件名为 `kg_relation_completion_done`。

**可伸缩检索索引：** 规模大到不可拷贝的 notebook（与 notebook 拷贝/分享判定同一阈值——
字节数或 chunk+node 行数超过配置上限）会自动构建/刷新检索索引，无需手动点按钮或跑 CLI：
在来源抽取完成后、KG 重建后，以及查询首次发现无索引时兜底触发。默认会排队到低峰窗口而非
立即构建。

```text
SCALE_INDEX_AUTO_ENABLED   # 为大库自动构建/刷新检索索引（默认 true）
SCALE_INDEX_AUTO_WHEN      # "idle"=排队到低峰窗口（默认）｜ "now"=立即构建
STARTUP_PRELOAD_SCALE_INDEXES # readiness 前加载全部已发布 scale 索引、启用 ANN 与安全的单索引 PPR core（默认 true）
SCALE_IDX_CACHE_MAX        # scale 索引常驻上限；开预加载时必须不少于存量有效索引数（默认 8）
SCALE_IDX_CACHE_MAX_LARGE  # 估算 ANN 矩阵超过 SCALE_IDX_LARGE_BYTES 的大索引常驻上限；预加载也必须覆盖全部已发布大索引（默认 2）
SCALE_IDX_LARGE_BYTES      # runtime LRU 与启动预加载共用的大索引分类阈值（默认 8GiB）
SEARCH_CONCURRENCY_LIMIT   # 笔记本全文搜索的进程级并发上限，HTTP /search 路由与 MCP search 工具共用一个闸（默认 4，对齐前端集合页自身的搜索扇出档位）。等待发生在事件循环上（不占线程、不占数据库连接）且无超时——结果只会延后、绝不收窄。这是部署成本预算：POSTGRES_POOL_MAX_SIZE 较小的主机应调低；只有池有余量时才调高。
SCALE_BUILD_CONCURRENCY    # 进程内同时执行的 scale 索引 build/fold 操作上限（默认 2）。此前每个构建都是裸的无界 daemon 线程，低峰调度器可能把整条 idle 队列一次性全部起线程、在同机上打出一次内存/CPU 峰值；超出上限的构建会先阻塞在这道闸前，构建本身一旦真正开始执行，耗时不受影响。
SCALE_BUILD_FAILURE_BACKOFF_SECONDS     # 同一 notebook 的 scale build/fold 失败后，**自动**重跑（调度器/发布后 follow-up——不含用户显式点击「立即重建」）前的最短等待（默认 60）。指数退避：每次连续失败翻倍。
SCALE_BUILD_FAILURE_BACKOFF_MAX_SECONDS # 该指数退避的封顶值（默认 1800），让持续失败的 notebook 重试间隔越拉越开而不是无界增长，同时仍能避免背靠背重跑——一次又一次立刻撞上同样会失败的构建、白白占掉并发 slot。
```

**笔记本删除作业**（批 3·W1 PR-3 阶段 A——完整六相位作业见设计规格
`docs/superpowers/specs/2026-09-01-batch3-w1-delete-jobization-design_zh.md`）。
`DELETE /api/notebooks/{id}` 提交一次单行 tombstone（`notebooks.status='deleting'`）
后立即返回 202；真正的数据库与磁盘清理由此后在这个独立后台池里执行。

```text
NOTEBOOK_DELETE_CONCURRENCY               # 进程内同时执行的删除作业上限，独立于 BACKGROUND_MAINTENANCE_CONCURRENCY（LLM 量级重建）与 BACKGROUND_LIGHT_JOB_CONCURRENCY（秒级单表工作）——删除两者都不是：它长时间运行、CPU 占用低、I/O 占用高，独立预算才不会被这两个兄弟池饿死或饿死它们（默认 1；可配 1 或 2）
NOTEBOOK_DELETE_SWEEP_SECONDS             # 删除作业扫尾双驱动的轮询间隔：重排孤儿活跃作业行（worker 在某相位中途死掉，或 KG 重建 quiesce 等待超时）与为仍处 'deleting' 却没有作业行的笔记本补建作业行（默认 300，与 checkup H4/H5 缓存 TTL 同量级）
NOTEBOOK_DELETE_QUIESCE_TIMEOUT_SECONDS   # 删除作业等待该笔记本上已在跑的知识图谱构建/重建/关联自行停下的总超时——绝不会在重建仍在写入时被强行推进；超时后交回扫尾按正常节奏重排（默认 1800，覆盖一批最坏情形的 LLM 抽取耗时并留裕度）
NOTEBOOK_DELETE_FINALIZE_TIMEOUT_SECONDS  # 仅 PostgreSQL：删除作业单事务收尾步骤（围栏 + 归档 + 删四张直接围栏的表 + DELETE FROM notebooks）的可选事务级 statement_timeout 覆盖值。默认 0 = 不设置，沿用池自身的 POSTGRES_STATEMENT_TIMEOUT_SECONDS。这是一个「收紧」旋钮而非「放宽」旋钮：收尾事务正常在个位数秒内完成，远低于池自身超时，所以任何非零值都只会让失败更快暴露、绝不会更慢。启动校验拒绝任何超出 `0 < 值 ≤ min(120, POSTGRES_STATEMENT_TIMEOUT_SECONDS)` 的非零值——与上面 POSTGRES_CHUNK_FTS_TIMEOUT_SECONDS 同一族交叉校验器。
KG_GRAPH_DRAIN_PAGE_ROWS                  # delete_notebook_kg 预排水的行预算（批 3·W1 T-5a）：一个值同时作每批页大小（每批一条有界 DELETE、一个写事务）与「留给终局原子重置」的每表残余阈值。按部署的 statement timeout 定尺——默认 2000 在 180s 的 POSTGRES_STATEMENT_TIMEOUT_SECONDS 下余量充足；低配部署可调小以缩短单批写锁/语句时长，代价是批次更多、半清窗口更长（默认 2000；50-20000,上限压在 SQLite 默认 SQLITE_MAX_VARIABLE_NUMBER 之下——排水页把选中 id 作为 SQL 参数逐个绑定）
KG_DERIVED_BUILD_TTL_SECONDS              # 代际重建（批 3·W2）在飞认领的崩溃兜底 TTL。⚠ 这不是正常释放通道：失败路径由 rebuild 的 finally CAS 即时释放，TTL 只救「进程连 finally 都没跑到」的 kill -9/掉电。数值围栏（下限 1800 由启动校验强制）：必须显著大于该部署一轮全量重聚簇的最坏墙钟——生产 484GB 库在 30-60 分钟量级，默认 4 小时留了余量；设得过小会把仍在跑的重建当尸体抢占，双方翻转双 CAS 互相作废、整库空转。活认领在阶段边界与 LLM 阶段的分块回调处有心跳续租（codex #671 R13），claimed_at 持续前进——TTL 抢的只会是真尸体；心跳失败最坏退回固定 TTL 语义。除非有实测的更快重建墙钟，不要调小（默认 14400；≥1800）
KG_CATCHUP_SKEW_SECONDS                   # 代际翻转后单遍催收的时钟偏斜余量：重放退休代里 created_at ≥「翻转锚点 − 该余量」的融合行。锚点取 DB 服务端时钟，余量兜的是行时间戳的应用时钟偏斜与长事务可见性偏差。方向性围栏：调大只是多重放几行（幂等安置无害），调小才有漏行风险——除非确证全部写进程与 DB 时钟偏差远小于默认值，不要调小（默认 300；≥0）
INDEXING_PIPELINE_SWITCH_MAX_OBJECTS      # 批 3·W3(决策 D3):活跃对象数超过该值的笔记本锁定「切换到自定义索引管线」(切回内建豁免)。数值围栏:按 WR-2 病灶规模(整库重建发布事务在百万级对象上不可完成)定,默认 20 万;刻意不用拷贝阈值(NOTEBOOK_COPY_MAX_ROWS=5000,低三个数量级会误锁普通库)。计数走 count_active_objects 的 seq-gated memo(默认 200000;≥1000)
KG_GENERATION_REAP_PAGE_ROWS              # 残代回收每页行数（rebuild 预回收 / communities 发布前回收共用；启动恢复用自己的常数与全局页预算）。与 KG_GRAPH_DRAIN_PAGE_ROWS 同族同界：每页一条有界 DELETE、一个写事务，页间释放写锁（默认 5000；50-20000）
KG_FINDINGS_MAX_CANDIDATE_PAIRS           # 图谱分析问题清单「疑似重复导入」(F2) 前缀过滤连接生成的候选对数上限（含重复：两个来源每共享一个前缀概念就生成一次）——成本预算，不是判定口径（口径阈值是代码里的具名常量，随规则版本写进账本）。候选对数随来源数增长、生产规模推算不出（待只读演练实测）。生成阶段实测瞬时内存约 25 字节/生成对，默认上限下约 125 MB；验证阶段按元素预算分批，峰值与候选对数无关。触顶时只验证上限以内的候选，账本如实记 candidates_truncated 与 candidate_pair_generations，「疑似内容错配」的重复伙伴排除也随之标为不完整，两次分析之间不做对比——绝不静默。调大只换更多瞬时内存与耗时（默认 5000000；1-100000000）
KG_ATTRS_CONTEXT_CHARS                    # 图谱节点属性：公式「识别符号说明」送给模型的上下文总字数（公式的证据元素加上同一来源的下一个元素，合计截断到这个字数）。⚠ 这是 Gate 0 公式结论的测量参数：生产上修改它，Gate 0 的公式结论即失效，必须重测（默认 1200；≥1）
KG_ATTRS_PAIR_WINDOW                      # 图谱节点属性：公式符号说明核验时，原文里一条含义与它的符号之间允许的最大距离（按归一化后的字符数计），超过就拒绝这一条。⚠ 同为 Gate 0 公式结论的测量参数：生产上修改 KG_ATTRS_PAIR_WINDOW 或 KG_ATTRS_CONTEXT_CHARS，Gate 0 的公式结论都会失效，必须重测。重测工具是 `cd backend && PYTHONPATH=. python -m app.eval.kg_attrs_calibration extract-en|prepare|render|ingest|report`（`app/eval/kg_attrs_calibration.py`，在 CI 之外运行）：`prepare` 不带 `--confirm-budget` 只打印「端点主机 × 池 × 调用类别」的调用数与字符数；本机库原文要发给模型还必须另加 `--allow-local-content-egress`；复核页、标注与报告只写在主 checkout 被 git 忽略的 `.local/kg_attrs_gate0/` 下（默认 120；≥1）
KG_MERGE_SQUASH_CANDIDATES_MAX            # 待确认合并「同名不同写法」候选档（种子只差标点造成的空格的合并后知识对象，每组一颗星）每次全量合并至多写入的候选对数——成本上限，不是判定口径（判据是去掉空格后种子相同）。触顶时只保留成员最多的那些组，发 kg_merge_squash_candidates_capped 事件（total / kept），绝不静默。0 = 这一档不出候选（默认 1000；0-100000）
GRAPH_FETCH_PAGE_ROWS                     # 离线 scale build 读侧分页的每页行数预算（批 3·W4，codex #676）：图侧 keyset 分页（graph_rows 的对象/关系/块/簇四腿、active_object_graph_rows、id_element_rows、notebook_object_evidence_rows_paged）与 embedding 向量分页（embedding_pages）共用同一个值——此前是生产代码里的 10_000 字面量。界住的是驱动的单语句结果缓冲：行宽大的表（如 evidence 是大 JSON 的库）每行 ~4KB 时，10k 行/页 ≈ 40MB，受限部署可调低以缩小单页瞬时占用，代价是分页往返更多；调高只是用更大的瞬时缓冲换更少往返。上限防误配成事实上的整表扫描（默认 10000；100-200000）
```
⚠ 容量预期（批 3·W2 代际化）：三张派生表（concept_clusters/communities/
community_members）的稳态占用约为改造前的 **2×**——翻转后退休代刻意保留一整轮
（跨翻转在飞读者的宽限期），唯一回收口是下一次 rebuild 的预回收与启动恢复。两次
rebuild 间隔越长，双代共存期越长；按 2× 的行数与索引体量规划磁盘与 autovacuum。

开启启动预加载后，`/api/ready` 会在 `preloading_indexes` 阶段持续返回 false。任一必需
工件损坏、存量已发布索引数超过 `SCALE_IDX_CACHE_MAX`，或其中大索引数超过
`SCALE_IDX_CACHE_MAX_LARGE`，启动都会保持 not-ready，不把冷加载
转嫁给首位用户。应按全部常驻索引配置 cache 与 RAM。只有在需要进入 UI/维护流程重建损坏索引
时才临时设 `STARTUP_PRELOAD_SCALE_INDEXES=false`，修复后恢复。`scripts/backend.sh start` 默认等待
1,800 秒并打印 readiness 阶段变化；极慢磁盘可用 `START_TIMEOUT_SECONDS` 覆盖。

预加载边界覆盖可复用的落盘工件、ANN handle 和每个 ScaleIndex 的 self-only PPR
transition/chunk-id core。它刻意不在启动时物化每一种跨 notebook mounted 组合图：当前多
participant 拼接会复制完整 node map，并可能还原全部 CSR 边；对所有挂载组合这样做会让一个
千万节点图成倍膨胀直至启动 OOM。跨库组合图在获得有界/共享表示前继续按需构造。严格保证
只覆盖启动时已经发布的工件集合；运行中 build/fold 或新增第
`SCALE_IDX_CACHE_MAX+1` 个索引仍走既有在线发布路径，应在变更前扩容并重启以重新建立
readiness 保证。

**检索热缓存（VectorCache）：** 进程内按「键族」分池的版本化缓存，装着 embedding 矩阵、
分词语料、rustworkx 图、簇映射等条目，单条可达 GB 级。此前只有一道全进程 32 条的总上限，
而单个大库自己就要占十几条，两三个活跃库互相挤兑——被挤掉的恰是冷载最贵的那些。现在按族
分池，总上限退居兜底，内存由字节预算兜底。

```text
VECTOR_CACHE_PER_FAMILY_ENTRIES # 每个键族可常驻的**笔记本数**（默认 8，与 SCALE_IDX_CACHE_MAX 同一「几个库同时活跃」口径）。注意单位是笔记本不是条目：`matrix` 族每库存 4 条（四张 embedding 表），所以它的条目额度是 8×4=32。调小它就是「同时保温几个库」调小。
VECTOR_CACHE_MAX_ENTRIES        # 全进程条目总数兜底（默认 128 ≈ 16 族 × 8 库；本版本之前是 32，那个值会让分池买不到东西）。它不该是常态约束，只防族数意外爆炸。
VECTOR_CACHE_MAX_BYTES          # 常驻条目的**估算**字节预算（默认 16GiB，0=关闭）。超预算按全局 LRU 回收。估算按类型（numpy/scipy 用真实 nbytes，rustworkx 按节点+边数，容器按条目数×名义单价），是数量级估计而非精确会计。
```

RAM 配比：这三个旋钮与 `SCALE_IDX_CACHE_MAX` 一起决定进程常驻内存的上界。小内存部署
（<32GB）建议先把 `VECTOR_CACHE_PER_FAMILY_ENTRIES` 调到 2–4（等于「只同时保温 2–4 个
库」），再把 `VECTOR_CACHE_MAX_BYTES` 调到物理内存的三分之一左右；两者都调小时不必再动
`VECTOR_CACHE_MAX_ENTRIES`。⚠ 不要把 `VECTOR_CACHE_PER_FAMILY_ENTRIES` 调到低于**一次
提问的参与库数**（active + 挂载的参考库）：矩阵被逐出会让关系语义打分整段跳过（日志里
是 `relation semantic scoring skipped` 这条 warning），那是问答质量下降，不只是变慢。

**Notebook 拷贝 vs 只读分享——规模闸：** 分享一个 notebook 时,库足够小就给「深拷贝」,
否则给只读「加入」。「足够小」(以及上面那条不可拷贝阈值)是同一组界限——必须**同时**低于
全部三条才算可拷贝。深拷贝会把该 notebook 的**每一张表**读进内存做 id 重映射,所以最后一条
对这个总量单独封顶,与 chunk+node 数无关:

```text
NOTEBOOK_COPY_MAX_BYTES          # 源文件总字节上限（默认 50MB）
NOTEBOOK_COPY_MAX_ROWS           # chunks + 知识对象 行数上限（默认 5000）
NOTEBOOK_COPY_MAX_SNAPSHOT_ROWS  # 深拷贝将物化的「所有表」总行数上限(含 relations/embeddings/
                                 # elements/knowhow)——纵深护栏:图/向量扇出远超 chunk+node 数时
                                 # 不至于把拷贝 OOM;超过即改为只读分享（默认 200000）
```

笔记本导入（`scripts/cli.sh notebook import`，见 docs/operations_zh.md「笔记本单文件导入」）写在一条
隐藏哨兵行后面，`updated_at` 是它的心跳；失败的导入若超过上面两个行数上限，改由分批删除作业删除，而不是
一个事务删完：

```text
NOTEBOOK_IMPORT_STALE_SECONDS    # 心跳早于该秒数的导入哨兵在服务启动时被收割(交给删除作业):
                                 # 导入进程已死。只收笔记本导入(sync_origin 为空),从不碰同步
                                 # 镜像（默认 3600；60..604800）
```

**网页导出与导入笔记本**（产品契约见[产品参考](./product-and-api_zh.md#笔记本导出与导入snbk)，文件与恢复见
[运维文档](./operations_zh.md#网页导出与导入作业)）：

```text
NOTEBOOK_TRANSFER_WEB_MAX_MB     # 网页导出的一个文件与网页导入的一次上传的上限，单位 MB
                                 # （1 MB = 1024 × 1024 字节；默认 512；1..1024）。笔记本原文件超过它时
                                 # 导出在提交时就被拒（413），写入中超过它就中止；上传一超过它就被拒。
                                 # 更大的笔记本走命令行
NOTEBOOK_TRANSFER_TTL_SECONDS    # 已结束的作业及其导出文件保留多久，到期后连同残留的 part 文件一起
                                 # 删除（默认 86400；600..604800）
```

- **单 API 进程。** 作业、下载票据与每人作业名额都在 API 进程的内存里（另有每个作业一份 sidecar，位于
  `<storage>/transfers/`）。保持单 Uvicorn worker（`scripts/prod.sh` 固定 `--workers 1`），每个存储目录只跑一个
  API 进程：第二个进程看不见第一个进程的作业与票据。
- **Next 构建也读它。** 同源部署里 Next.js 的 rewrite 按一个上限克隆请求体，取上文「来源上传包络」与
  `NOTEBOOK_TRANSFER_WEB_MAX_MB` + 1 MiB（一次原始 `application/zip` 请求体，`frontend/next-upload-limit.mjs`）中
  较大者，在前端**构建**时定下。`scripts/prod.sh` 构建前导出根目录 `.env`，所以改 `NOTEBOOK_TRANSFER_WEB_MAX_MB`
  既要重启后端，也要重新构建前端；离线包（`scripts/pack.sh`）按最大值 1024 构建，运行时 `.env` 可以取任何合法值。
  Next 反代把上传整段缓存在内存里，这就是上限只到 1024、调大上限会多占前端内存的原因。浏览器从
  `GET /api/system/config`（`notebook_transfer_max_bytes`）读后端解析后的值；后端的流式 413 始终是最终裁决。
- **磁盘。** 上传与导出写在 `<storage>/transfers/` 下；按每个活跃用户「每个可同时进行的作业一个网页上限大小的在途文件」（每人上限见产品参考）加上保留
  `NOTEBOOK_TRANSFER_TTL_SECONDS` 的已完成导出预留空间。

**欢迎页候选问题：**

笔记本自动标题／描述也使用 `notebook_metadata` 调用类型。
`NOTEBOOK_METADATA_BATCH_CHARS` 控制每批来源信息的输入预算，
`NOTEBOOK_METADATA_BATCH_SOURCES` 控制稳定分组大小；较大资料集分层合并，
确保每个来源参与。该设置不改变单篇来源摘要模型原有的输入选择。精确范围及输出
护栏见[产品参考](./product-and-api_zh.md#笔记本标题与描述)，无需新增凭据或模型绑定。
校验通过的分组摘要复用已有 `LLM_CACHE_ENABLED` 缓存；关闭缓存不会改变覆盖范围，
但连续来源完成时无法复用之前的摘要，会增加模型工作量。

空白问答欢迎页复用 `notebook_metadata` 调用类型绑定的模型服务，无需额外的
模型凭据。服务不可用或生成失败时保留现有模板问题。建议结果使用每个应用
运行时独立的有界进程内 LRU 缓存，同一笔记本的新会话可复用，淘汰或重启后
重新生成。来源内容、模型与提示词指纹共同控制失效。模型输入明确只是文档
的部分内容，不是全文或全库读取；每项来源字段或摘录也遵守既有的
`EMBED_TRUNCATE_CHARS` 预算。

```text
NOTEBOOK_QUESTION_SOURCE_LIMIT    # 本库文档取样数量（默认 20，范围 1–200）
NOTEBOOK_QUESTION_INPUT_CHARS     # 来源 JSON 的总输入预算（默认 12000，范围 1000–100000）
NOTEBOOK_QUESTION_CACHE_ENTRIES   # 每个运行时缓存的笔记本代次数量（默认 128，范围 1–4096）
NOTEBOOK_QUESTION_RETRY_SECONDS   # 生成失败后的重试冷却秒数（默认 60，范围 1–3600）
```

**内容寻址缓存（LLM + 向量化调用）：**

内容完全相同的重复调用——同一模型、同一 prompt 或文本——直接复用上次结果，
不再重新请求模型；大规模重跑（例如对已处理过的库重新抽取）是主要受益场景。
缓存独立存放在自己的 SQLite 文件中，与主数据库分开。健康/可用性探测始终
绕过缓存，不会被一次缓存里的成功结果掩盖正在发生的模型服务故障。

```text
LLM_CACHE_ENABLED        # 内容寻址缓存总开关（默认 true）
LLM_CACHE_PATH           # 缓存文件路径（默认 .local/llm_cache_v2.db）
LLM_CACHE_SIZE_LIMIT     # 容量上限（字节）；超出后按最近最少使用淘汰（默认 2147483648 = 2 GiB）
LLM_CACHE_TTL_DAYS       # 条目最长保留天数，超期视为过期（默认 90）
```

*查看与清理缓存（仅管理员）。* 缓存键 = 模型名 + 请求内容原文，所以改 prompt、
换成另一个名字的模型都会自动失效，不需要做任何事。唯一需要手动清理的场景是
**同名模型背后的权重被替换**：模型名没变、缓存键就没变，旧答案会一直被回放到
90 天 TTL 到期为止。换过模型服务之后，把那个模型的缓存清掉：

```bash
# 看当前缓存现状：总量、命中率、按模型分布
curl -H "Authorization: Bearer $TOKEN" http://<host>/api/admin/cache

# 清掉某个模型的缓存（更换该模型服务之后执行）
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"tag": "<模型名>"}' http://<host>/api/admin/cache/evict

# 清空全部（必须显式给这个标志，没有「留空即全清」）
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"clear_all": true}' http://<host>/api/admin/cache/evict
```

第一条返回里的 `by_tag` 就是「有哪些模型名、各占多少条」，据此决定清哪一份。
清掉缓存永远是安全操作——下一次调用重新去问模型即可。

**检索 / KG 增强（GraphRAG + ToG-3 借鉴，Phase 1+2）：**

opt-in（默认关）与默认开混合。默认开：`ANSWER_CONTEXT_*`、`KG_QUERY_REFINE_ENABLED`，以及 KG 质量增强 `KG_REFINE` / `KG_GLEANING` / `KG_CONCEPT_DESC`。其余请**逐个开启**并用
评测脚本（`backend/app/eval`）验证——RRF + 重排 + 精炼三个全开会回归。

```text
KG_REFINE_ENABLED            # 抽取自校验：丢弃幻觉节点（默认 true）
KG_GLEANING_ENABLED          # 额外几轮让 LLM 找回漏抽节点（默认 true）
KG_GLEANING_ROUNDS           # 开启时的 gleaning 轮数（默认 1）
KG_CONCEPT_DESC_ENABLED      # LLM 融合跨文档概念簇描述（默认 true）
ANSWER_CONTEXT_BUDGET_CHARS  # 答案上下文装配字符预算（默认 6000；深度报告的节不再读取，见检索段的行为变化说明）
ASK_REPORT_CONTEXT_MAX_CHARS # 问答就深度报告追问时，报告块（题目+执行摘要+全部节标题+选入的节正文）进入回答 prompt 的字符上限（默认 12000；2000..60000，越界启动校验拒启）；超出时按与问题的相关度整节选入并在回执里披露
ASK_REPORT_EVIDENCE_BUDGET_CHARS # 同上，报告引用按 id 复原后进入回答 prompt 的证据分区字符上限（默认 8000；2000..60000），与本轮检索证据的预算分开；放不下的计入回执的「超出篇幅」
RETRIEVAL_RRF_ENABLED        # BM25(Okapi)+RRF 排序，替代关键词+语义融合（默认 false）
RETRIEVAL_RRF_K              # RRF 的 k（默认 60）
KG_QUERY_REFINE_ENABLED      # 答题前做问题感知证据精炼（默认 true）
QUERY_REFINE_MAX_CHARS       # 喂给精炼的证据最大字符数（默认 4000）
RELATION_RETRIEVAL_ENABLED   # 启动预热时一并打开并校验规模索引的关系 ANN（默认 false，按需开启待评测）；关系命中不会融进图种子（这条路径已不存在，RELATION_SEED_TOP_N 也已下线），chunk overlay 的关系检索不受它门控
KG_CANONICAL_FOLD_ENABLED    # 检索时折叠同 canonical 的碎片化 KG 节点（默认 false）
KG_ABOUT_DOWNWEIGHT_ENABLED  # 关系检索里对弱 about 边降权排序（默认 false）
KNOWHOW_KG_NODE_RETRIEVAL_ENABLED # Knowhow 格子对象进入 reasoning/graph 节点检索（默认 true；false 只关闭直接节点路径，不影响格子 chunk 检索）
REASONING_ENUM_TOOLS_ENABLED # 逐步推理的类型化集合枚举 reflect 工具，enumerate_elements/enumerate_kg_objects（默认 true；false 同时关闭两个工具与集合地图，零额外查询）
REASONING_CHUNK_SEARCH_ENABLED # 逐步推理的原文段落检索一等动作 search_chunks 及首轮确定性原文播种、已确认方向补种与 add_subquery 原文半的总闸（不看知识图谱，有图与无图 run 同闸；默认 true；false 时动作不进 schema/prompt/白名单、播种与原文补检索不跑、REASONING_MAX_CHUNK_SEARCHES 无消费者；关闭态仍会在请求级 memo 内为判定图是否在范围内付一次图存在性 EXISTS 查询，这与总闸开关无关。原文段在合成与深度报告撰写中的装配顺序（相关度排序 → 概念漫游段与检索段两道交错 → 精确前缀席位）是固定规则，不受此开关控制）
REASONING_CHUNK_RERANK_ENABLED # 原文检索工具（search_chunks 动作、首轮原文播种、方向补检索共用的 ReasoningRetriever.search_chunks）内部的 cross-encoder 精排开关（默认 true；只有绑定了 retrieval_rerank 工作负载才生效）：召回后按融合分取前 REASONING_CHUNK_RERANK_CANDIDATES 条基线候选交精排，生成问题补充候选排在基线之后单独精排，按精排序取 k 段后仍走本库保底席位；精排只决定入选、不改写相关度（接地阈值读它）；false、未配置、精排失败或超时、候选池不超过 k 时回到 MMR 选择，结果逐字节不变；失败只记 reasoning_chunk_rerank_fallback 事件（reason 为 rerank_unavailable / rerank_failed / rerank_timeout）、不上横幅；取消照常中止本次检索
REASONING_CHUNK_RERANK_CANDIDATES # 上述精排的候选窗口：按融合分取前 N 条基线候选交 cross-encoder（默认 50；0 = 零精排调用、回到 MMR）；每条子查询至多两次精排调用（基线一次，基线不足 k 段时补充候选一次）
REASONING_CHUNK_RERANK_TIMEOUT_SECONDS # 上述精排一次选择的调用方时间预算（秒，默认 10；ge=0）：排队截止与调用方等待共用这一个截止时间，超时回到 MMR 并记 rerank_timeout 事件；正值只会收紧，大于该优先级默认排队截止（交互 30 秒）时以默认为准；不改写 HTTP 请求超时（被放弃的在途请求最多占槽到服务自身的 HTTP 超时，但不会因调用方预算把共享精排服务判成故障、打开熔断器）；0 = 不设调用方预算
REASONING_OUTLINE_ENABLED    # 逐步推理的大纲便签 reflect 动作，update_outline（默认 true；不论此开关，仅「穷尽」检索档位提供该动作；false 关闭该动作与按节合成，回到接入前逐字一致的行为）；同一个开关也管深度报告每节深挖在穷尽档（depth 16，见下方 REPORT_MAX_SECTIONS）的启用，不另设报告专属开关
REASONING_OUTLINE_KG_GAP_ENABLED # 大纲便签的 KG 弱支撑边回喂：每次被接受的 update_outline 之后附带弱支撑关系提示（默认 true；叠在 REASONING_OUTLINE_ENABLED 之上；false 关闭后大纲便签不再附带弱支撑关系提示，零额外查询）；深度报告每节深挖到达穷尽档时同样生效
AGENT_PROFILE_ENABLED        # 「AI 对这个库的理解」总闸：同时管住 plan/reflect 注入、后台巡固触发与两个 API 面的可见性（默认 true；false 处处逐字回到接入前——不注入、不记 trace 步、不排巡固，API 返回 enabled=false 而非 404）
AGENT_PROFILE_BASE_TRIGGER   # 共享底座层（corpus_shape/key_entities/corpus_gaps）重新巡固前累计的来源变更次数（默认 5）
AGENT_PROFILE_OVERLAY_TRIGGER # 该成员私有覆盖层（retrieval_notes/usage_gaps）重新巡固前累计的已完成提问次数；已完成的深度报告直接达阈（默认 10）
AGENT_CALL_LOG_ENABLED       # Agent 每次经 MCP 落到某个笔记本上的工具调用记一行（哪个 Agent、什么时候、按哪一档能力），只有该成员自己能在「Agent 记录」里查看与清空（默认 true；false 时零写入，判据在开事务之前）。**叠在 AGENT_PROFILE_ENABLED 之上**而不是与它并列：这份记账唯一的读处就是那个面板，而总闸关掉时它的入口按钮一个节点都不渲染，所以总闸关着还记就是在攒没人打开得了的行。读与清空**两把闸都不跟随**——关掉它是「从现在起不记」，绝不是「把已经记下的藏起来或冻住」。记账仍然既不进 prompt（巡固读取在 SQL 里钉死 kind='note'），也不触发任何巡固
RETRIEVAL_EXPERIENCE_ENABLED # 检索策略经验库（Agentic Memory P2，2026-09-22 起按笔记本分区）两条蒸馏链路共用的总闸：是否读取已完成提问并蒸馏进 retrieval_experiences（默认 true——部署可以只蒸馏、只观测而从不注入，见下面的 RETRIEVAL_EXPERIENCE_INJECT_ENABLED）
RETRIEVAL_EXPERIENCE_INJECT_ENABLED # 同一份经验库的独立注入闸，两个分区共用：蒸出的块是否会被加进 plan/reflect prompt（**2026-09-22 起默认 true**，此前为 false——按笔记本分区之后注入的首先是本库自己攒下的经验，本机试跑已验证整条链路：同一个库 10 次 reasoning 提问后蒸出条目，开闸后轨迹里出现 `experience` 步且 `notebook_entries>0`。设为 false 即回到「只蒸馏、不注入」：注入侧逐字等于该特性不存在——不读表、不拼块、不记 trace 步，蒸馏照常攒数据；注意这同时会让 consult_memory 动作从 reflect 枚举里消失，见下一行）
REASONING_CONSULT_MEMORY_ENABLED # consult_memory reflect 动作（Agentic Memory P4）的按场景 kill switch（纵深防御）；这个动作真正的可用性闸是「retrieval_effort 为 deep/thorough/exhaustive 之一 且 RETRIEVAL_EXPERIENCE_INJECT_ENABLED 也开着」——单独把这个开关打开、注入闸仍关着时，动作不会出现（默认 true）
REASONING_MAX_CONSULT_MEMORY # 每 run 的 consult_memory 调用次数上限（默认 2；ge=0）
RETRIEVAL_EXPERIENCE_TRIGGER # 全局分区链路蒸馏一批前需累计的已完成提问数（跨所有笔记本与用户；默认 40；ge=1）
RETRIEVAL_EXPERIENCE_NOTEBOOK_TRIGGER # 笔记本分区链路蒸馏一批前，单个笔记本需累计的已完成 reasoning 提问数（2026-09-22 新增；默认 10；ge=1）
USER_SEARCH_PROFILE_ENABLED  # 每用户检索/回答风格偏好文档总闸（Agentic Memory P3 B 线）：后台归纳、Ask 规划/答案注入、`PATCH /me/search-profile` 可写性都由它决定（默认 true；关闭后注入/写入两侧处处逐字回到接入前——不归纳、不注入、`PATCH` 409——但 `GET /me` 仍照常返回该行上已存在的取值，不会伪造成 `search_profile: null`）
USER_SEARCH_PROFILE_TRIGGER  # 确定性、零 LLM 的 `answer_language` 归纳任务再次运行前，该用户需累计的已完成提问数（默认 20；ge=1）
NAVIGATION_DETECTION_ENABLED # 导航页标记的写侧开关（SQLite v101 / PostgreSQL 0082）：建块与服务就绪后的后台回填是否凭文档自身的标题结构判定目录、图表清单类 chunk 并写 chunks.navigation（默认 true）。false：建块一律写 0、不置 sources.navigation_scanned_at，后台回填与手动重跑都不做事，之后再打开，下次启动会补判这些来源；它不清除已写入的标记（清除用 scripts/backfill_navigation_chunks.py --clear）
RETRIEVAL_NAVIGATION_FILTER_ENABLED # 导航页标记的读侧开关：检索的各产出点（chunk 打分、PPR、知识图谱来源段落、精确标识符通道、选定来源图谱通道、扩展提出的 chunk，以及剔除被标记 chunk 所列全部元素的元素通道）是否剔除 chunks.navigation=1 的 chunk（默认 true）。false：被标记的 chunk 及其元素立即重新参与检索，回到有标记之前的结果，已存的标记不动——用于误判时止血；标记本身由 NAVIGATION_DETECTION_ENABLED 与 scripts/backfill_navigation_chunks.py --clear 管理
CHUNK_RECALL                 # chunk 大召回数（默认 200；mix 候选池 / 无 rerank 时 MMR 候选）
CHUNK_FEDERATION_ENABLED     # 联邦 chunk 召回：挂载参考库自己的原文段落是否与当前笔记本的段落一起进入 chunk 检索（默认 true）。false 是唯一的回退开关：参与集收成当前笔记本一本，联邦模块短路回联邦化之前的单库召回，行为回到「只召回当前库原文」。全局问答是唯一例外——没有主体库的 run 仍走联邦路径，退化为只检索第一个解析库的单腿联邦，而不是走那条短路。参考库只贡献它当前可见的来源——隐藏的 Memory/Knowhow 投影结构性不参与跨库原文通道——请求取消勾选的库则一条都不贡献
CHUNK_FEDERATION_MAX_PARTICIPANTS # 一条联邦 chunk 臂最多搜索几个库（默认 8；1..8）。超出时按确定的挂载顺序截断并发一条内容无关的 `chunk_federation_truncated` 事件；既不静默扩张也不静默收窄。生产建议先设 4，观察这个事件与 ask 阶段延迟分布后再放到 8
CHUNK_FANOUT_MAX_WORKERS     # **一条** chunk 臂把「库 × 子查询」压平之后的总工作位数（默认 8；1..16）。两层扇出共用**一个**执行器而不是嵌套，所以不论挂了几个参考库，单条臂的并发都是这个值；默认值与联邦化之前单库多子查询路径固定使用的宽度一致。它约束的是一条臂、不是一次请求：深度报告会并发跑多个章节 worker，它们合起来的叶子 I/O 由 `REPORT_RETRIEVAL_FANOUT` 约束——每条联邦 chunk 叶子现在都各自持那把闸
CHUNK_FEDERATION_ACTIVE_RESERVE # **最终入选段落**里的保底份额（默认 0.25；0..1；越界值启动期校验拒启）。召回是联邦的，但当前笔记本是主体、挂载的参考库是补充：只要有参考库段落参与竞争，当前笔记本至少占 `min(CHUNK_MMR_K, ceil(CHUNK_MMR_K × 本值))` 席（默认配置下 4 席；合格段落不足则以其实际数量为上限；在 mix 作用面 (2) 还受图谱席位与精确标识符席位之后剩余的 token 预算约束，比剩余预算还大的合格段落直接跳过、不会被拉进来），参考库的强命中占其余席位。合格指：不是可选的生成问题补充命中、不是只经知识图谱到达（纯图谱段落另有 `CHUNK_GRAPH_RESERVE`）、相关度至少 0.12（精确标识符通道取回的段落不受这条限制）；排序本已选中的较弱或纯图谱的本库段落仍计入份额；正文相同的段落只花一个席位，不是每份副本各花一个。没有这条保底时，几篇 0.30–0.40 的本地短文会被一个参考库的 0.60–0.85 命中整片挤掉，用户问自己刚上传的文档却一条自己的原文都拿不到。保底只约束**机械切分**（排序 + token / 字符预算），不覆盖模型判断（证据精炼、大纲绑定），与精确标识符席位同一边界。设 0 关闭下列作用面 (1)–(6) 以及 (7) 中当前库 / 逐库的那部分、回到纯相关度排序；没挂参考库的笔记本两种设置下都不受影响——池里没有参考库段落时规则恒惰性。**保底席位的回滚开关是本参数**，不是 `CHUNK_FEDERATION_ENABLED`：关掉联邦召回后，KG overlay / PPR 两路仍会把挂载库的段落带进 mix 与 reasoning 的候选池，这些段落照样算参考库段落、席位照样生效——只有 `CHUNK_FEDERATION_ACTIVE_RESERVE=0` 才关掉全部席位。它关不掉原文段下限 (7) 里为精确前缀留的那部分，那部分没有开关：对单库同样生效，只改变结构化块本会把精确标识符段落挤出去的那类运行。调参建议：小本地笔记本的问题总是只引到挂载大库时调高；挂载库才是主要资料、本地只放笔记时调低或设 0。作用面（每条一处机械切分）：(1) `chunk` 模式的 MMR 与多子查询配额融合两条分支——候选在**跨库合并那一步**就先行保留，不是事后补救，否则一个足以塞满整个 `CHUNK_RECALL` 池的大库会在选择开始之前就把它们裁掉（保留占用该预算，绝不额外追加）；席位在**最终选择之后**兑现一次（Ask 在检索返回之后还会把关键词/精确命中并进候选），让出席位的是排名最靠后的参考库条目（先让补充的生成问题命中），选择的长度不变；保底行占的正是这些尾部位置，所以答案渲染的字符预算截断入选段落时，先丢非保底行。(2) `chunk` 模式的 mix 分支（rerank + token 预算）——同一预算里多一条保底规则，排在图谱席位与精确标识符席位**之后**，所以不挤掉它们已落定的条目、不扩预算，也不新增第二个「首段超长」例外。(3) 全局问答的 mix 分支——对等 run 没有主体库，同样数量的席位按最佳命中顺序分给各参与库（与精确标识符席位同一套逐库分法），席位逐个轮流发放，所以最强的库同样占一席；参与库多于席位时，排在最后一个席位之后的库一席也拿不到；只有一个参与库时惰性（对等 run 的 MMR 与配额分支不做保底：它们的跨库合并已经套用全局逐库栏杆）。(4) `reasoning` 单次合成——在精确标识符前缀（`REASONING_EXACT_RESERVE`）之后，席位数减去该前缀里已有的当前库段落数，把合格的当前库段落（相同正文取排名最前的那份、保持当前顺序）稳定提到紧随其后；只重排字符预算看到的顺序、不丢弃任何段落；全局问答里同样的席位按 (3) 的方式逐库分配。(5) 按节合成——同一个前缀，只在每一节**自己绑定的**段落之间生效；与精确命中不同，未绑定的当前库段落绝不注入任何一节。(6) 深度报告逐节撰写——大纲绑定段在最前（其中的当前库段落先抵扣席位），然后是精确前缀，再是未绑定段之间的当前库 / 逐库前缀。(7) 原文段下限——reasoning 合成里先于原文段装配的结构化块（Knowhow 预览、枚举预览、文档取样、表格块）照旧渲染，除非照旧渲染会把保底前缀——精确席位**与**当前库 / 逐库席位，按原文段的真实渲染长度计——的一部分挤出 prompt；只有那时才在一道给前缀留足空间（至多半个分区）的上限下重新渲染结构化侧，于是结构化块再也不能把保底段落挤到 0 字符，各块自己的覆盖披露行仍准确描述它展示的内容；其余运行不变。不另设参数：下限大小是固定规则，数值只登记在 `docs/product-and-api_zh.md`（「原文段下限」）。
CHUNK_FEDERATION_PEER_FLOOR  # 高级调优：跨库合并的相对下限，基准是本次臂里最高峰值的那个库（默认 0.5；0..1）。参与集里每个库走的是**同一条** chunk 生产者、同一个 0..1 融合量纲，所以分数跨库可比：自己最高分低于「全场最高 × 本值」的库拿不到保底名额（它的命中仍参与剩余名额竞争），剩余名额也改按 `(score/全场最高)/库内名次` 排，而不是各自与自己最高分比。调高可以让一个聚焦问题的召回预算留在真正答得上的库；设 0 回到旧行为——每个挂载的库无论多不相关都保底一条，代价是强库每多挂一个库就少一条真证据
CHUNK_FTS_WITH_ANN_ENABLED   # 仅深度报告：健康带索引 chunk ANN 后恢复通用词法 union（默认 false；普通 Ask、精确定位与 ANN fallback 不受影响）
POSTGRES_CHUNK_FTS_TIMEOUT_SECONDS # 仅 PostgreSQL：单次通用 chunk 词法调用的独立 deadline（默认 3.0，2026-09-14 前是 1.0；POSTGRES_STATEMENT_TIMEOUT_SECONDS 低于 3 的部署必须显式设置本项，否则启动校验拒绝；>0、<=10 且 <=POSTGRES_STATEMENT_TIMEOUT_SECONDS）；超时后对本 run 的该 notebook 熔断
POSTGRES_KG_LEXICAL_TIMEOUT_SECONDS # 仅 PostgreSQL：KG 词法补充的总预算（默认 5.0 秒；0 关闭本预算及熔断，作为质量回滚）。只在整库 ANN 已有非空候选且有效类型范围覆盖四种基础 KG 类型时启用，预算耗尽仍保留已完成阶段。来源/类型限定、仅词法兜底、关系端点和精确定位沿用无本预算路径。执行时收紧到调用方更严格的超时。数值护栏及降级语义见 product-and-api_zh.md「KG 词法补充预算」。属于高级调优，无需加入 .env.example。
LEXICAL_LANGUAGE_GATE_ENABLED # 语料采样中没有任何 CJK 字符时，丢弃纯 CJK 的词法词项（默认 true；这些探针对该库保证零命中，却各买一次真实的 PostgreSQL LATERAL 探针——7,026 块的英文库实测：64 词项冷 29.7s / 3 词项暖 0.26s，返回同样的 26 行，未过滤形态在报告多节并发下会直接超时。绝不过滤用户引号短语与整句词项，不做拉丁方向，也不作用于**真正**按来源收窄的运行——那条路的词法臂是它唯一的候选来源，而且来源谓词已经把扫描收窄了。这条豁免按「是否收窄」判定——producer 自己真正收窄的 allow-list 与请求自身的复选框收窄同等看待——而不是按「allow-list 参数是不是非 None」：默认全选请求同样带着一份下推给每个 producer 的冻结 allow-list，但那份清单覆盖整库，只按这个形状套用豁免会复原这道闸本来要挡的无界探针集合（一份物化的天花板被再转发一层——比如从元素直读回退臂转发进它自己的 chunk 召回子调用——正是这种「非 None 但未收窄」的清单，同样不得触发豁免）。冻结宇宙漂移（当前可见来源集合已不再等于全选冻结时的快照）会让谓词重新真正收窄，与真收窄一样重新进入豁免；判定这件事的「每个检索臂入口至多一次」漂移探针只用于路由，来源谓词本身无论这道闸的判定结果如何都照旧无条件下推给每个 producer。设 false 回到接入前逐字一致的行为，用于某库语言采样误判时的临时恢复）
POSTGRES_LEXICAL_KNN_ENABLED # PostgreSQL KG 名词法探针的自适应 GiST `<->` KNN 早停（默认 true，设 false 回滚；SQLite 零成本短路）。符合规模且未按来源收窄时，只有短、非 CJK 词项进入形状匹配的全局 GiST KNN；CJK 与长词项绕开 ordered KNN，把 notebook-scoped `%` 与 literal-ILIKE 拆成两个各自有界的 arm 后做精确 union/top-k；KNN 正常完成但短页时复用已取尽的 `%` 结果，只补查 literal-ILIKE 后做同样的 union/top-k，不再重复扫描 `%`。PostgreSQL 可为这些 arm 选择复合 GIN 或其他可用 bitmap 组合，应用不强制物理索引。不删词项，在稳定快照下不改候选预算、分数或最终排序。满页 KNN 的等相似度并列成员仍保留已登记的 GiST 遍历抖动；要求位稳定集合的部署可设 false。索引 DDL、生产证据与上线/回滚见运维文档。
POSTGRES_LEXICAL_KNN_MIN_ROWS # 短且合格词项可使用 KNN 的库规模下限（nodes+chunks，默认 500000）。全局 GiST 没有 notebook 键，请设在「除主导库外最大的库」之上；低于下限时全部词项走结果等价的 notebook-scoped 拆分路径。
POSTGRES_LEXICAL_KNN_MAX_TERM_CHARS # 非 CJK 词项进入 GiST KNN 的最大长度（默认 32；范围 3..256）。更长词项绕开 ordered KNN、走拆分路径；只改变访问路径，不改变召回词、候选额度、分数或排序。
CHUNK_MMR_K                  # 无 rerank 时 MMR 精选 chunk 数（默认 16）
CHUNK_KG_OVERLAY_ENABLED     # chunk×graph mix：叠加 KG 局部结构+源 chunk（默认 true；rerank 路径需绑定 `retrieval_rerank`）
RERANK_MAX_DOCS              # 单次 rerank 文档上限，超出自动切 batch 并发（默认 500）
MAX_ENTITY_TOKENS            # mix KG 实体段 token 预算（默认 6000）
MAX_RELATION_TOKENS          # mix KG 关系段 token 预算（默认 8000）
MAX_TOTAL_TOKENS             # mix 总上下文 token 预算（默认 30000）
REPORT_MAX_SECTIONS          # 深度报告大纲：最大章节数（默认 6）
REPORT_MAX_SUBQUERIES_PER_SECTION # 每节检索方向合同，API/UI 同步使用
REPORT_PROBE_ELEMENT_LIMIT   # 规划与方向补检索的直接元素候选数
REPORT_SCOUT_KG_LIMIT / REPORT_SCOUT_CHUNK_LIMIT / REPORT_SCOUT_MEMORY_LIMIT # 语料地图侦察宽度
REPORT_SECTION_CHUNK_BUDGET  # 深度报告：每节 chunk 上下文字预算（默认 20000；仅对不带研究深度的调用方生效，见检索段的行为变化说明）
REPORT_GENERATION_CONCURRENCY # 深度报告：每个后端进程同时准入的整篇报告数（默认 1；排队时不占数据库连接）
REPORT_SECTION_CONCURRENCY   # 深度报告：每篇已准入报告的节级扇出（默认 5；还受模型容量和数据库连接池余量约束）
REPORT_RETRIEVAL_FANOUT      # 深度报告：规划/生成 run 共用的叶子 KG/chunk/element/PPR I/O 扇出（默认 8）
REPORT_PROBE_CHANNEL_CONCURRENCY # 规划探针：单 query 内 KG/原文元素通道的并行度（1..2，默认 2）；有序去重后的不同 query 共用整篇 REPORT_RETRIEVAL_FANOUT 预算
REPORT_SUFFICIENCY_MIN_RELEVANT_ITEMS / REPORT_SUFFICIENCY_MIN_FAMILIES / REPORT_SUFFICIENCY_COMPLETE_MIN_FAMILIES / REPORT_SUFFICIENCY_MAX_TOP_FAMILY_SHARE # 集中的报告充分性规则；默认保持历史判定，精确护栏见 product-and-api
REPORT_SECTION_MAX_TOKENS    # 深度报告：每节撰写 completion 上限（默认 65536）
REPORT_SYNTHESIS_MAX_TOKENS  # 深度报告：全篇 JSON 蓝图 completion 上限（默认 102400）
REPORT_SUMMARY_MAX_TOKENS    # 深度报告：最终只读终审 completion 上限（默认 102400）
REPORT_ALLOW_PARAMETRIC      # 深度报告：允许【通识】层（库外通识，行内标注且提示未经验证，默认 true）
REPORT_HIGH_RISK_DOWNGRADE_ENABLED # 深度报告高风险引证审计超阈值时是否把 grounded 章节封顶为 overview（默认 false；关闭时披露仍运行）
REPORT_HIGH_RISK_UNSUPPORTED_RATIO # 深度报告高风险引证审计阈值；数值契约只在 docs/product-and-api_zh.md 维护
REASONING_MAX_PPR_RETRIEVES / REASONING_MAX_EXACT_LOOKUPS / REASONING_MAX_FOLLOW_CHAIN_ACTIONS / REASONING_COMMUNITY_PEERS_CAP_FACTOR / REASONING_MAX_OUTLINE_UPDATES # 集中的 reasoning 动作/扩展护栏；默认保持历史行为，精确护栏见 product-and-api
REASONING_MAX_CHUNK_SEARCHES # 逐步推理 search_chunks 动作每 run 的调用次数上限（默认 3，与 REASONING_MAX_PPR_RETRIEVES/REASONING_MAX_EXACT_LOOKUPS 一致；ge=0；首轮的确定性原文播种不计入这个上限）
REASONING_DOCUMENT_READ_ENABLED # 逐步推理的按篇原文取样 reflect 动作 read_document 总闸（默认 true；false 时动作不进 schema/prompt/白名单，零额外查询，逐字回到接入前）；与集合枚举总闸 REASONING_ENUM_TOOLS_ENABLED 同门——枚举工具关闭或请求按来源收窄了检索范围时，这个动作即便自己开着也不会出现，因为它只读本 run 已经列出过的来源清单
REASONING_MAX_DOCUMENT_READS # 逐步推理 read_document 动作每 run 的调用次数上限（默认 4；ge=0；为 0 时是第二把部署级 kill switch）；元素取样池复用上方 DOCUMENT_OVERVIEW_MAX_ELEMENTS，字符取样池取档位 chunk_context_chars 的四分之一，两者都按「剩余预算 // 还能读几次」切份额，不是独立请求级字段
REASONING_SECTION_NAV_ENABLED # 逐步推理文档内导航总闸：reflect 动作 browse_sections / read_section 与章节线索块（默认 true；false 时它们一并从 schema/prompt/白名单消失，逐字节回到接入前）。与段落检索同闸——REASONING_CHUNK_SEARCH_ENABLED 关闭或处于 overview 档时本特性也不出现。**保留名：** browse_sections、read_section 现在是核心 reflect 动作 id，部署插件如果声明了叫这两个名字的 reflect 动作，升级后启动即被拒（ExtensionRegistryError），需先改名
REASONING_MAX_SECTION_BROWSES / REASONING_MAX_SECTION_READS # browse_sections 与 read_section 每 run 的调用次数上限；两者都为 0 时整体撤下该特性；默认值与取值范围见 product-and-api
REASONING_SECTION_READ_MAX_CHUNKS / REASONING_SECTION_READ_RESERVE # 单次 read_section 读回的 chunk 数，以及读回段落在精确标识符前缀之后保留的合成席位数（0 = 不保留）；默认值与取值范围见 product-and-api
REASONING_SECTION_BROWSE_MAX_CHARS # 单次 browse_sections 目录渲染的字符预算；默认值与取值范围见 product-and-api
REASONING_SECTION_HINT_MAX_ENTRIES / REASONING_SECTION_HINT_SOURCES / REASONING_SECTION_HINT_RELATIVE_FLOOR # 向量章节线索块的规模（条目数、覆盖的来源数，以及相对本 run 已有最高 chunk 相似度的分数阈值；任一计数为 0 时不出块）；默认值与取值范围见 product-and-api
REASONING_SECTION_OUTLINE_MAX_ROWS # 单个来源为大纲扫描、为向量读取的 chunk 数硬界（0 整体撤下导航）；同时约束单来源的向量内存（约 行数 × 运行时维度 × 4 字节）；默认值与取值范围见 product-and-api
REASONING_SECTION_VECTOR_CACHE_MAX_BYTES # 跨 run 共享的进程级章节向量缓存的字节预算（LRU；0 关闭，此时每个 run 自己读取来源向量）。条目的键含数据库、库、来源、来源的 chunked_at、大纲指纹与查询维度，所以重新分块会让它失效；没有 chunked_at、或仍有 chunk 缺向量的来源不进缓存。已知限制：换成同维度的嵌入模型、或不重新分块就原地重嵌入，要等条目被淘汰或进程重启后才被看到；默认值与取值范围见 product-and-api
FIND_SOURCES_CHUNK_RECALL # 文档级检索 find_sources 的语义腿每个库召回的片段数，限定在元数据过滤后剩下的来源内（默认 400；1..2000）；最后一个召回片段仍高于 FIND_SOURCES_RELATED_RELEVANCE 时结果标记 semantic_recall_capped（可能还有更多相关文档）
FIND_SOURCES_STRONG_RELEVANCE / FIND_SOURCES_RELATED_RELEVANCE # find_sources 按文档最佳片段的融合 relevance（0..1，不是余弦；相关线不得高于强相关线）分档：达到强相关线为 strong，达到相关线为 related。只对相关度里真有向量相似度贡献的片段适用（有界暴力、ANN）；FTS 降级车道上、或片段都没有向量贡献时（查询或片段向量不可用，车道记为 `<车道>:lexical_only`），只靠片段命中的文档需命中 2 个片段才进 related。默认值（0.74 / 0.44）于 2026-10-28 针对 `text-embedding-v4` 校准：一个 80 篇论文的真实笔记本、6 个主题共 360 个候选，模型预标后人工核对；候选集内主题召回 0.904、强相关精度 0.842。强相关线只在一个很窄的区间（0.74–0.79）达到精度目标，应视为与这个嵌入模型和语料形态绑定。需要 scale 索引的大库（不可复制）上，语义腿只读 ANN 索引：没建 scale 索引时退到有界 FTS，文档只能靠元数据命中，所以要为该笔记本建 scale 索引（`bash scripts/cli.sh scale build --notebook <id>`）。更换嵌入模型后要重跑校准：`cd backend && PYTHONPATH=. python -m app.eval.find_sources_calibrate candidates|prelabel|sweep ...`（`app/eval/find_sources_calibrate.py`，在 CI 之外对真实论文笔记本运行）。`prelabel` 会消耗聊天模型配额，不带 `--confirm` 时只打印将发起的调用次数与所用模型，必须征得操作者明确同意后才加 `--confirm`；标注文件含笔记本标题，必须放在仓库之外
REASONING_FIND_SOURCES_ENABLED / REASONING_PAPER_CARDS_ENABLED / REASONING_EXTRACT_ENABLED # 逐步推理论文工具的分动作闸（默认 true）：find_sources、get_paper_cards、extract_from_sources。闸关掉时该动作的 prompt 行、schema 分支、白名单三处一起消失；answer_layout 字段只在卡片闸或抽取闸开着时存在（两个都关则 reflect schema 逐字节不变）。它们不影响 MCP 工具，MCP 工具跟随凭证档位。**保留名：**find_sources、get_paper_cards、extract_from_sources、answer_layout 现在是核心 reflect 名字，部署插件若有同名 reflect 动作，升级后启动即被拒（ExtensionRegistryError），需先改名。**启动警告：**REASONING_MAX_DOCUMENT_READS × DOCUMENT_OVERVIEW_MAX_ELEMENTS 超过 2000 时，read_document 的证据号段会撞进论文卡片段（k9001 起）；该部署的 read_document 动作随即整体关闭，后端启动时记一条警告，请调小其中一个
REASONING_MAX_TOKENS # 逐步推理规划（查询扩展）与每轮反思的单次输出上限（默认 16384；ge=1）。这是 Legacy 共用的部署预算；各 workload 的输出、重试与超时边界仍独立生效。
REASONING_ANALYSIS_EVIDENCE_CHARS # 高级调优：每次合成中分析快照所依赖材料的额外字符预算（默认 12000；0..120000，含标题/分隔符）。普通合成、分节的每一节及整篇回退共用此设置；不扩大普通证据分区，也不裁剪有界分析快照。零只关闭补充证据装入，缺失或不完整依赖仍在提示词和答案中披露。分析快照复用 reflect 调用，不增加模型调用。此调优字段不进入入门 .env.example。
PAPER_CARD_ENABLED # 论文卡片懒生成的部署级开关（逐篇结构化要点，缓存在 source_paper_cards，只在调用方用到时生成；默认 true）。关闭后仍返回已缓存且有效的卡片，不再生成新卡（这些论文报 failed/disabled）。卡片复用 paper_metadata 模型绑定，不新增 workload，[bindings] 不用改。**它只关卡片：**`extract_from_sources`（Agent 动作与 MCP 工具）由 REASONING_EXTRACT_ENABLED 与 MCP 档位控制，不受这个开关影响
PAPER_CARD_INPUT_CHARS # 单张卡片原文采样输入的字数上限（默认 16000；ge=2000）：前 40% 给开头，再放最多 6 张表格（每张截断到 1500 字），其余均匀取样（含最后一个元素）
PAPER_CARD_MAX_WORKERS # 单次请求的卡片生成线程池上限（默认 4；1..16），实际取它与 paper_metadata 服务 max_concurrency 的较小值。暂时性模型失败（队列满或等待超时、熔断、429、5xx、传输超时）只把该篇降级为 deferred、不记失败；卡片经常被推迟时调高该服务的 max_concurrency。**容量提示：**`paper_metadata` 绑定现在除了后台论文元数据抽取，还承担交互式的卡片生成与临时字段抽取（问答与 MCP）；交互调用优先，但 max_concurrency 太小时卡片会返回 `deferred`、抽取在负载下变慢，启用这些功能时请复查该值
PAPER_CARD_RETRY_SECONDS # 同一内容版本出现内容失败（回复不合格、校验后卡片全空、元数据抽取失败）或对该文档确定性的模型失败（上下文超长、服务商拒绝该内容、其他非鉴权 4xx）后的冷却秒数（默认 3600；ge=0），鉴权/配置错误不冷却；连续失败 3 次后固定冷却 24 小时。来源重新解析（元素见证变化）或卡片版本升级后重新计数
```

**概念排行配置。** 以下高级部署设置控制 `rank_concepts`；产品数值护栏由[产品/API 契约](./product-and-api_zh.md#概念提及排行rank_concepts)拥有。

| 环境变量 | 默认值 | 校验范围 | 用途 |
| --- | --- | --- | --- |
| `REASONING_RANK_CONCEPTS_ENABLED` | `true` | boolean | reflect 动作开关；MCP 遵循 `read` 档 |
| `KG_RANK_ONLINE_MAX_OBJECTS` | 50000 | 1..10000000 | 未收窄可用概念数的小库路径门槛 |
| `KG_RANK_QUERY_CANDIDATES` | 100 | 1..1000 | canonical 去重前的主题候选对象数 |
| `KG_RANK_RECOUNT_MAX_ROWS` | 200000 | 10000..10000000 | 成员行重算预算 |
| `KG_RANK_RECOUNT_BUDGET_MS` | 1500 | 100..60000 | 重算毫秒预算 |
| `KG_RANK_FINISH_BUDGET_MS` | 500 | 1..60000 | 取名、引用、F2 的追加收尾毫秒预算 |
| `KG_RANK_CALL_BUDGET_MS` | 3000 | 100..120000 | 整次调用毫秒预算 |
| `KG_RANK_CITATION_SCAN` | 50 | 3..1000 | 取名与代表引用的有界成员扫描数 |

`AskRetrievalLimits.rank_calls_per_run` 的各档预算见[产品/API 档位表](./product-and-api_zh.md#论文检索论文卡片与逐篇抽取find_sources--get_paper_cards--extract_from_sources)。

取名、引用及 F2 的收尾截止时间为 `min(call_deadline, max(recount_deadline, now + finish_budget))`，预算换算为秒。它在提前截断后留出收尾时间，不压缩尚未花完的重算预算。重算超时保留已完成批次并披露部分结果，真正的驱动中断也按超时处理。首批超过行数上限仍执行并标 `recount_capped`，后续批次才按行数截断，所以零完成失败只来自时间耗尽。只有驱动错误丢弃连接；发 SQL 前预算到期则回滚后复用健康连接。瞬时失败、零完成及按时间截断的库不写运行内 memo，重试仍重算；多库仅复用成功库，命中 memo 不重读库名。


Reflect 只使用 Legacy。已退役的 `REASONING_REFLECT_*` 配置不再选择协议、布局
或测量模式，应从部署配置中移除。本次清理不需要数据迁移。固定反思指令排在问题
与候选摘要之前，不新增布局开关。

三个 `REPORT_*_MAX_TOKENS` 是 completion 上限，不是总上下文声明，也不会预占输出。
prompt + completion 的兼容性由所绑定 provider/model 负责；部署时必须确认它能在对应
workload 的最大 prompt 下接受这些上限。若 provider 的输出或总窗口更小，应下调相应值。

**行为变化（PR-5，不新增开关）：** 每节深挖的检索预算现在按报告自己的 `depth` 值（1/2/4/8/16，接口侧夹在 `[1, 16]`）映射到与逐步推理相同的档名（`overview`/`standard`/`deep`/`thorough`/`exhaustive`），不再永远按 `standard` 预算跑。低档位因此比这次改动前检索预算更小、高档位更大——这是把同名档位对齐（同一档名在 Ask 与深度报告两处买到同一份预算）的有意修复，不是回归。到达 depth 16（`exhaustive`）时，该节深挖内部还会额外激活上文的大纲便签与 KG 弱支撑边回喂；完整合同见 `docs/product-and-api_zh.md`「深度报告接入大纲共演化」一节。

**两层知识库（Wave 1+2）：** 目前没有 `.env` 开关。notebook 的 `tier`
（`base` | `personal`，默认 `personal`）是 notebook 行上的数据，通过仓库方法
`mark_notebook_base()` 设置；把一个 notebook 发布为 `base` 并不会让它自动全局共享——
其它每个 notebook 都必须显式把它挂为参考库（持久化在 `notebook_bases`，经
`GET`/`PUT /api/notebooks/{id}/bases` 管理、`GET /api/notebooks/{id}/mountable` 发现候选）
之后，它才会加入该 notebook 的检索参与集。tier 感知联合检索不改相关度分数：相关度是
第一排序键，`base` 仅在参与集内命中相关度分数完全相同时作为第二排序键。答案里的 base
优先冲突规则是独立的合成策略，对来自已挂载 base notebook 的证据始终生效。
边可信打分、策展审核队列、个人→基准晋升同样是行为，不由 env 控制。

**用户系统：**

```text
SILICON_NOTEBOOK_ADMIN_PASSWORD   # admin 登录密码（本地默认 "admin"；production/对外监听
                                  # 必须配置非默认值）
SILICON_NOTEBOOK_AUTH_OPTIONAL    # true = 无 token 请求回退为 admin（仅本地/测试）；
                                  # false（默认）= 所有请求必须登录
AUTH_SESSION_TOUCH_INTERVAL_SECONDS # session 滑动续期写库间隔（默认 300 秒）
DEFAULT_PUBLIC_GROUP_NAME           # 可选：启动时自动确保存在的全员可见公共群组名称，由系统管理员维护（默认为空）
```

**MinerU（PDF 解析）：**

```text
MINERU_MODE             # off（默认） | http | cli
MINERU_API_URL          # 远端 mineru-api 端点（http 模式）
MINERU_BACKEND          # pipeline | vlm-auto-engine | vlm-http-client | vlm-sglang-client
MINERU_VLM_SERVER_URL   # 独立 VLM 推理服务器 URL
MINERU_PARSE_METHOD     # auto | txt | ocr
MINERU_LANG             # 如 en、ch
MINERU_MODEL_SOURCE     # huggingface | modelscope
MINERU_TIMEOUT_SECONDS  # MinerU 调用超时
MINERU_MAX_RETRIES      # 瞬态 HTTP 失败的额外尝试数，0..5（默认 2，即总共最多 3 次）
MINERU_FORMULA_ENABLE   # true/false
MINERU_TABLE_ENABLE     # true/false
MINERU_RETURN_IMAGES    # 是否保留来源图片资产，含 PDF/DOCX/PPTX/XLSX 与 Markdown data-URI/ZIP 图片（默认 true；设 0/false 仅保留文字与图注）
MINERU_MAX_IMAGE_BYTES  # 单张内嵌图片大小上限（默认 5MB，超出丢弃）
MINERU_MAX_IMAGES_PER_SOURCE # 每个来源最多保留的内嵌图片张数（默认 200）
```

可选 mineru.net 云端路径使用 `MINERU_API_TOKEN` 与 `MINERU_API_BASE`。高级云端解析选项为
`MINERU_CLOUD_MODEL_VERSION`、`MINERU_CLOUD_LANGUAGE`、`MINERU_CLOUD_FORMULA_ENABLE` 与
`MINERU_CLOUD_TABLE_ENABLE`；`MINERU_CLOUD_TIMEOUT_SECONDS` 和
`MINERU_CLOUD_POLL_INTERVAL_SECONDS` 分别控制完成期限与轮询间隔。已有自托管配置时，这些项
不会开启云端回退。独立的 `MINERU_BATCH_*` 变量仅由 `scripts/mineru_batch_parse.py` 读取，
完整可选配置见[脚本说明](../scripts/README.md#mineru_batch_parsepy--批量-pdf-转-markdown)。

**来源元素补全（`source.element_enricher`，部署插件扩展点）：**

```text
SOURCE_ELEMENT_ENRICHER_TIMEOUT_SECONDS       # 每份解析来源、整个扩展点的硬墙钟 deadline（默认 120.0，0 < x ≤ 900）
SOURCE_ELEMENT_ENRICHER_MAX_PROPOSALS         # 每份解析来源、跨全部 contribution 的补全提案上限（默认 2048，1..25000）
SOURCE_ELEMENT_ENRICHER_MAX_METADATA_BYTES    # 单个 contribution 给一份来源元素追加落库字节的上限（默认 1048576，1024..16777216）
SOURCE_ELEMENT_ENRICHER_MAX_DESCRIPTION_CHARS # 单条候选说明文字的字符上限（默认 8192，1..65536）
```

图片单图字节上限复用上面的 `MINERU_MAX_IMAGE_BYTES`，不新增独立设置。挂点、fail-open
语义与另外三个结构常量（非部署可配）见
[product-and-api_zh.md § 来源元素补全](./product-and-api_zh.md#来源元素补全sourceelement_enricher)。

解析路由由后端唯一注册表声明，并经登录后的系统配置响应投影。顺序固定为：优先已配置的
自托管 MinerU；只有没有自托管路径时才允许公共云；内置解析器保留为按格式兜底。浏览器只会
收到能力、执行边界、可用状态与固定原因枚举，绝不收到 endpoint 或凭证。

**所选来源图灰度：** 高级部署可在准备或评估所选来源通道时添加以下整组配置。默认 shadow
示例不会启用用户可见的图补充。改成 active 模式前，按
[评估流程](./operations_zh.md#所选来源图质量门scriptseval_selected_source_graphpy)
提供受信证明与匹配的语料/模型 pin；active 模式遇到空 pin 会 fail closed。

```dotenv
SELECTED_SOURCE_GRAPH_ROLLOUT_MODE=shadow
SELECTED_SOURCE_GRAPH_ATTESTATION_PATH="" # 受信的评估工件
SELECTED_SOURCE_GRAPH_EXPECTED_CORPUS_SIGNATURE=""
SELECTED_SOURCE_GRAPH_EXPECTED_MODEL_JSON=""
SELECTED_SOURCE_GRAPH_NOTEBOOK_ALLOWLIST="" # allowlist 模式的 notebook id，逗号分隔
SELECTED_SOURCE_GRAPH_ROLLOUT_PERCENT=0
SELECTED_SOURCE_GRAPH_ENRICHMENT_TOKENS=4000
```

独立开关 `SOURCE_SUBGRAPH_PPR_ENABLED`、`SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED` 与
`SOURCE_PARTITIONED_PPR_ENABLED` 分别控制部署准备部分说明的 snapshot producer、伴生产物发布
与读取；`SOURCE_PARTITIONED_PPR_MAX_ITERATIONS` 限制稀疏迭代次数。灰度的补充预算不能挤掉
历史基线证据，应按整组设置评估。

**生成问题 rollout（可选检索补充）：**

```text
GENERATED_QUESTION_INDEX_MODE
GENERATED_QUESTION_QUESTIONS_PER_CHUNK
GENERATED_QUESTION_TRIGGER_HITS
GENERATED_QUESTION_RECALL
GENERATED_QUESTION_MAX_SCAN_ROWS
```

除非运维人员明确在构建/评估该索引，否则 mode 保持 `off`。先用 `shadow` 做只含计数的 A/B，
再考虑 `on`；精确默认值与边界见产品合同，离线命令见运维文档。

`MINERU_MAX_RETRIES` 由自建 `MINERU_MODE=http` 适配器与 mineru.net 云端请求共用，
覆盖 URL 提交/轮询/结果下载以及签名文件上传。默认按 1 秒、2 秒做有界指数退避，
只重试网络/超时、HTTP 408/425/429/5xx 和空响应或非 JSON 响应；明确的 4xx、解析
终态失败和业务拒绝不重试，`MINERU_MODE=cli` 本地子进程仍只执行一次。
适配器达到终态失败（或没有产出可用元素）后，来源摄取会回退本地 PyMuPDF4LLM；
URL 来源会先下载已经过安全校验的公开 PDF。降级成功的来源仍为 `extracted`，客户端
只收到安全的 `parse_quality_warning`，之后可重新解析；只有 PyMuPDF4LLM 自身缺失或
报错时才使用 pypdf 作最后兜底。

`MINERU_RETURN_IMAGES` / `MINERU_MAX_IMAGE_BYTES` / `MINERU_MAX_IMAGES_PER_SOURCE`
同样作用于 Markdown 来源里的 `data:image/...;base64,...` 内嵌图片：这三项是所有
来源图片持久化的统一护栏，不只管 MinerU 解析出的文档。

**日志：**

```text
LLM_LOG_ENABLED / LLM_LOG_PATH / LLM_LOG_MAX_CHARS
MODEL_JSON_REPAIR_MODE  # off | shadow | on（默认 on）
EVENT_LOG_ENABLED / EVENT_LOG_DIR
DIAGNOSTICS_DIR         # 线上诊断 runtime.json / 线程栈目录（默认 .local/diagnostics）；
                        # 须尚不存在，或为服务用户所有的 0700 目录
SLOW_REQUEST_MS         # 超过该毫秒数的请求标记 SLOW（默认 3000）
SILICON_NOTEBOOK_CORS_ORIGINS
```

上方小节包含有意不放入 `.env.example` 的高级覆盖项。推理专用模型通过 TOML 把
`reasoning_agent` 绑定到独立服务，其护栏仍是 `REASONING_MAX_STEPS`、
`REASONING_MAX_SUBQUERIES`、`REASONING_TIMEOUT_SECONDS`、`REASONING_MAX_RETRIES`、
`REASONING_MAX_TOKENS`。`DEBUG_LOGS_ENABLED` 控制可选的调试日志查看器。

`USER_ACTIVITY_RETENTION_DAYS` 控制笔记本删除后最小用户分析摘要的留存天数（默认
180，可取 1–3650）。它不会延长笔记本内答案/来源/报告正文、引用或推理轨迹的生命周期。
同一个窗口也是全局问答里用到被删笔记本的那几轮的留存期：这些轮次在窗口内对所有者照常可读，
到期后清理（见 product-and-api 的「参与笔记本被删除之后」）。该值在后端启动时读取，只影响本
进程启动后删除的笔记本；已经生成的摘要与已盖戳的全局问答轮次继续使用行上已写定的到期时刻。

Excel 专业分析由部署项 `SPREADSHEET_ANALYSIS_ENABLED` 总控；摄取护栏是
`SPREADSHEET_ANALYSIS_MAX_CELLS`、`SPREADSHEET_ANALYSIS_MAX_SHEETS`、
`SPREADSHEET_ANALYSIS_MAX_CELL_CHARS`，问答输出/prompt 护栏是
`SPREADSHEET_ANALYSIS_RESULT_ROWS`、`SPREADSHEET_ANALYSIS_RESULT_CELLS`、
`SPREADSHEET_ANALYSIS_RESULT_BYTES`、`SPREADSHEET_ANALYSIS_PROMPT_ROWS`、
`SPREADSHEET_ANALYSIS_PROMPT_BYTES`、`SPREADSHEET_ANALYSIS_PLANNER_CATALOG_BYTES`、
`SPREADSHEET_ANALYSIS_MAX_TARGETS`（一次规划最多做几项表格分析）与
`SPREADSHEET_ANALYSIS_PLANNER_TIMEOUT_SECONDS`。它复用既有 `reasoning_agent` workload，
不新增模型绑定。`ANALYSIS_FAILURE_RETENTION_DAYS` 同时控制问题记录强读闸和隔离副本寿命。
精确默认值与校验范围见[产品与 API 参考](./product-and-api_zh.md#excel-专业分析与解析问题自动归档)。

`MODEL_JSON_REPAIR_MODE` 只作用于 `reasoning_agent`、`ask_answer` 与深度报告的 workload
（`report_outline`、`report_sufficiency`、`report_section`、`report_summary`）。`off` 保持严格拒绝，
`shadow` 记录响应是否可安全修复但仍拒绝，`on` 接受保守修复（默认）。它不会补全被截断的
输出，也不会放松 schema、类型或正文安全校验，修复只许恢复分隔符、不会丢弃挪动或编造文本；修复事件不含业务内容，并用模型调用的安全
`support_id` 做关联。与这项配置无关，所有 chat workload 都接受「完整对象之后只跟着零散闭合
标点」的回复（记为 `model_json_repair` 的 `status: "trimmed"`），并把不构成 JSON 转义的反斜杠
（如 LaTeX 的 `50\%`）按写下的字符读（记为 `status: "escaped"`）；两者都不算修复。

运行时聊天服务在首次调度内使用时自动协商严格 JSON Schema。
`MODEL_JSON_SCHEMA_PROBE_TIMEOUT_SECONDS` 控制可选探测预算；默认值、护栏、身份/生命周期和
回退合同统一见[模型 JSON 恢复](./product-and-api_zh.md#模型-json-恢复与流保活)。无需模型名称
白名单或新增工种绑定。不支持、忽略参数或未验证的接口保留普通 JSON；确认支持的服务在
既有提示能够无损表达时使用正式 schema。仅修改容量或显示名称会复用观察结果，接口/模型/
凭据身份变化或进程重启后重新观察。完整业务回复不遵守 schema 时，按格式累计连续失败，
达到 `MODEL_JSON_SCHEMA_FAILURE_THRESHOLD` 后，该身份下的该格式保持普通 JSON，不再探测。
所有业务传输模式均经过共享 JSON 兜底与领域校验，恢复现有回复不增加模型请求。
阈值的默认值和护栏由上面的产品/API 合同拥有。这些高级配置不加入入门 `.env.example`。

同源 `/api/*` rewrite 存在有限的代理 idle timeout，因此 Ask 每 5 秒发送一条不含业务内容的
空白 NDJSON 心跳并返回禁缓冲 header；ingress 不应缓冲 `application/x-ndjson`。这只能处理
idle timeout。CDN/负载均衡若设置了总请求时长硬上限，部署者仍须把它调到最长 Ask run 之上，
或在断连后通过已持久化 job 重新打开完成的会话。

所需 chat workload 未绑定时，摘要和回答退化为 deterministic 行为；source 解析仍会完整执行，KG 抽取阶段记录完成的 `no-llm` run，不生成合成知识。

### 统一 Python 启动环境

`bash scripts/cli.sh ...`（也可用 `npm run cli -- ...`）在执行所选 Python 命令前准备
环境。`dev.sh`、`prod.sh`、`backend.sh` 和离线包 `start.sh` 的后端启动共用
`scripts/python_env.py` 处理模块路径，解决“Python 启动后读取应用 `.env`”与
“解释器启动时让 `PYTHONPATH` 生效”的差异。

启动器先放入仓库 `backend` 的绝对路径，再合并进程和选定 dotenv 文件里的
`PYTHONPATH`，去重、剔除空项，相对项统一锚定仓库根。因此继承的 `PYTHONPATH=backend`
不再覆盖文件中的插件路径。调用目录和参数保持不变。Dotenv 使用 python-dotenv 语法与
变量插值，不执行 Shell 内容；普通配置项以进程环境优先。现有 Shell 启动脚本仍先加载
自己的 Shell 环境，其原有非 Python Shell 设置优先级不变；已经过 Shell 展开的插件
路径也与继承路径一并保留。服务与 CLI 共用的 dotenv 变量引用应写 `${NAME}`，裸
`$NAME` 展开仅属于 Shell 语法。

默认读取仓库 `.env`；`SILICON_NOTEBOOK_ENV_FILE` 可选择其他文件（相对覆盖路径锚定
仓库根），空值禁用 dotenv。启动器允许默认文件缺失，但显式指定的文件不存在或不可读
时以脱敏错误拒绝。原全栈启动脚本的 `.env` 预检保持不变。`cli.sh` 的解释器顺序是显式
`PYTHON_BIN`、仓库 `.venv/bin/python`、PATH 中的 `python3`；显式解释器无效时直接报错。
也可用 `python scripts/cli.py ...` 直接指定解释器。

启动器不会安装插件；普通 CLI 命令不启动配套服务，服务启动入口仅拉起下文显式
声明的 `services`。有独立环境合同的工具绕过 dotenv 预加载，见
[运维 → 统一命令入口](./operations_zh.md#统一命令入口)。直接调用旧脚本仍需按原要求
准备环境。源码方式接入插件时可将 `PYTHONPATH=/path/to/plugin/src` 留在 `.env`，使用
统一入口执行；也可以通过后端解释器的 `python -m pip install -e /path/to/plugin`
安装插件。`bash scripts/cli.sh extensions check` 检查配置中的插件导入与设置，不代表
配套服务已就绪。

### 部署插件（EXTENSIONS_CONFIG）

`EXTENSIONS_CONFIG` 未设置＝零部署插件，装载出的拓扑与内建组合逐字一致。设置了但不可读或解析不了（文件缺失、TOML 语法错误、未知键、条目格式非法）是**启动失败**——进程直接不起，绝不降级。离线 CLI（`batch_ingest.py` 等）装载的是同一套插件拓扑，所以修复办法是改配置本身,绝不是清空变量——清空只会静默换成另一套发现/注册组合,而不是恢复接入插件之前的行为。

```toml
[extensions."corp.ieee_search"]
bundle = "silicon_notebook_ieee.bundle:BUNDLE"
enabled = true

[extensions."corp.ieee_search".settings]
```

每条配置遵守三条铁律：只加载**点名列表里、且未 `enabled = false`** 的插件——不扫描目录、不读 entry points、不看第二个环境变量；插件自带的 pydantic `settings_model` 会把未知键或类型错误判为启动失败（可接受键集合由 core 自己从模型算出，不指望插件写 `extra="forbid"`；带 `alias` 的字段**只按 alias** 接受，与 pydantic 自身的默认行为一致，除非模型设了 `populate_by_name`/`validate_by_name`），所以密钥应该经一个环境变量名字段引用（同 `model-services.toml` 的 `api_key_env` 约定），而不是把明文值直接写进配置,任何 settings 值都不会进日志、事件或 `GET /api/admin/extensions`;插件包装进与后端**同一个** `PYTHON_BIN` 环境,不是独立解释器。插件的 `configure()` 必须廉价且无副作用——不起线程、不开网络/数据库连接、不做阻塞 I/O,这类工作留到首次真正用到时再惰性执行。插件 capability 名只能用点/下划线/短横线分隔(`:` 留给 core 自己的 `point:name` capability)。改这份 TOML——新增/删除条目、改 `bundle`/`settings`、把文件里的 `enabled` 改成 `false`——一律靠重启进程生效，没有热加载；这管的是「装不装载」这一层拓扑。已经装载的 deployment 插件另有一层不需要重启的运行时开关，见下文「运行时启停」。

运维方用下面这条命令自查某次部署的实时插件拓扑是否与配套前端构建一致:`EXTENSIONS_CONFIG=/etc/silicon/extensions.toml PYTHONPATH=backend python3 scripts/check_deployment_extension_parity.py --frontend-contract frontend/.local/ui-extension-contract.json`(退出码 `0` 对等 / `1` 漂移 / `2` 用法或环境错误)。插件包应对自己的源码跑一次 `python3 scripts/check_ui_vocabulary.py --extra-root <插件源码目录>`,拿到与 core 自己同等的中文界面文案保证。重新生成 `scripts/generate_ui_extension_contract.py` 时必须清空 `EXTENSIONS_CONFIG`——它提交的 fixture 只反映内建拓扑,绝不能带上某次部署的插件。 逐步的开发、联调与运维流程见 [`docs/deployment-extensions-sop_zh.md`](deployment-extensions-sop_zh.md)。

#### 配套服务配置

每个插件可在 `bundle`、`enabled`、`settings` 旁增加 `services`。这是部署生命周期
配置，不会传给 `configure()`。只运行显式声明的服务，不自动发现任意启动脚本；
没有这张表的旧配置无需修改。

```toml
[extensions."corp.ieee_search".services.worker]
mode = "managed"
cwd = "./plugins/ieee-search"
command = ["./.venv/bin/python", "-m", "corp_ieee_search.server"]
healthcheck_url = "http://127.0.0.1:9100/health"

[extensions."corp.ieee_search".services.worker.env]
SERVICE_MODE = "production"

[extensions."corp.ieee_search".services.worker.env_from]
API_KEY = "CORP_IEEE_API_KEY"
```

`mode` 默认 `managed`，必须显式提供 `cwd` 和非空 argv `command`。相对 `cwd`
按 TOML 所在目录解析，带路径的相对可执行文件按该工作目录解析；没有隐式 Shell
或 Shell 展开。子进程继承统一启动环境（含合并后的 Python 路径），`env` 添加字面
字符串，`env_from` 把目标变量名映射到已有的来源环境变量名；两组目标键不能重叠。
密钥通过 `env_from` 引用，不放在命令参数或 TOML 明文值里。插件 bundle 仍安装在
后端解释器中，配套可执行程序可以使用自己预先安装好的独立环境。

必须恰好声明一种 `healthcheck_url`（HTTP/HTTPS，2xx 为成功，不带凭据、查询串或 fragment）或
`healthcheck_command`（argv，退出码零为成功）。`depends_on` 是可选的
`plugin_id/service_id` 引用数组；引用缺失、已禁用、自身或循环依赖均校验失败。
`startup_timeout_seconds`、`shutdown_timeout_seconds`、`healthcheck_timeout_seconds`
的默认值及范围由[产品/API 服务边界](./product-and-api_zh.md#部署插件)统一定义；
未知键和格式错误均校验失败。所有启用的服务都是必需服务。

由 systemd、容器平台或其他运维入口管理的服务设为 `mode = "external"`，提供就绪
探测，并省略 `command`、`cwd`、`env`、`env_from`（external 模式拒绝这些字段）。
启动器不会取得该进程的管理权。整个插件 `enabled=false` 时不纳入其服务定义；
管理员运行时访问开关不改变进程。另见[可运行示例](../examples/extensions/managed-service/README_zh.md)
与[服务运维](./operations_zh.md#插件配套服务)。

**运行时启停：**

```text
EXTENSION_ADMISSION_REFRESH_SECONDS  # 服务进程重读管理员运行时开关表、收敛内存 admission 快照的间隔
                                     # （默认 3.0；范围 1..300）
```

这是叠在上面 TOML 拓扑之上的第二层、以数据库为真值的开关，不是替代它：`EXTENSIONS_CONFIG` 的 `enabled` 键依旧只表示「装不装载」，依旧只能靠重启生效，一个从未点名或标了 `enabled = false` 的插件不会因为这层开关而注册。一旦某个 `trust="deployment"` 插件已经装载，管理员就可以在 `/admin/extensions`（`PATCH /api/admin/extensions/{plugin_id}`）不重启地把它开或关；当前值存在 `extension_runtime_toggles` 表里，按 plugin id 建键，无行即启用。这一行会在插件从 `EXTENSIONS_CONFIG` 移除、之后又重新加回时保留下来——一个被卸载又重新装载的插件恢复的是管理员上一次给它这个 id 设的开关，不会被重置为启用。发起这次管理员写入的进程立即重新发布自己的内存快照；同一部署里的其它服务进程（例如多副本）各自按 `EXTENSION_ADMISSION_REFRESH_SECONDS` 的节奏收敛。零个已装载 `trust="deployment"` 插件的进程完全不起刷新线程——一个没有部署插件的常规部署仍要付一次启动时的 prime（与其它所有进程一样，组合期本就要做的那一次读表；建表迁移只在服务启动或 `database migrate` 时发生），只是不会在它之上再起一条周期轮询。离线 CLI 与批处理进程（`batch_ingest.py` 等）只在启动组合那一刻 prime 一次这份快照，运行期间不会再刷新——管理员运行中途翻的开关，一个已经在跑的批处理任务要等下一次调用才能看到。运维操作手册见 [`docs/deployment-extensions-sop_zh.md`](deployment-extensions-sop_zh.md)。


## 外部认证部署

将可选的[W3示例](../examples/extensions/w3-auth/README_zh.md)安装到后端实际使用的Python环境，将默认关闭的TOML复制到仓库外，填写环境变量引用后在副本中启用，并保留 `EXTENSIONS_CONFIG` 内其他插件条目。主仓不强制依赖W3包；示例目录可原样移到独立插件仓库维护。

`AUTH_PUBLIC_BASE_URL` 是公开API origin，需在IDaaS登记其 `/api/auth/sso/callback`。`AUTH_FRONTEND_BASE_URL` 默认使用同一origin，接收 `/auth/sso/callback`。生产必须使用HTTPS及相同hostname，保证host-only、SameSite浏览器证明可发送，推荐同源反向代理；开发可用回环HTTP和不同端口。不能从请求Host或未经信任的转发头推导这些地址。内网只有纯HTTP域名（如 `http://notebook.corp.example`）时必须设置 `AUTH_ALLOW_INSECURE_HTTP=true`；未设置时非回环HTTP地址启动即被拒，生产报 `https_required`。放行后其余origin检查（相同hostname、裸origin）不变，但授权码和会话令牌明文传输、浏览器证明cookie不带 `Secure`，只在受信内网开启；网关能配TLS时优先配TLS。两个origin还必须使用同一scheme（`AUTH_FRONTEND_BASE_URL` 为空视为与公开origin相同）：浏览器证明cookie恰在公开origin为HTTPS时带 `Secure`，HTTPS的API配HTTP前端会让每次登录都失败；开关打开时启动即拒绝这种组合，任何情况下SSO路由都报配置不可用。

**启用与回退。** 统一认证开启，当且仅当配置并启用了 `auth.provider` 插件且回调配置合法；没有持久化阶段，也不需要管理员推进。启用方式是启用插件副本（如使用运行时开关则一并打开）；回退方式是停用插件，站点随即回到本地登录，这就是应急通道。无论经配置文件还是运行时开关启用，都要求有内置管理员以外的在用管理员：管理页运行时开关在配置不合法、或没有这样的管理员时拒绝启用这类插件，插件已启用却没有这样的管理员时服务拒绝启动（`no_sso_admin`；先停用插件、设好管理员再启用）。启用前提醒共享密码（或密码为他人所知）的账号改密码，因为未经统一认证登录过的账号可被知道其密码的人关联；已经没人能进入时，回退办法是在 extensions 配置里把该插件条目设为 `enabled = false` 后重启（见[运维手册](./operations_zh.md#统一认证的启用与回退)）。provider 用户名与本站 `username` 完全一致（区分大小写）的用户直接登录；其余用户登录后二选一：用老账号的用户名和密码关联，或新建以 provider 用户名命名的账号。精确规则归产品/API参考。开启期间本地登录、注册和本人改密被拒绝，已有本地会话失效；管理员重置密码仍可用。因为是精确匹配，启用前请核对 provider 返回的工号与本站用户名的写法一致（例如小写的 `a12345678`），否则用户会被要求做选择而不是直接进入自己的账号。provider 缺失、不兼容、被禁用或回调配置不合法时报错，不会静默回退到本地登录。

高级预算为 `AUTH_TRANSACTION_TTL_SECONDS`、`AUTH_SSO_SESSION_SECONDS`、`AUTH_PROVIDER_TIMEOUT_SECONDS`，精确默认值和范围归产品/API参考。身份源命名空间不能由包版本生成。

W3专有字段、TLS/CA及Secret环境引用由插件文档维护。反向代理、APM及前端访问日志需去掉OAuth回调/交接query；主仓会去除Uvicorn认证访问记录中的query，这不会代替上游基础设施配置。

生产Settings校验仍要求非默认 `SILICON_NOTEBOOK_ADMIN_PASSWORD`；内置 `admin` 仍是本地账号，停用插件后即可使用。

## 协作脉搏部署

保持单 API worker、单实例：协作提示和在场保存在进程内。本功能没有开关；只有详情判断允许时
浏览器才轮询，单人私有库与只经公共臂可读的读者不产生轮询。连接池压力可放慢间隔，在场过期
时间同步延长。

高级设置为 `COLLAB_PULSE_INTERVAL_SECONDS`、`COLLAB_PULSE_SLOW_INTERVALS`、
`COLLAB_PULSE_POOL_WAIT_SLOW_MS`、`COLLAB_PULSE_POOL_WAIT_VERY_SLOW_MS`、
`COLLAB_PULSE_RING_SIZE`、`COLLAB_PULSE_MAX_NOTEBOOKS`、
`NOTEBOOK_ACTIVITY_RETENTION_DAYS`、`NOTEBOOK_ACTIVITY_PANEL_LIMIT`、
`NOTEBOOK_ACTIVITY_QUEUE_SIZE`，不加入入门 `.env.example`。
[产品契约](./product-and-api_zh.md#协作脉搏)维护默认值与校验关系；
[运维参考](./operations_zh.md#协作脉搏运维)维护队列诊断、证据与 schema 兼容回退步骤。
