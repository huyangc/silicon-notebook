# 运维、诊断与摄取工具

[返回 README](../README_zh.md) · [English](./operations.md)

本文覆盖日志、线上诊断、MinerU、离线摄取、检索回放、迁移与回填。按脚本查找的速查入口另见 [scripts/README.md](../scripts/README.md)。

## 统一命令入口

### SQLite 离线维护连接

写入维护请使用项目的数据库、快照与合库命令。SQLite v106 的精确 UTC 表达式索引依赖
确定性的 `sn_utc_us` schema 函数；应用连接与随附的离线备份、迁移、影子校验、合库路径会自动注册。
无需加载应用的数据库诊断也会在只读快照上注册等价的纯标准库回调，保留级联删除的查询计划证据。
自行编写 Python 连接写 Ask 行、运行 `VACUUM`、`PRAGMA integrity_check` 或带级联的
`EXPLAIN QUERY PLAN DELETE` 时，先用匹配版本的
checkout、`PYTHONPATH=backend` 调用
`app.repositories.sqlite_functions.register_sqlite_functions(connection)`。
注册是纯操作，不修改数据、不执行 SQL。普通只读 `SELECT`、SQLite backup API 和 `quick_check`
不需要该回调；独立 SQLite 命令行不会为写入与完整性检查提供它。

### 升级聊天模型上下文容量

升级后启动前，在 `MODEL_SERVICES_CONFIG` 指向的文件中，为每个 chat 服务补齐实际端点允许的 `context_window_tokens`、`max_output_tokens`，有独立输入上限时再填 `max_input_tokens`。不提供猜测的兼容默认值；缺失/无效时拒绝启动，无效在线编辑保留上一份有效配置。embedding/rerank 和离线运行不需要聊天容量字段。详见[部署参考](./deployment-and-configuration_zh.md#系统模型服务调度与诊断)。

从旧环境变量迁移时，为每个已配置 chat 角色传入可重复的 `--context-window ROLE=N`、`--max-output-tokens ROLE=N`，先检查预览再应用。多个角色合用物理服务时取声明的较小容量。工具不会自动改写现有部署配置。

长报告的「材料处理」回执显示额外调用、压缩层数及各阶段未纳入/部分采用/校验失败材料数量；这些是处理次数口径，不能当成去重来源数或完整覆盖证明。上下文超限、处理预算耗尽和无效压缩是不同稳定错误，不代表服务不可用。应缩小研究范围或修正实际端点容量，不原样反复提交。排查只记录数量和预算，不记录证据或压缩正文。

用 `bash scripts/cli.sh --help` 或 `npm run cli -- --help` 查看按用途分组的运维命令。
[命令索引](../scripts/README.md#统一-cli-入口)集中维护分组目录与最小示例，本节维护操作边界。
`batch` 接受原 `batch_ingest.py` 的全部阶段和参数，`batch-ingest` 是兼容别名。
`ingest`、`all`、`reparse` 在来源处理期间默认跳过笔记本名称／描述自动刷新，失败来源
也跳过，结束时不补刷，无需额外参数。来源摘要和论文信息照常处理；已有笔记本字段值及
自动／手动归属保持不变，后续网页端操作仍能正常刷新自动字段。
`ingest`、`all`、`reparse`、`kg` 还会跳过逐源的规模检索索引自动构建／增量排队和智能体
理解整合触发（触发计数照常累加，在该笔记本下一次来源变更或手动重建时整合）。`ingest`
即使目标笔记本已有知识图谱也不抽取，需随后运行 `kg`。`kg`、`all` 收尾重建统一知识图谱，
仅对 base 层级或已有索引的笔记本重建规模检索索引；`ingest`、`reparse` 在已有索引未更新时
打印提示（运行 `kg` 或 `index`）。
旧脚本继续支持，尾部参数、
退出码、锁、确认标志和信号处理均保持原意。Shell/Python 入口保留调用目录，输入/输出
参数中的相对路径含义不变（npm 按项目根运行）。普通应用命令不自动启动插件配套服务；
显式的 `extensions services start` 负责启动。
`extensions check` 只检查配置中的模块导入与设置，不构造 repository，也不代表服务
已就绪或管理员运行时开关已开启。

应用类命令使用[统一 Python 启动环境](./deployment-and-configuration_zh.md#统一-python-启动环境)。
独立工具保留既有环境策略：`diag`、独立日志/进程诊断、显式 trace 导出，以及自己管理
`--env-file` 的工具（MinerU 批量解析、selected-source 准备和 reflect shadow rig），
不会被入口预先加载根 `.env`；操作显式输入的模型环境迁移、Markdown 图片内嵌、来源
事实审计和 trace 文件分析也采用此策略，仍由自身解析器决定配置来源。顶层/分组帮助不读取部署
配置、不导入应用/插件；叶子命令帮助复用原参数解析器，旧位置参数维护命令则在打开
repository 前直接显示安全的用法说明。
Selected-source 准备和非 dry-run 的 reflect `report`/`search` 会额外合并自身选定文件中的
`PYTHONPATH`，其余环境值仍由原配置逻辑负责。Reflect 在自身参数解析后准备这些路径，
其他操作不预加载部署路径。Reflect 的子后端通过共享启动器读取实际
选定的文件，包括 restart 从保存状态恢复的环境文件。

合并发生在公开入口和环境层：重建分块与补缺向量不同，强制重抽/去噪与可恢复摄取不同，
在线 scale 构建保留自己的每库锁，不改用离线 batch 索引的维护锁。开发 gate、示例、
基准测试和硬编码目标的历史脚本不纳入运维目录。

### schema 归属：只有服务和 `database migrate` 迁移

只有两个进程会迁移 schema：服务启动（同时 seed 内置账户），以及显式迁移命令：

```bash
# 先停止 API 与全部后台 writer
bash scripts/cli.sh database migrate --confirm-service-stopped
# 或显式指定部署 env 文件（只按该文件选库）：
bash scripts/cli.sh database migrate --env-file /path/to/deployment.env --confirm-service-stopped
# 离线包里，在包根目录执行：
PYTHONPATH=backend .venv/bin/python -m app.scripts.migrate_database --confirm-service-stopped
```

不带 `--env-file` 时按常规部署配置读取：先看已导出的环境变量，再看 `SILICON_NOTEBOOK_ENV_FILE`
指向的文件，都没有才读根目录 `.env`。带 `--env-file` 时只读这个文件、忽略已导出的变量——与下文
selected-source 准备的约定相同。

另有三个转换工具也会写 schema，它们刻意不在这条规则内，因为都只作用于没有服务在用的目标或副本，
从不就地改在役库：`database migrate-postgres`（`migrate_sqlite_to_postgres.py`，目标必须是专用空库、
不许复用）、`database shadow start-forward`（forward shadow 的目标库，从不承接应用流量）、
`database merge`（`merge_dbs.py`，只迁移私有临时副本，并写出全新的输出库）。

其余所有会打开数据库的命令都是 *schema guest*：`batch`（全部阶段，含 `backfill-images`）、
`maintain`、`kg`、`scale` 各命令（含直接开库的 `maintain delete-leftovers` 与
`maintain promotion-targets`）、`maintain selected-source`、带 `--use-llm`/`--apply` 的
`maintain knowhow`、`maintain global-attribution`、`maintain navigation`、`eval replay`、reflect rig 的 `search`/`report`，
以及开发用的 eval 辅助脚本。guest 从不迁移、从不 seed，因此不论运维 shell 里的
`SILICON_NOTEBOOK_ADMIN_PASSWORD` 是什么，都不会改写 admin 密码。打开任何东西之前，它先用一条
裸连接确认库正好是本构建的 schema（SQLite 看 `user_version`；PostgreSQL 迁移账本须正好是
`1..N` 且 checksum 一致）。不是就以退出码 3 退出（`build_scale_index.py` 保留它文档里的退出码 2），
提示同时给出原因和解决办法（迁移命令的两种写法：统一入口与离线包里的模块写法），并且什么都不创建——
不建 SQLite 文件、不留 `-wal`/`-shm`，也不建 PostgreSQL 账本。PostgreSQL 检查根本连不上时（URL 写法
有误、凭据不对、主机不可达），以退出码 2 退出，只打印一条固定提示，不含用户名、密码、主机、端口或库名；
连上了但读不出账本（查询超时、锁等待、权限不足）时同样退出码 2，打印另一条固定提示，同样不含连接信息
与服务端原始错误；
握手受 `POSTGRES_POOL_ACQUIRE_TIMEOUT_SECONDS` 约束，两次读取受 `POSTGRES_STATEMENT_TIMEOUT_SECONDS`
约束。停服维护命令拿到维护锁之后会再核对一次 schema，期间若有人跑过 `database migrate` 也不会在
对不上的库上干活：

| 检查结果 | 提示给出的解决办法 |
| --- | --- |
| 落后一个或多个版本（`SQLite v97`，本构建需要 `SQLite v98`） | 停服后运行 `database migrate`，或启动一次升级后的服务（启动时自动迁移）；若这个库属于仍在运行旧版本的服务，改用该版本的代码运行本命令 |
| 从未初始化（SQLite 文件不存在、`user_version` 为 0、PostgreSQL 没有账本） | 启动一次服务——只有服务会建库并写入内置账户 |
| 比本构建新，或账本有缺口、checksum 不同 | 改用与在役服务相同版本的代码运行本命令 |

因此升级后要做离线维护的顺序是：停服 → 升级代码 → `database migrate --confirm-service-stopped`
（或启动再停止一次升级后的服务）→ 跑维护命令 → 启动服务。

`database migrate` 在两种后端上都要求 `--confirm-service-stopped`（只是运维声明，不会替你停服）。
它执行与服务启动相同的迁移，持有与所有 PostgreSQL 维护命令相同的库级维护锁（锁被占用时直接报告、
不等待），从不 seed，库已是当前版本时什么都不做；从未初始化的库、比本构建新的库、账本对不上的库
一律拒绝。退出码：0 已迁移或已是当前版本，2 缺少确认参数、`--env-file` 读不了、维护锁被占用或连不上库，
3 本构建无法迁移这个库。
不打印数据库 URL。

## 插件配套服务

开发、生产、仅后端和离线包的启动入口先准备统一 Python 环境，再启动显式配置的
插件配套服务，等待就绪后启动主应用。停止/退出路径回收自身管理的进程。服务在
`EXTENSIONS_CONFIG` 中声明，字段见[配置参考](./deployment-and-configuration_zh.md#配套服务配置)；
未配置服务就不会产生配套进程。

配套服务就绪不替代主应用既有就绪契约：`npm run start` 仍是后台启动主应用，不等待
后端 readiness。后台交接后才发生的应用故障需要执行正常停止命令，不属于配套服务
启动尝试失败。

```bash
bash scripts/cli.sh extensions services validate
bash scripts/cli.sh extensions services start
bash scripts/cli.sh extensions services status
bash scripts/cli.sh extensions services logs
bash scripts/cli.sh extensions services stop
```

`validate` 校验服务配置、可执行入口、环境引用以及插件导入/设置，不启动配套服务、
不连接数据库。`start` 先执行相同检查，再串行化生命周期变更，先依赖后被依赖服务，
就绪后才返回。配置和有效启动环境相同且健康的会话可复用；环境比较包含继承变量，
仅排除 Shell 记账变量（`_`、`SHLVL`、`PWD`、`OLDPWD`）。因此 npm 新增变量或不同
`PATH` 可能阻止复用先由 CLI 启动的会话；应持续使用相同入口/环境，或先停止旧会话。
复用时会重新检查全部必需服务（含外部依赖），且不会阻塞另一终端的停止命令；重检失败
仍保留已有会话的原始归属。启动器在等待配套服务时会转发取消信号，无需等完整就绪超时。
启动控制器只响应第一次取消：回滚期间再按 Ctrl-C 或再收到 TERM 都会被吸收，回滚照常做完。
需要强退时对控制器进程执行 `kill -9`，再运行正常的停止命令。在终端前台直接运行
`extension_services.py start` 时也可以用 SIGQUIT（Ctrl-\），但启动器放在后台的控制器继承了
被忽略的 SIGQUIT。配套服务启动期间启动器本身消失（被杀，包括 SIGKILL）时，控制器把它当作
取消（直到会话转为就绪的那一刻都算）：回滚自己启动的部分（复用的会话不动），并删除启动器的回执。启动完成时控制器已经退出，已在运行的会话
不依赖启动它的启动器。

配置或有效启动环境改变则必须显式 stop/start。失败只回收本次新建进程，不影响先前复用
的会话或外部服务。`stop` 按依赖反序停止，核对已保存的进程归属，先优雅终止，再
强制清理；不按占用端口或单独一个 PID 识别目标。

`npm run dev`（`scripts/dev.sh`）把两个服务留在前台，所以 Ctrl-C、TERM、HUP 就是它的
正常退出方式。收尾与 `scripts/prod.sh`（交接前被打断时）共用 `scripts/launcher_cleanup.sh`。
uvicorn 和 `next dev` 都是启动器的直接子进程（各自用 `exec` 启动，前面没有 npm 或 shell
中间层），启动器同时给两者发 SIGTERM，信号直达服务本身；随后最多等待
`START_CLEANUP_GRACE_SECONDS`（默认 10 秒，须为正整数，否则在启动任何东西之前以 2 退出），
仍在运行的服务发 SIGKILL（stderr 会打印 `startup child PID <n> did not stop after SIGTERM;
sending SIGKILL`），回收两者，最后才停止本次启动的配套服务。退出码：Ctrl-C 为 130，
TERM 为 143，HUP 为 129。

等待期间再按 Ctrl-C（uvicorn 会提示 "CTRL+C to force quit"）或再收到 TERM、HUP，不会杀死
启动器：它立即结束等待，对仍在运行的服务发 SIGKILL，配套服务照常停止、回执照常删除，
退出码仍是第一个信号的。终端发出的信号就是这种情形：Ctrl-C 到达整个前台进程组，也会打断启动器
自己的等待，这个打断不再中止收尾（启动器带 `set -e`，收尾本身不带）。第二次 Ctrl-C 是通过
被打断的等待察觉的，所以恰好落在两次轮询之间的那一下会被漏掉（再按一次），只发给启动器 pid
的重复 SIGINT（`kill -INT`）也一样，因为 bash 不会对「正在处理其处理函数的那个信号」再运行
trap；这两种都要等宽限期结束才被察觉。发给 pid 的重复 TERM、HUP 立即生效。信号来得太早、还没来得及记下 pid 的子进程（信号落在
fork 与赋值之间）会经 `$!` 找回并同样停止。

`dev.sh` 启动 `next dev` 之前，先在 `frontend/` 下以自己的直接子进程运行前端的 UI 插件同步
（`node scripts/sync-ui-plugins.mjs`，即 `npm run dev` 原先作为 `predev` 钩子执行的那一步）。
同步失败则不启动前端、停掉后端并以同步的退出码退出；同步期间被取消，同步与后端同样被停掉；
同步期间后端先退出，启动器以后端的退出码退出并停掉同步。此后某个服务自己退出时，启动器以
该服务的退出码退出，并用同样的方式停掉另一个。两个启动器都不给 uvicorn 传
`--timeout-graceful-shutdown`，上述宽限期是退出时限的唯一约束。

`status`、`logs`、`stop` 使用保存的运行状态，所以当前 TOML 被修复或删除后，旧
会话仍可管理。`logs` 只显示安全的生命周期事件，不包含子进程原始输出、探测响应、
命令参数、路径或环境值；业务日志由服务自己负责配置并脱敏。受管进程意外退出时，
会话标记失败并停止剩余受管服务；不自动重启，也不降级为可选服务。

排障先查看 `extensions services status` 和 `logs`，再校验当前配置。检查可执行文件
是否安装、工作目录是否按配置目录解析、引用的环境变量是否存在、就绪探测是否正常、
依赖是否有效。修复原因后执行 stop/start。`extensions check` 是独立的模块导入/设置
诊断，不代表服务就绪。批量摄取不隐式启动服务，应先显式启动服务或启动完整应用；
管理员插件开关只影响访问。

## 全局问答恢复

全局问答在浏览器断连后继续运行；重新打开 `/ask` 可通过已保存的会话获取进度。
服务器启动时把遗留的未完成全局任务标记为 `interrupted`，提示重新提交；普通仓库实例化
和离线工具不补偿正在运行的服务器所拥有的任务。正常关闭先发送取消信号，在配置的关闭
预算内等待，再关闭共享模型与数据库资源；越过关闭边界的工作线程不能继续保存。
尚未提交的持久任务保留运行状态，由下次启动补偿为已中断；后台完成不能覆盖已取消或
已中断终态。解读局部答案前检查未检索和降级回执：超时后缩小选库范围，准备 scale 索引
以改善语义召回。跳过原因刻意不点名成因；可排查的原因码是 `chunk_federation_skipped` 事件——在全局
run 下它在笔记本、失败异常类名与耗时毫秒之外多带一个 `reason`，不带异常消息、SQL 或问题原文。
阶段时限到点时仍在执行、被本次 run 放弃的腿带 `lane="abandoned"`，用来把「被放弃」与「跑完了」分开。
原因码有四种：
`timeout`（逐库预算到期、PostgreSQL 取消语句、或 SQLite 中断）、`saturated`（剩余预算内借不到连接——
池被打满、查询根本没跑，运维抓手是池容量或并发，不是用户的选库范围）、`queue_deadline`（阶段时限
到点时该库仍在共享检索池里排队，一次查询都没发出，因此「请缩小范围」是错的建议）、
`unavailable`（其余）。带 `arm="keyword"` 的行属于全局双语关键词补召回腿，它**没有**对应的覆盖
回执：按 kind 对照回执计数时要把它们排除。这条臂每次调用另发一条 `ask_stage` 事件（`reasoning` 一次 run 可能调用多次）
（`stage="global_keyword_arm"`，只含参与库数、有结果的库数、合并条数、失败库数与耗时，不含文本）。
单库问答的关键词补召回臂（chunk 模式与 `reasoning` 的首轮播种词法臂、`search_chunks` 的 `keywords` 共用）失败时同样不记 model_error、不上横幅，只发一条 `ask_stage`（`stage="chunk_keyword_union"`、`status="failed_open"`，只带 `notebook_id` 与异常类名 `error_type`）。`reasoning` 的语料语言探测（规划/reflect，或产出已确认意图关键词的问题理解步）失败时同样只发一条 `ask_stage`（`stage="reasoning_corpus_langs"`、`status="failed_open"`，只带 `error_type`），关键词退回 zh/en 默认，提问照常。
带 `arm="exact"` 的行属于全局精确标识符查找腿，同样没有覆盖回执、同样要排除；这条臂只在查询含可
探测名称时每次调用发一条 `ask_stage` 事件（`reasoning` 一次 run 可能调用多次）（`stage="global_exact_arm"`，只含参与库数、有结果的库数、
合并段落数、合并节数、失败库数与耗时，不含标识符、问题或路径文本）。
`chunk_federation_evidence_unavailable` 表示某次调用的证据指纹读不出来，
受影响的引用因此按名字被标为「无法核对」。终态引用复核从不作废答案：它逐条判定每一条引用与锚点，
给未通过的打标记（线上只有 `changed` / `source_gone` / `unverifiable` 三种），答案照常整份交付。
按 id 读到的指针快照也算一次 run 的首个真实快照：同一次 run 里，知识图谱指针在元素被修改之前读过、列举又在修改之后
读到新原文时，这条引用会被报为 `changed`，尽管答案依据的是后读到的原文；这是有意保留的保守方向——宁可报出变化，也不藏起变化。
`global_ask_citations_partial` 报告这样一份答案，只含计数（`checked`、`failed`、三类计数，以及内部
原因码 `changed` / `source_gone` / `unattested` / `unreadable` / `unattributed` / `out_of_ceiling`
的 `reasons` 计数）；`unattested` 表示没有任何生产者为该元素登记过检索时刻快照。只有出现
`unattributed` / `out_of_ceiling` 时才另发 `global_ask_citation_scope_diagnostic`——这两种只可能来自
检索层缺陷（某条通道漏了归属或越过了冻结的来源天花板）、需要修，其余是与正在编辑的用户抢跑。
`global_ask_citation_check_read_failed`（`read`、`error_type`）表示终态读失败，相应引用按「无法核对」
报告。`producer_evidence_attested`（`producer`；`method` = `read` 带 `elements` 计数，`pointers` 带 `elements`、
`read` 与 `attested` / `live` / `dead` / `unknown` / `already_unknown` 计数——`attested` 是本次 run 已用真实
快照登记过的 id，`already_unknown` 是本次 run 已声明读不到、不再重读的 id——或 `passages` 带 `passages` 计数——后者是 mix
分支知识图谱叠加通道的原文段，生产者名 `kg_overlay_passages`）与 `producer_evidence_unavailable`（`producer`、
`reason` = `read_failed`/`no_reader`、`elements`、可选 `error_type`）覆盖联邦检索之外的检索时刻登记；被取消的
run 直接抛出取消，两个事件都不发。改动之前被旧复核整份作废的行保留原句。已退役的独立全局检索链路带走了
`global_retrieval_skipped` 与 `global_retrieval_ann_starved` 两个事件，它们不再出现。
词法降级不再有逐库披露，它和别的 run 一样只发 `chunk_bruteforce_skipped`；降级清单现在只表示
「该库有部分检索腿失败」。
逐库检索并行执行，进程级上界是 `GLOBAL_ASK_RETRIEVAL_CONCURRENCY`，并在**在途联邦调用**之间公平
分配（一次 `reasoning` 作业会同时发起多次）；放宽选库范围因此同时消耗连接，而不只是墙钟时间。
全局 run 使用引擎自己的 retrieval-run 类别（`ask_chunk` / `ask_reasoning`），不再有独立类别；
大参与库那一腿不冷加载共享整库索引。区分靠事件上的 `scope: "global"`：全局 run 里写出的每一条事件
（各阶段 `ask_stage`、`retrieval_run_stats`、跳过回执等）都带这个字段，`notebook_id` 照旧（run 级阶段
是锚点库，联邦腿是该腿检索的库）；`scripts/diag_retrieval_latency.py` 把全局 run 的 run 总计单独列成
`ask_chunk(global)` / `ask_reasoning(global)`。

**参与笔记本被删除之后的全局会话**：删除笔记本的最终事务（与写 `retained_user_activity` 同一事务、同一
个到期时刻 `USER_ACTIVITY_RETENTION_DAYS`）给用到它的全局问答作业盖 `global_ask_jobs.retained_until`；
这些轮次在窗口内对所有者照常可读，到期即被读闸挡掉，启动恢复或下一次删除笔记本时物理删除（作业
清空的会话一并删除）。排查「删了库之后全局会话打不开」时先看这一列：为空说明该轮没被盖戳（库在本
特性上线前被删、或经孤儿收尾路径删除），照旧 404；有值但仍 404，多半是另一个仍存在的参与库本人已
读不了——那是刻意的保守判定，不是故障；经 MCP / Agent token 读取恒为 404，同样是刻意的。
盖戳在 PostgreSQL 上经 `idx_global_ask_jobs_participants`（GIN）只读命中的作业；SQLite 没有对应索引，
盖戳是一次全表扫描（先用 `instr` 在原始 payload 上做字节预筛，再对命中的行做 `json_each`），在删除的
最终写事务里执行——SQLite 只作镜像部署，规模有限，这是已知取舍。

### 全局问答归因回填(`scripts/backfill_global_ask_attribution.py`)

自 SQLite v98 / PostgreSQL 0078 起，全局问答作业落为 `done` 时在同一事务里把它归入的笔记本写进
`global_ask_job_notebooks(job_id, notebook_id)`（检索到 ∪ 引用到；两者皆空时为参与库减被跳过的库，
`global_ask_attribution.job_attribution`），并把 `global_ask_jobs.attributed` 置 1。知识分析看板的「提问」
据此计入归入本库的全局问答。迁移**不回填**：升级前已完成的作业 `attributed = 0`、没有归因行，看板对它们
沿用旧的 payload 判据（`attribution_sql`），数字与回填后完全相同，只是更慢。

**自动回填**：每次服务启动、就绪之后（与 `memory-orphan-sweep` 同一位置，从不推迟就绪），启动日志先写一行
`global ask attribution: N done job(s) with attributed=0`；N 大于 0 时提交**一次**后台回填（作业名
`global-ask-attribution-backfill`），结束时记 `global ask attribution backfill: written=… skipped=…
unreadable=… pending_after=…`（只有计数与异常类名）。正常情况下升级后无需手动操作。

**手动补跑 / 预览**：

```bash
PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py --dry-run   # 只读，报待补数
PYTHONPATH=backend python scripts/backfill_global_ask_attribution.py             # 补写
```

- 两条路径共用 `run_backfill`：按作业 id 分页（`--batch-size`，默认 500），每页一个事务。PostgreSQL 上先
  `SELECT … ORDER BY id FOR UPDATE SKIP LOCKED` 拿这一页的行锁、**从不等待**——别的事务（例如删库的
  `stamp_retained_turns`）正持有的行被跳过、留给下一次（计入 `skipped`，`pending_after` 报出），所以不会与删库
  组成锁环；再用一条带 `attributed = 0` 复核的 UPDATE … RETURNING 置位、插入归因行。万一仍报 `40P01`，整页重试。
  幂等，中断后原样重跑只处理剩下的；`--after-id` 从某个 id 之后续跑，`--limit` 限制本次条数。
- 命令**不拥有 schema**：与所有维护命令一样是 [schema guest](#schema-归属只有服务和-database-migrate-迁移)
  ——不对在役库跑迁移 DDL，也不跑会无条件重写 admin 密码的 seed。库不是本构建的 schema（因而不可能还没到
  v98 / 0078）时直接拒绝（退出码 3，提示原因和解决办法），不替它迁移。服务运行时可以跑。
- payload 读不回 `GlobalAskJob` 的作业只报告（`--report` 逐行写 `{"job_id", "reason": "payload_unreadable"}`，
  不写正文）、不改动，继续走 payload 判据计数；退出码：0 完成，1 有这类作业，2 参数错误或连不上库，
  3 库不是本构建的 schema（落后、从未初始化、比本构建新、账本有缺口或 checksum 不同）。
- 进度：`SELECT COUNT(*) FROM global_ask_jobs WHERE status='done' AND attributed=0` 即剩余数（命中部分索引
  `idx_global_ask_jobs_unattributed`，回填完成后该索引为空）。大量回填后对 PostgreSQL 执行一次
  `VACUUM ANALYZE global_ask_jobs`（以及 `global_ask_job_notebooks`）：回填改写了大部分已完成作业行，刷新统计
  和可见性图后规划器才会按新分布选计划。

**回填完成前的代价**：PostgreSQL 上未回填部分经部分索引与参与库 GIN 索引的交集只读**本库参与过的**未回填
作业，代价与这个数成正比——#935 在生产量级 payload 上测得本库参与 1535 个作业时约 270–300 ms；SQLite 没有
参与库索引，未回填部分要解析**全站**每个未回填作业的 payload，与全站未回填数成正比。本机 ABAB（全站 5000 个
已完成全局作业、每份 payload 约 8 KB；看板一次读取比不计全局回答时多出的耗时）：

| 本库参与 | 后端 | 全部未回填 | 一半未回填 | 回填后 |
| --- | --- | --- | --- | --- |
| 50 | PostgreSQL | +1.2 ms | +1.4 ms | +0.3 ms |
| 50 | SQLite | +34 ms | +17 ms | +0.04 ms |
| 1500 | PostgreSQL | +23 ms | +19 ms | +3.2 ms |
| 1500 | SQLite | +34 ms | +17 ms | +0.33 ms |

所以服务就绪后会自动回填；回填完成后看板计数只读归因表。完成路径多写的归因行对一次作业落定的写事务影响
可忽略（PostgreSQL 约 +0.05 ms，SQLite 在测量噪声内）。

### 导航页标记回填(`scripts/backfill_navigation_chunks.py`)

自 SQLite v101 / PostgreSQL 0082 起，建块时只凭文档自身结构判定哪些 chunk 是导航页——目录、图表清单：
正文主要由同一来源**其他**部分的标题组成、按文档顺序排列、成段地覆盖、且不在它自己所属的那一部分之内
（`app/services/navigation_chunks.py`；不看标签词、不用目录行正则；五条条件与阈值见
[导航页判定](./product-and-api_zh.md#导航页判定)）。文档有编号或面包屑、能看出层级时，章节自己的开篇概述、对本节
下属小节的汇总表属于正文，不标记；两者都没有的文档看不出这一点，这类段落或表格只按其余条件判定。建块在写 chunk 的同一事务里把这些块写成
`chunks.navigation = 1`，并把 `sources.navigation_scanned_at` 置成与 `chunked_at` 相同的时刻：这个凭证是
代际令牌，两者相等即「当前这批 chunk 已判定」。检索不把导航块排进结果。标题数超过判定上限的来源不判定
（其块保持 0），建块或回填记一条内容无关事件 `navigation_detection_skipped`（`notebook_id`、`source_id`、
`stage`、`reason=too_many_titles`、`title_count`）；判定出错绝不让建块失败——块照常写入、不打标记也不置凭证，
并记 `navigation_detection_failed`（`notebook_id`、`source_id`、`stage`、`error_class`）。迁移**不回填**：
升级前分块的来源（或 `NAVIGATION_DETECTION_ENABLED=false` 期间分块的来源）凭证为空或与 `chunked_at` 不同，
判定前照旧参与排序。

**自动回填**：每次服务启动、就绪之后（与全局问答归因回填同一位置，从不推迟就绪），启动日志写一行
`navigation backfill: N source(s) to judge`；N 大于 0 时在轻活维护池里启动一轮回填（作业名
`navigation-backfill`）。每个作业只处理一页待判来源，处理完把下一页作为新作业重新提交，所以不会长期占住
轻活池的工作线程；最后一个作业记 `navigation backfill: judged=… sources_changed=… chunks_changed=… busy=…
abandoned=… failed=… pages=… pending_after=…`（只有计数与异常类名）。逐来源不等待地取导入服务的来源分块锁，
读该来源的标题与 chunk、判定，只写标记有变化的行和凭证，在一个 compare-and-set 事务里提交——来源的
`chunked_at` 已变就放弃该来源、留到下次。PostgreSQL 上这个事务的锁等待上限低于 `deadlock_timeout`，与来源
删除（加锁顺序相反）相遇时让路的一定是回填。来源分块锁被占的来源记为 *busy*：持锁的可能是该来源的解析或
重新分块（它会自己置凭证），也可能是体检的向量补齐、来源目录的写屏障、MCP 来源探针（它们不置凭证）——所以
一轮结束时对 busy 来源有界地补扫一轮，仍被占的留到下次启动。每页对块有变化的笔记本各标一次 dirty。镜像笔记本
（`notebooks.sync_origin` 非空）一律不碰（见下）。判定关闭时不运行；离线批处理作用域一开启，就在下一个来源处
停下。正常情况下升级后无需手动操作。

**预览、手动重跑、回滚**（范围必须显式给出：`--notebook-id <id>` 或 `--all-notebooks`）：

```bash
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --dry-run                  # 只读：逐来源块数/命中数/将改变数
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --notebook-id nb-… --dry-run --show-sections # 并列出命中块的章节标签
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --confirm-service-stopped    # 判定待判来源
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --rescan --confirm-service-stopped  # 重判全部已分块来源
PYTHONPATH=backend python scripts/backfill_navigation_chunks.py --all-notebooks --clear --confirm-service-stopped   # 数据级回滚
```

- 命令是 [schema guest](#schema-归属只有服务和-database-migrate-迁移)（统一入口为 `maintain navigation`）：不迁移、
  不 seed，库不在本构建的 schema 版本时以退出码 3 拒绝。写库与服务内回填同一套 compare-and-set，不依赖进程内锁；
  PostgreSQL 上写库（重跑或 `--clear`）要求 `--confirm-service-stopped`，dry run 不需要。
- `--clear` 在一个事务里把范围内的标记全部清 0、凭证全部清空（顺序扫描 `chunks`；PostgreSQL 上抬到维护语句超时
  底线），并标记涉及的笔记本 dirty。判定仍开着时下次启动会重新判定这些来源；
  要保持清空，先把 `NAVIGATION_DETECTION_ENABLED` 设为 false。误判时要立即止血、不写库，用读侧开关
  `RETRIEVAL_NAVIGATION_FILTER_ENABLED=false`。判定关闭时写库被拒（退出码 2），dry run 照常可用。
- 镜像笔记本（增量同步的目标端）上的标记和凭证都来自源端：回填和本工具（含 `--clear`）都不写它们。要判定或清除，
  在源端操作、由下一次导入带过来；目标端本地唯一的手段是上面的读侧开关。
- 退出码：0 完成；1 有来源未判定（读写之间被重新分块、写入因锁等待让路、补扫后来源分块锁仍被占，或单个来源失败），
  重跑即可；2 参数错误或连不上库；3 库不在本构建的 schema 版本。
- 进度：剩余数为
  `SELECT COUNT(*) FROM sources s WHERE s.chunked_at IS NOT NULL AND (s.navigation_scanned_at IS NULL OR
  s.navigation_scanned_at IS DISTINCT FROM s.chunked_at) AND s.notebook_id NOT IN (SELECT id FROM notebooks
  WHERE sync_origin <> '')`（SQLite 把 `IS DISTINCT FROM` 写作 `IS NOT`）。回填或 `--clear` 会改写 `chunks` 行：
  开着增量同步时下一次导出会带上它们，目标端导入后重建派生索引（见[增量同步设计](./incremental-sync-design.md)）。

## 超过 9 999 个元素的来源：按旧顺序生成的派生数据

解析来源的元素 id 是 `el-<source_id>-NNNN`（解析序号，四位补零）。SQLite v105 / PostgreSQL 0086
之前，所有读者都把 id 的字节序当成文档序，从第 10 000 个元素起就错了：`...-10000` 排在
`...-1000` 与 `...-1001` 之间。本版起所有读者按 `created_at`、序号位数、id 排列一篇来源的元素
（`backend/app/repositories/element_reading_order.py`）。不超过 9 999 个解析元素的来源、knowhow
单元格与晋升出处，读出来与以前完全一样。深拷贝与导入的笔记本乱序是另一个既有缺陷，另行修复，
见[深拷贝与导入的笔记本：元素顺序](#深拷贝与导入的笔记本元素顺序)。不改写任何数据：
顺序由 id 算出，所以来源详情、引用所在页、文档概览、按类型列举（公式、表格、图片）与过程步骤
顺序立即就对。

这类来源当初按旧顺序**生成**的东西，在重建之前保持原样：

- **分块**（及其向量、生成问题、导航页标记）：第 1 000 个元素附近的段落里可能夹着
  10 000-10 999 号元素；
- **知识图谱抽取**：抽取窗口按旧顺序读元素；
- 基于这类来源预览或抽取的**命令目录**，以及针对它做的图片回填 `--dry-run` 计划（落库前重新规划）。

找出受影响的来源：精确统计序号超过四位的元素（两种后端通用；会把每一行元素读一遍，大库请在
低峰期跑）：

```sql
SELECT s.notebook_id, e.source_id, COUNT(*) AS elements_past_9999
FROM source_elements e JOIN sources s ON s.id = e.source_id
WHERE (CASE WHEN substr(e.id,1,length(e.source_id)+4)=('el-'||e.source_id||'-')
       THEN length(substr(e.id,length(e.source_id)+5))
            -length(ltrim(substr(e.id,length(e.source_id)+5),'0123456789'))
       ELSE 0 END) > 4
GROUP BY s.notebook_id, e.source_id;
```

逐篇重建受影响的来源：

- **只修检索（分块、导航页标记、分块向量）：**
  `PYTHONPATH=backend python scripts/build_chunks.py <notebook_id> --source <source_id>`
  只重建这一个来源，不重新解析、不重新抽取，嵌入成本按它自己的分块数计。不带 `--source`
  会重建该笔记本的全部用户来源，嵌入成本按**整本**笔记本的分块数计——优先用 `--source`。
  在 PostgreSQL 上这属于离线维护：先停掉 API 与全部后台 writer，再加
  `--confirm-service-stopped`（该参数只声明已经停服，不会自己停服）。
- **全部（含知识图谱抽取）：** 在来源详情里点 **「重新解析」**，重新解析文档，并按新顺序重建它的
  全部派生数据。
- **镜像笔记本**（`notebooks.sync_origin` 非空）要在**源环境**里重建，增量同步会把重建后的行带
  过来；不要在镜像上原地重建。
- **图片回填：** 以前 `backfill-images` 在这类来源上因 `alignment_drifted` 跳过的图片（旧顺序
  打乱了对齐），重建之后对该来源（`--source-id`）再跑一次即可补上。

不超过 9 999 个元素的来源无需处理。

## 深拷贝与导入的笔记本：元素顺序

深拷贝与 `.snbk` 导入保留元素的 `created_at`，以前却给每个非 knowhow 元素铸一个随机的
`el-<uuid>`；读者按 `created_at`、序号位数、id 排列，这种 id 的位数项恒为 0，于是拷贝出来的来源
在同一时刻内按随机 id 排——任何篇幅都乱序：来源详情、引用所在页、文档概览、按类型列举、过程步骤
顺序，以及在副本上**重新**分块、重新抽取或图片回填时读到的元素顺序。分块本身的 `element_ids`
列表保序，所以检索不受影响。

本版起拷贝与导入**沿用**原 id 的序号：`el-<原来源 id>-<后缀>` 变成 `el-<新来源 id>-<后缀>`
（`-NNNN`、超过四位的序号与图片回填的 `-gMMM` 原样保留），其它形态的 id（晋升出处
`el-promo-<hash>`、更早的拷贝留下的 `el-<uuid>`）变成 `el-<新来源 id>-~<原 id>`；knowhow
单元格仍按投影公式重算。于是副本里每个读者的顺序与原库逐元素一致，再拷贝一次也一样，且 id 不会
随拷贝代数变长（`backend/app/repositories/element_reading_order.py` 的 `copied_element_id`）。
分块、知识对象与事实的证据、事实元素、元素向量照旧随同一张映射改写，仍指向同一个元素。

**存量：** 本版之前做的副本与导入**仍然乱序**，本版不改写它们。找出这类来源（两种后端通用；
会把每一行元素读一遍，大库请在低峰期跑）：

```sql
SELECT s.notebook_id, e.source_id, COUNT(*) AS minted_elements
FROM source_elements e JOIN sources s ON s.id = e.source_id
WHERE s.source_type NOT IN ('knowhow', 'promotion', 'memory')
  AND substr(e.id,1,length(e.source_id)+4) <> ('el-'||e.source_id||'-')
GROUP BY s.notebook_id, e.source_id
HAVING COUNT(*) > 1;
```

它也会列出不是拷贝产生、但 id 形态非常规的来源（如开发种子数据），处理前先确认来源是否来自拷贝或导入。

现有的处理办法（任选其一，均为用户侧操作）：

- **原库还在：** 重新深拷贝或重新导出、导入一次，新副本按原顺序；旧副本确认无用后删除。
- **原库已不在：** 在副本的来源详情里点 **「重新解析」**，按文档重新生成元素（`el-<来源 id>-NNNN`）
  并重建该来源的分块与知识图谱抽取（会调用模型）；以前回填过的图片要对该来源（`--source-id`）
  再跑一次 `backfill-images`。

不提供、也不计划提供原地改写存量 id 的维护命令（2026-10-29 裁决）：元素 id 还被问答记录、报告与分享
快照里的引用，以及增量同步的变更日志引用，原地改写要么连带改写它们，要么让它们的锚点失效。

## 自动记忆建议运维

个人模式、数值护栏与各读者口径见[自动用户记忆建议](./product-and-api_zh.md#自动用户记忆建议)，
绑定、在线预建索引和回滚顺序见[部署参考](./deployment-and-configuration_zh.md#系统模型服务调度与诊断)。
分别核对 `/api/system/config` 的接线与模型就绪状态；用户 `manual` 是正常关闭，不是作业卡住。
部署 / 按类开关停止新工作，不停止候选过期。

未发布的 SQLite v106 / PostgreSQL 0087 迁移同时创建本地 `memory_suggest_read_fences`
及已开启用户的局部索引。边界只存库 / 用户 id 和最近一次彻底失权时刻，防止迟到的旧提问
完成通知回放上一段成员身份。每对最多一行，不设 TTL；删库级联清理，账号清理按 scaffolding
处理。不随笔记本复制或跨环境同步；shadow 切换保留，合库只保主库一侧。升级不重建或回填历史失权期。

PostgreSQL 模式写先取专用事务 advisory 屏障的排他锁，失权变更取共享锁，均早于组 / 库 /
用户 / 开关 / 作业行锁，防止尚未提交的开启逃过读者集合捕获。不同库的撤权仍可并行；普通模式
读取和回答完成钩子不取此锁。短暂、仅数据库的撤权事务可能让低频模式更改稍等，不持锁调用模型
或供应商。账号开关清理也在行锁前走排他侧（位于既有 auth advisory 之后）。
开启时刻在取得 SQLite 写锁或 PostgreSQL 模式屏障后才采样。群组新增成员（含邀请入组与转让
组长时的提权）在组根之后锁住已授权的笔记本，因此交叠的新增读权与撤权不会误记失权，
或丢弃连续可读期间的窗口。
取消分享也在同事务删除链接成员后才采样失权时刻，与之前更新链接令牌的时刻分开。

`AUTO_MEMORY_SUGGEST_ENABLED=false` 全停，或用澄清 / 反复 / 纠正类开关隔离一类；纠正类使用
`AUTO_MEMORY_SUGGEST_CORRECTED_ENABLED`。修改部署设置后
重启。未采纳草稿仍可审核并接受有界过期；已忽略与已过期行不会自动删除，所以创建预算并不
意味着存储不再增长。用户可明确删除本人的记录。关闭时的 `delete_unadopted` 只处理仍有读权
的库里还处于 candidate 的建议，不触及不可读或 rejected 记录。

服务端和既有 agent-profile 恢复同处恢复 running 作业，把每次中断计为失败批次；readiness
之后再调度过期。既有周期删除清扫线程执行独立过期 pass，删除清扫失败不抑制它；认领后的
建议作业在检查积压前也清理本人的过期草稿。部署和全部按类开关关闭时仍执行清理，无需另起
清扫线程。离线 repository 客户端不能对仍由活跃服务进程拥有的作业执行启动恢复。

`memory_suggest_run` 仅记录属主 / 库 id、outcome、按类计数、去重 / 负缓存 / 写入数、模型
状态与耗时；`memory_lifecycle` 增加 `suggestion_created`、`suggestion_expired`，带
`suggested_signal`。这些事件不含问题、回答、标题、正文或异常消息。排查 `failed` 看异常
**类名** / 原因码，`model_unavailable` 看绑定；`backlog` / `daily_cap` 是正常预算闸。
反复失败或中断的批次最终在运行事件里记 **`model_status="gave_up"`**，不是作业
`last_outcome="gave_up"`。游标越过该批，之后触发可继续；没有即时自动重试。

只读、零模型的聚合检查：

```bash
python scripts/auto_memory_stats.py --db .local/silicon_notebook.db
python scripts/auto_memory_stats.py --database-url "$DATABASE_URL" --since 2026-10-01
```

可加 `--notebook-id` 缩小范围。SQLite 用只读与 `query_only` 打开，PostgreSQL 用只读连接，
不写数据。JSON 包含信号 / 状态计数、采纳 / 忽略 / 过期漏斗、成熟的弃用观察队列、作业
outcome / 原因码和已持久化引用卡计数，不打印内容或记忆 id。没有成为引用卡的检索命中无法
统计，已删除行也无法计入历史弃用率，这是测量限制。`--since` 接受 ISO 日期或日期时间
（无时区按 UTC）；SQLite 对回答的过滤比较存储时间文本，混用时区形式时边界可能偏移，
比较队列时宜使用统一 UTC 快照。这些聚合不是端到端回答质量评测；消耗模型的评测须另获同意。

分别按[产品契约的 D11 退出阈值](./product-and-api_zh.md#自动用户记忆建议)评估 `clarified`、
`repeated`、`corrected`。第三类也有独立部署开关，一类采纳率低不要求关闭其他类。采纳率
使用按类漏斗的 `adoption_rate`（已采纳除以已采纳、已忽略与已过期的决定总数，不含待处理），
累计提议数结合保留的聚合证据确认；当前数据库快照不能重建已删除的提议，不能单凭它证明
已达累计阈值。这是运营复核，不会自动关闭。在[评估出口台账](../fangan_todo.md#实验开关评估出口)
记录决定，修改对应类别开关后重启；已有建议仍可审核，过期清理照常运行。

## 无主 Memory 来源

服务就绪之后，每次服务启动都会跑一次后台清扫（作业名 `memory-orphan-sweep`），删除 Memory 已不存在的
Memory 派生来源：`memory_id` 为 NULL 或空的来源（在拷贝不再携带 Memory 之前做的 notebook 拷贝留下的），
或 `memory_id` 指向的行不存在或不是 `confirmed` 的来源（硬删除的残留）。它们与成员退出、硬删除走同一条
Memory 来源移除，每次至多 200 个同一 notebook 的来源（一页按 notebook 切分，一次调用的事务只涉及一个
notebook）：无主来源合并进共享对象的证据被剥掉（共享对象保留），它的对象所在的、
或 canonical id 铸自它的对象的每个概念簇整簇删除，点名这些簇的审阅候选一并删除；它的元素、元素/对象/关系
向量、知识对象与关系、事实、簇成员、抽取记录以及任何 chunk 行随之一起删除，该 notebook 标记为待重建知识图谱。
清扫从不调用模型。启动时没有可清的就不起作业、也不写事件。

事件只带标识符与计数：`memory_orphan_sweep_started`；某个来源删除失败时的 `memory_orphan_sweep_failed`
（带 `source_id` 与 `error_class`）；`memory_orphan_sweep_completed`，带 `deleted`、`gone`（在读取与
移除之间被别的写者删掉：一次调用的来源数减去它实际移除的数）和 `failed`。一次调用失败时逐个来源重试，
一个失败的来源不会拖住其余来源；该来源的任何错误都记为 `failed`，包括因为它不是 Memory 来源而被拒绝
（无主查询从不返回这种来源）。失败的来源被跳过、下次启动重试；连续三个来源失败会结束这一轮，其余的
留到下次启动。读取无主清单本身失败（例如语句超时）时，同样发一条只带 `error_class` 的
`memory_orphan_sweep_failed` 并结束这一轮。没有进度标记：无主来源本身就是队列，按 id 顺序每次读 1000 个（页大小只界定单条语句的
结果，从不改变最终结果）。

确认完成：干净启动之后，`SELECT count(*) FROM sources s WHERE s.source_type = 'memory' AND
NOT EXISTS (SELECT 1 FROM memory_items m WHERE m.id = s.memory_id AND m.status = 'confirmed' AND
m.id <> '')` 应返回 0；体检项 `H12`（只读，修复动作 `none`）给出单个
notebook 的同一数字。探测每页对 `sources` 扫一遍。PostgreSQL 16 上的实测（100 万个 sources，其中 30 万个是 Memory 来源，
id 随机，32 万条 Memory，机器负载均值约 45）：启动探测（`EXISTS`，零无主）1.7 秒；读取一页在零无主时
0.5 秒（200 行）到 0.7 秒（1000 行），存在 5000 个无主时 1.5 秒；体检单库计数 28 毫秒；而此前带 `OR` 的写法
会沿主键整表走一遍，探测就要 59 秒。谓词特意写成一个可去相关的 `NOT EXISTS`（不带 `OR`），让规划器走反连接。
每次删除还会脱敏该 notebook 保留的模型输出诊断件（每个无主来源一次），与任何来源删除完全一样，所以清扫会
悄悄清掉受影响 notebook 的这些诊断件。`H12` 只有数量：不指出任何来源、属主或内容。在 SQLite 上，移除还会删掉已删对象在 `kg_objects_fts` 里的行
（Memory 来源移除会删，普通来源删除不删）；`chunks_fts` 会保留已删 chunk 的行，与任何其它来源删除之后的情形
完全一样（Memory 来源通常没有 chunk）。

## Memory 导出的大小上限

`MEMORY_EXPORT_MAX_BYTES`（默认 `268435456`，即 256 MB；最小 1）限制一次成员记忆导出
（`GET /notebooks/{id}/memories/export`）读进内存的正文总量。导出会在发送之前，在一个快照里读完该成员在
这本笔记本里的全部记忆，所以下载期间这些内容一直留在服务器内存里；超过上限时读取随即停止，在发出任何内容
之前返回 413 `export_too_large`，带条目数与上限。请按 worker 的内存来定：一次导出至多占用这么多正文（外加
每条的少量元数据），同时进行的导出会叠加。单条正文至多 40,000 字符。

## 知识图谱里的记忆隔离

由成员记忆派生的知识图谱行只属于该成员（产品合同见
[知识图谱里的记忆](./product-and-api_zh.md#知识图谱里的记忆)）。升级到 PostgreSQL 0067 / SQLite v87 会删除
旧版本混进共享派生层的内容；迁移做不到的部分，由启动后的一轮后台任务重建。

**部署前：普查。** 在升级**之前**取的生产快照上运行
`PYTHONPATH=backend python3 scripts/memory_isolation_census.py --database-url <快照地址> --storage-dir <存储目录> --all-signals`。
只读，不调模型。它会列出：

- 启动后会被重建的每本笔记本：F 组是持有记忆来源的库，一定重建；G 组列出被排入的库及触发信号，加
  `--all-signals` 时逐个信号单独判断；
- 会被排入完整 scale 构建的每本笔记本：SCALE 组，即不可拷贝库中，持有隔离前 scale 索引的，或只有隔离前独立
  可视化且对象数超过 `VIZ_SYNC_BUILD_MAX_OBJECTS` 的；
- 每本的对象数和 `merge_review_pairs`，即上次重建送模型复核的歧义种子对数。再重建一次，送出的数量大致相同。

普查有三点局限：`merge_review_pairs` 读的是 `kg_rebuild_checkpoint`，迁移会删掉 F 的检查点，所以升级后再跑，
F 会显示为 0；这个数不含概念描述的模型调用，应视为下限；SCALE 列的是最终会排的集合，不反映排入的时机（scale
构建要等该库知识图谱已隔离才排，见下文）。概念描述只给多成员概念写，且只重算名字或引文有变化的、以及上次生成
失败而留空的（引文取去重排序后的前 8 条；按名字与这 8 条引文的签名复用旧描述，canonical id 变了也照样复用）；
社区构建不调模型。dirty 库自上次
重建以来 `kg_mutation_seq` 已经前进过，输入版本本来就变了：对迟早会被刷新的库，这笔复核花费是提前支付，不是
新增；只有对永远不会被刷新的库才是新增。检查本身的实测成本：干净的 100 万对象库 3.3 秒、610 条语句（按缓存
冷热为 3.2–11.1 秒）。

**迁移。** 升级到 PostgreSQL 0067 / SQLite v87 是一个事务。汇总日志在 PostgreSQL 上写进 **PostgreSQL 服务器
日志**（`RAISE LOG`），在 SQLite 上写进**应用日志**（`silicon_notebook.sqlite.maintenance`），字段与英文版相同
（`affected_notebooks`、`memory_objects`、`clusters_removed`、`communities_removed`、`memory_chunks_removed`、
`private_kept`、`promotions_rejected`、`conflicts_applied_on_shared_nodes`、`conflicts_applied_on_shared_edges`、
`cross_owner_stripped`、`evidence_scan_notebooks`、`seed_check_notebooks`），只含计数。`private_kept` 是保留了
手工合并进来的共享证据的记忆对象数，只有记忆主人可见。

- 迁移若超过 `POSTGRES_STATEMENT_TIMEOUT_SECONDS`，或在 `POSTGRES_LOCK_TIMEOUT_SECONDS` 内拿不到锁：整个事务
  回滚，服务报未就绪。调大后重启即可，不会留下半截状态。实测 2M 对象时最慢语句 1.9 秒。
- 没有按被删一侧建索引的窄表，删除时要整表读一遍：按概念侧删除 mention 边，15.6M 行耗时 3.0 秒。证据扫描的
  耗时随 F 中最大的那本线性增长，这里的「那本」指非公共库，或反向索引未认证的公共库：100 万对象 × 8 条证据为
  2.3 秒；读完 200 万对象库的全部证据为 13.5 秒。
- 开着变更捕获时，迁移的删除会进 change-log（实测 16 万条，耗时约多 10%），下一次导出会带上。可以升级前关闭
  capture、升级后再开，也可以让导出带上这些删除（与 0065 的先例相同）。

**改动过共享行的已应用冲突。** 迁移会删除所有引用记忆派生对象或关系的冲突候选，已应用的也删除。汇总日志中的
`conflicts_applied_on_shared_nodes` / `_edges` 统计的是曾为记忆对象或关系改动过共享对象或关系的已应用冲突：
节点「modify」把内容合并进了共享对象，节点「discard」把共享对象置为 `conflict` 状态，由记忆关系胜出的边
「discard」把共享关系的审核状态置为 `rejected`。迁移不会还原这些行。要拿到清单，唯一的办法是在升级**之前**
运行下面的只读 SQL（两种后端相同），升级后这些候选记录已不存在：

```sql
WITH m AS (SELECT ko.id FROM knowledge_objects ko JOIN sources ds ON ds.id = ko.source_id WHERE ds.source_type = 'memory'),
     mr AS (SELECT kr.id FROM knowledge_relations kr JOIN sources ds ON ds.id = kr.source_id WHERE ds.source_type = 'memory')
SELECT k.id, k.notebook_id, k.kind, k.resolution, k.winner_ref, k.left_ref, k.right_ref
FROM kg_conflict_candidates k
WHERE k.status = 'applied' AND (
  (k.kind = 'node' AND (
     (k.resolution = 'modify' AND (k.left_ref IN (SELECT id FROM m) OR k.right_ref IN (SELECT id FROM m))
      AND (CASE WHEN k.winner_ref IN (k.left_ref, k.right_ref) THEN k.winner_ref ELSE k.left_ref END) NOT IN (SELECT id FROM m))
     OR (k.resolution = 'discard' AND k.winner_ref IN (k.left_ref, k.right_ref) AND k.winner_ref IN (SELECT id FROM m)
      AND (CASE WHEN k.winner_ref = k.left_ref THEN k.right_ref ELSE k.left_ref END) NOT IN (SELECT id FROM m))))
  OR (k.kind = 'edge' AND k.resolution = 'discard' AND k.winner_ref IN (k.left_ref, k.right_ref)
      AND k.winner_ref IN (SELECT id FROM mr)
      AND (CASE WHEN k.winner_ref = k.left_ref THEN k.right_ref ELSE k.left_ref END) IN (SELECT id FROM knowledge_relations)
      AND (CASE WHEN k.winner_ref = k.left_ref THEN k.right_ref ELSE k.left_ref END) NOT IN (SELECT id FROM mr)))
ORDER BY k.notebook_id, k.id;
```

**已收录的记忆内容（体检 H10）。** H10 大于 0 表示经通用申请路径批准的贡献把记忆内容拷进了公共知识库。迁移与
体检对已批准的申请都不做改动，由部署负责人决定；决定前先用下面的 SQL 列出（两种后端相同）：

```sql
SELECT pc.id AS candidate_id, pc.notebook_id AS source_notebook_id, pc.object_id AS memory_object_id,
       b.notebook_id AS public_notebook_id, b.id AS public_object_id,
       CASE WHEN b.source_candidate_id = pc.id THEN 'created_from_memory' ELSE 'absorbed_memory_evidence' END AS how
FROM promotion_candidates pc
JOIN knowledge_objects b ON b.source_candidate_id = pc.id OR (pc.base_match_id <> '' AND b.id = pc.base_match_id)
WHERE pc.status = 'approved' AND pc.object_type <> 'memory'
  AND EXISTS (SELECT 1 FROM knowledge_objects ko WHERE ko.id = pc.object_id AND ko.notebook_id = pc.notebook_id
      AND EXISTS (SELECT 1 FROM sources ds WHERE ds.id = ko.source_id AND ds.source_type = 'memory'))
ORDER BY pc.id, b.id;
```

**标记。** `unified_kg_state.memory_isolation_version`：

- 0 = 等待隔离重建（持有记忆来源的库——包括持有记忆来源的公共知识库，由同一个启动后台任务重建，无需手动，
  这类库由体检 H11 提示——以及检查后排入的库）；
- 2 = 等待启动后检查（其余所有有簇的库，包括公共知识库和副本；副本会补一行默认值的 state）；
- 1 = 已隔离。

**就绪后的后台任务。** 服务报告就绪后跑一轮：

- 先检查所有 2（事件 `memory_isolation_seed_checked`，结果 `queued` / `clean`，带信号名 `dirty` / `seed` /
  `stale_reference`）；排入的库按迁移处理 F 的方式重置并置 0；
- 再经普通重建路径重建所有 0（`memory_isolation_rebuild_started` / `_completed`）；只有重建正常返回后标记才
  置 1；
- `_deferred` 表示该库维护槽被占用（用户在刷新图谱或补上关联，或离线 CLI 在跑），定时器每次启动最多补跑
  20×30 秒，之后由下次启动接着做；
- `_failed`（阶段与异常类名）保留标记，下次启动重试。

启动时的无主记忆来源清扫（`memory-orphan-sweep`）比这轮任务先提交，但两者实际并发：清扫跑在普通 daemon
线程上，这轮任务进重活维护池，所以先后只是提交顺序。清扫若在某库重建期间删掉它的无主来源，该库会带着脏标记
留给下一次重建；结果都正确，最多多一次重建。

后台任务不会删除管理员的合并决定：入队时只删除 sentinel 一侧所铸对象已不存在的合并候选。被取代代次的簇和
社区里可能残留已删除记忆的文本。读者只读发布代，所以看不到；这些残留会在下一次重建前的回收中，或在启动恢复
（`_reap_stale_community_generations` 及其簇孪生）时删除。启动恢复每次启动至多回收 40 页
（`_RECOVERY_REAP_PAGES_BUDGET`），有催收欠账（`derived_catchup_from`）的库会被跳过，所以大库可能要多次启动
才清完。

本版本起，手动「刷新图谱」或 `backend/app/scripts/recluster_kg.py` 也能完成一个库。重建只有在运行期间没有新的
知识图谱变更时才清除笔记本的脏标记；否则脏标记保留，由下一次重建处理。任何一次真正重新聚类的重建也会把
`memory_isolation_version` 置 1；输入未变的跳过路径不经过这一步。隔离重建后台任务从不走跳过路径：它先清掉
排入库已存的输入版本，所以重建一定重新聚类，结束时写入的总数（`unified_kg_status`）只计共享部分；之后再置标记。

**完成判据**：下面这条 SQL 返回 0（两种后端相同），即各库体检 H9 为 0：

```sql
SELECT count(*) FROM unified_kg_state u JOIN notebooks n ON n.id = u.notebook_id
WHERE u.memory_isolation_version <> 1 AND n.status NOT IN ('copying','deleting','importing');
```

**并且**各库的索引状态里没有隔离前的工件（见下文）。权威划分：数据库重建队列看本标记，磁盘工件看工件自己的
manifest 字段。

**可视化与 scale 索引。** 隔离升级之后，升级前建成的索引和可视化在重建完成之前一律不再使用，适用于所有笔记本
（含或不含记忆，公共库也一样）：manifest 里没有 `memory_isolation` 字段的工件不再提供；索引状态显示为过期，
节点数和 ANN 条数为 0；对象数不超过 `VIZ_SYNC_BUILD_MAX_OBJECTS` 的笔记本在第一次读取时当场重建可视化，更大的
笔记本在其 scale 索引构建发布之前不显示预览。知识图谱语义检索按精确版本读取索引，所以在笔记本的索引重建完成
之前，检索只返回词法结果。因此升级前建成的每个索引都会多做一次完整构建，只读已存的向量和数据行，不调用模型
（1M 对象约 100 秒）。

- `SCALE_INDEX_AUTO_ENABLED` 为真时，迁移后的处理为下列不可拷贝笔记本排入这次完整构建（事件
  `memory_isolation_scale_queued`），不论 tier、不论是否持有记忆：知识图谱已隔离（标记为 1），并且持有隔离前
  scale 索引，或只有隔离前独立可视化且对象数超过 `VIZ_SYNC_BUILD_MAX_OBJECTS`。重建被推迟或失败的库，要等其
  重建成功后再排；每次启动只重排仍未盖戳的。
- 其余情况请手动构建：开关为假时；以及可拷贝库（不超过 `NOTEBOOK_COPY_MAX_ROWS` 行）手工建过 scale 索引、或有
  超过该阈值的可视化时，无论是否开启自动，都必须手动构建。

在升级前建成的索引上做 fold 会被拒绝并改为完整构建（事件 `scale_fold_refused`，原因 `memory_isolation`）。如果
只有记忆发生变化（索引所依据的共享数据行没有变——对象、关系及其审核状态、段落、簇、对象与关系向量——且索引建成后
知识图谱没有重建过），下一次 fold 只重写 manifest
（1M 对象规模下不到 1 秒；来源分区伴随工件与每次 fold 一样重新发布）；否则改为完整构建（事件
`scale_fold_refused`，原因 `kg_rebuilt_since_build`、`build_settings_changed`（同义边、提及边等建图设置与索引
建成时不同）或 `shared_content_changed`）。重写 manifest 时写入的是核对共享数据行之前读到的版本与来源水位，所以
这期间新摄入的共享来源会让索引显示为过期，由下一次 fold 收进来。构建期间若持续有记忆进入
索引，重试一次后丢弃（事件 `scale_index_build_discarded`，原因 `memory_appeared_during_build`），现有索引保持
不变；下一次知识图谱写入会重新触发自动索引，也可以手动再建一次。fold 若发现它将发布的内容里有记忆，就什么也
不发布，改走完整构建（事件 `scale_fold_refused`，原因 `memory_reached_fold`）。没有记忆的笔记本的成本：执行的
语句与从前相同，另外多出找不到记忆来源的记忆 id 读取和语句内排除。PostgreSQL 上，语句内排除的开销与不过滤相同；SQLite 上，整表读取慢
13–30%（30 万行实测：对象 147 → 195 ms，关系 149 → 174 ms，viz 对象 271 → 293 ms）。

**隔离完成前的图谱视图。** 笔记本在隔离重建完成之前（`memory_isolation_version <> 1`），图谱视图与邻居视图
不会使用落盘预览：小库直接读实时数据；大库的图谱视图不显示预览，大库的邻居视图会说明暂时无法定位该节点，
并区分是图谱预览尚未生成，还是当前预览里还没有这个节点，下一次索引构建后可用。邻居焦点不在落盘预览里时，
也按同样方式处理。

## 图谱维护：更新概念排行

用户点「重新合并」或「更新分析」会检查概念排行表头及两条世代序。图谱与其它分析产物已新鲜，
但排行缺失或过期时，任务走只补账本路径发布排行，不重新划分图谱。升级后每个库首次这样的更新
可能需要几分钟。期间任务持续占用该库维护槽，竞争发起的「补上关联」或「删除知识图谱」返回
409。自动整理不会为补排行而触发这条路径；本来就会重算图谱分析的重建会随同发布排行。
已部署大库在下一次「更新分析」产出排行前，排行返回 `not_computed`。

## 合并规则升级：概念种子空间 2

本版本把概念合并种子换成新规则（产品契约见 [统一 KG](./product-and-api_zh.md) 的「概念合并种子」）：先去掉
原文里的空白、连字符、下划线，再把其余标点变成空格，「Q-Former」「Qformer」从此是同一个合并后的知识对象；
`CLUSTER_ALGO_VERSION` 同时升到 4，待确认合并多一档「同名不同写法」候选。

**发布顺序。** 需在包含 cluster-map 写入修复的版本（PR #948）之后发布：本版本让每个已部署库的下一次
「更新分析」都全量重新合并一次，没有那个修复，PostgreSQL 上第一次全量合并的写代段可能撞上
`POSTGRES_STATEMENT_TIMEOUT_SECONDS`。

**懒收敛（不自动排队）。** 升级后不会在启动时自动重建任何库。每个库在下一次「更新分析」或整理时全量重新合并
一次，届时：

- 合并结果按新规则重排，几乎所有多词概念的合并后知识对象 id 都会变一次；同一次重建还按新的划分算法把主题
  板块从头重新划分一次（见[主题板块划分](#主题板块划分热启动与一次性重新划分)：两者随同一个迁移 v102 / 0083
  到来，在这一次重建里一起发生）；概念描述按签名复用，只有代表名因此换掉的那些会重新生成；
- 已存的合并决定按当前对象的名字重算成新种子对，在同一次合并的待确认合并刷新事务里落库，发事件
  `kg_merge_decisions_recomputed`：`translated` 已重算的行数，`suspended` 找不到对应对象而保持原样的行数，
  `decision_rows_added` 新增的决定行数，`override_keys` 因驳回在新规则下会撞成同一种子、而保留旧种子
  （`~v1:<旧种子>`）的键数，`unresolved` 与确认决定冲突、只能以确认为准的驳回数，`v2_rows_moved` 已按新规则
  存下、因这次合并保留旧种子的键把它们的对象移走而重新落键的决定数（决定跟着对象走；移过去后若把一条驳回的两侧
  连起来，以确认为准，那条驳回计入 `unresolved`），`superseded` 因所指的种子对已有更强的决定而删掉的决定行数
  （同一种子对只留一条决定：确认优先，其次驳回，再次暂缓；已存的行也一样，每个读取方按同一顺序取，与行序无关）。
  悬置的行留在旧空间，以后每次全量合并都会再试；
- 图谱分析面板在这之前显示「合并规则已更新，需要更新一次」，「需要开发处理」区的 S1 项显示「已修复，更新
  分析后生效」。

库完成这次合并之前，新上传的内容照旧按旧规则放进旧的合并后知识对象（`unified_kg_state.concept_seed_version`
仍为 1）；放置途中这次合并恰好发布的，会按新规则重新放置；之后同一规则下的全量合并若又保留了一个旧种子（较晚才翻译出的驳回），id 同样会变，放置也同样重做。所以同一个库里不会混用新旧两种 id。升级后新建的库
从一开始就用新规则。深拷贝的副本沿用源库已发布合并所用的规则；拷贝时源库待重建的，副本不带合并结果，按新规则
放置。用 `scripts/merge_dbs.py` 导入的库同样沿用源库已发布合并所用的规则。

**跨库混合期。** 按图检索与联邦推理把活动库与参考库里同一个 canonical id 当作同一个枢纽。一个库已换到新规则、
另一个还没换时，多词概念的跨库桥接失效，直到两边都完成这次合并；单词概念不受影响。建议先在低峰期重建参考库
（公共知识库）：在线时打开参考库点「更新分析」，或在停服维护窗口里运行

```bash
PYTHONPATH=backend python -m app.scripts.recluster_kg <notebook_id> --confirm-service-stopped
```

然后让活动库在下一次「更新分析」时自然切换。

**没有状态行的库。** 升级前做的深拷贝、之后一直没写过图谱的副本，带着旧规则建的合并结果，却没有
`unified_kg_state` 行，缺行会读作新规则。迁移给每个这样的库（带着概念簇的）补一条旧规则（1）的状态行，其余列
取默认值——不脏、从未重建，所以「是否已构建」与新鲜度的判断和之前完全一样——它和其他库一样，在下一次「更新分析」
时切换。`scripts/merge_dbs.py` 同样给导入后仍有概念簇的库补一条状态行，带上源库已发布合并所用的规则。

**进度查询**（两种后端相同）：

```sql
-- 还在旧规则上、已有合并结果的库（迁移补的副本状态行 cluster_count 为 0）
SELECT u.notebook_id FROM unified_kg_state u
WHERE u.concept_seed_version = 1
  AND EXISTS (SELECT 1 FROM concept_clusters c
              WHERE c.notebook_id = u.notebook_id AND c.object_type = 'concept');
-- 某个库还没重算（悬置）的决定
SELECT count(*) FROM concept_merge_candidates
WHERE notebook_id = '<id>' AND seed_version = 1 AND status IN ('confirmed','rejected','deferred');
```

**实测**（本机 PostgreSQL 库副本上的 nb-b37185f4ae：9,400 个概念对象、1,880 条已存合并决定；为排除写代段超时，
`POSTGRES_STATEMENT_TIMEOUT_SECONDS` 临时调到 900 s）：

| | 升级前代码全量重建 | 升级后第一次「更新分析」 | 再点一次「更新分析」 |
| --- | --- | --- | --- |
| 概念种子 → 合并后知识对象 | 7,151 → 6,649 | 7,080 → 6,611 | 跳过（输入未变） |
| 总耗时 | 86.8 s | 85.3–87.7 s | 0.1 s |
| 其中写概念簇 | 4.5 s | 4.7–5.0 s | — |
| 其中 claim 段（含它的写代段） | 58.0 s | 55.3–58.0 s | — |
| 峰值 RSS | 399 MB | 390–398 MB | — |
| 重新生成的概念描述 | — | 64（其余 1,128 个按签名复用） | 0 |
| 决定重算 | — | 已重算 1,875、悬置 5、新增 7 行，保留旧种子 0、冲突 0 | — |

两列耗时相同：第一次「更新分析」的额外开销（决定重算、同名不同写法一档）都在 1 s 以内，大头仍是 claim 段的写代段。

`KG_MERGE_SQUASH_CANDIDATES_MAX`（默认 1000）是「同名不同写法」候选每次至多写入的对数，触顶发
`kg_merge_squash_candidates_capped`，只保留成员最多的组。

开了变更捕获（`sync capture`）的部署：迁移 v102 / 0083 回填两列并补上缺的状态行，每写一行记一条变更——SQLite
上是每个已有状态行（概念种子空间回填为 1；PostgreSQL 用列默认值，不触发捕获），两个后端都有的是为带着合并结果却
没有状态行的库补的每一条状态行，以及每个已有主题板块（`communities.board_key` 回填为板块 id）。下一次导出会把这些行重发一遍，接收端回填出同样的值，所以内容
不变，但导入并非没有代价：导入一条 `unified_kg_state` 行，总会把目标端该笔记本的 `kg_mutation_seq` 往前推
（这是导入对每条状态行的统一规则，保证缓存的图不会与一个并非由它构建的版本相等）。因此状态行到达的每个
笔记本在目标端都读作陈旧：它的 KG 缓存与分析账本在下次使用时重建，主题板块的新鲜闸一直开着，直到下一次
刷新。SQLite 上这是每一个已有笔记本，发生在升级那一刻。这与本次升级要求每个库做的第一次全量重建在接收端
造成的失效是同一种（那次重建改写的状态行下次导出时也会被发过去，而它本来就每库都要做），所以开了变更
捕获的部署是每个笔记本多一轮、也更早的同种失效，而不是另一类影响。

## 公共知识库里晋升对象的出处

晋升进公共知识库的知识对象现在由公共库自己承载出处：每个原件对应一个类型为 `promotion` 的可见来源
（「收录自：<原标题>」），每条证据对应它的一个元素（产品契约见
[Memory 与 Agent MCP](./product-and-api_zh.md#memory-与-agent-mcp) 里关于晋升的段落）。本版本起批准晋升即按此写入；
升级到 **PostgreSQL 0068 / SQLite v88** 时改写升级前已批准的数据。

**迁移。** 一个事务，只改数据（不改表结构），不调用模型。按公共知识库（`notebooks.tier = 'base'`）找出证据里指向
「不是本库来源」的对象——反向索引被确认完整时（`unified_kg_state.source_index_backfilled = 1` 且没有未完成的
`source_index_backfills` 行）经反向索引查找，另外扫一遍本库证据找没有来源 id 的条目（反向索引不收这种条目）；未确认完整
的库逐个读取全部对象证据——逐条改写：

- 原件是成员**个人记忆来源**的条目**一律丢弃**（失败即关，裁决 M1：只有记忆隔离闸口出现之前批准的数据可能带有）；
- 由已批准的**个人记忆晋升**建立的对象按现在的批准规则改写：每条记忆一个「晋升自个人记忆：<记忆标题>」来源（封版迁移仍写这一旧措辞，读取时统一显示为「收录自个人记忆：…」，库内数据不改），证据卡
  只保留保存的摘录。合并进既有对象的个人记忆晋升在迁移里无法与通用晋升区分，按通用规则处理；
- 其他条目：原元素还在时取它的现文，否则取保存的摘录，两者都没有则丢弃。

每个被改写的库都标记为 dirty 并把 `kg_mutation_seq` 加一（与一次批准相同），派生层按新证据重建。摘要行在 PostgreSQL
写进服务器日志（`RAISE LOG`），在 SQLite 写进应用日志（`silicon_notebook.sqlite.maintenance`）：
`promotion-provenance migration: libraries=… objects_rewritten=… entries_rewritten=…
entries_dropped=… objects_without_evidence=…`（只有计数）。`objects_without_evidence` 是证据全部被丢弃的对象数；
此后任何来源范围都不会让它们进入回答，管理员可以删除或重新晋升。

- 成本：每个公共库的证据都要读一遍——没有来源 id 的条目可能在任何对象上，没有索引能找到它；所以已确认完整的反向索引
  （`idx_kos_notebook`，按本库来源做反连接）省不掉这一遍读取，只把需要展开的对象收窄到含外库条目的那些。PostgreSQL
  实测（即全读情形）：104 万对象、204 万条证据、1 万条外库条目的库，全程约 7 秒，最慢一条语句 4.3 秒。连接池的
  `POSTGRES_STATEMENT_TIMEOUT_SECONDS` / `POSTGRES_LOCK_TIMEOUT_SECONDS` 生效；超时则事务回滚、启动报告「未就绪」，
  调大后重启即重试。
- 升级前先备份：应用层无法撤销这次改写。之后若回退代码，数据仍可读（晋升来源就是普通可见来源）。

**确认已完成。** `SELECT count(*) FROM sources WHERE source_type = 'promotion'` 显示建立的晋升来源数。公共库里不应再有
指向别的笔记本来源或没有来源 id 的证据；PostgreSQL 上可这样核对（它会读取公共库的全部证据，请在低峰执行）：

```sql
SELECT ko.notebook_id, count(*) AS foreign_entries
FROM notebooks n
JOIN knowledge_objects ko ON ko.notebook_id = n.id
CROSS JOIN LATERAL jsonb_array_elements(
  CASE WHEN jsonb_typeof(ko.evidence) = 'array' THEN ko.evidence ELSE '[]'::jsonb END
) AS ev(item)
WHERE n.tier = 'base' AND jsonb_typeof(ev.item) = 'object'
  AND NOT EXISTS (SELECT 1 FROM sources s
                  WHERE s.id = COALESCE(ev.item ->> 'source_id', '')
                    AND s.notebook_id = ko.notebook_id)
GROUP BY ko.notebook_id;
```

升级后它不返回任何行（没有来源 id 的条目也算在内，迁移会改写它）。

**日常运行。** 晋升来源的详情类型显示「收录」；来源列表里仍有知识条目引用它时徽标显示「已收录」，已无条目引用时显示
「不在图谱中」。它不占库主的上传文档名额。任何管线都不处理它：知识图谱抽取在入口拒绝它（`scripts/reextract_notebook.py`
与 `extract_source` 都清不掉它的对象，重抽与 `scripts/build_chunks.py` 的名单也不含它），它不是分析目标、不计入待分析、
不补抽论文信息、不分块、不进索引管线的来源快照、不补元素向量、图片与来源事实，不被缺分块体检项报告，命令目录不读它，
也不计入知识库画像的语料统计，无需维护。它的 `parse_status` 是终态 `extracted`，来源列表从不把它显示为处理中。删除它
时从引用它的知识条目证据里摘掉它的条目，只删除因此失去全部证据的条目；被合并进来的本库原生条目保留自己的证据。

## 主题板块划分：热启动与一次性重新划分

主题板块（`communities`，图谱分析视图里的板块列表）由 `backend/app/services/kg_partition.py`
划分：逐连通分量跑 Leiden，以已发布的划分热启动，每个板块带一个跨重建不变的 `board_key`（设计
`docs/superpowers/specs/2026-10-19-kg-analysis-findings-design_zh.md` 第五节 S2）。同一张图、同一份已发布
划分永远给出同样的板块与同样的 key，与关系到达的先后无关。

这次重新划分与[合并规则升级：概念种子空间 2](#合并规则升级概念种子空间-2)随同一次升级到来：迁移
v102 / 0083 同时带着两者，每个库升级后的第一次全量重建在同一趟里重新合并概念、冷启动划分板块（那一节的
变更捕获说明也覆盖 `board_key` 的回填）。

**一次性重新划分。** 迁移 v102 / 0083 给 `unified_kg_state` 加 `community_partition_version` 与
`community_partition_mode`（存量库一律是 0 / ''），并把每个存量板块的 `board_key` 回填成它自己的
id。每个库下一次**真正重建板块图**的重建（图谱变过之后的刷新图谱、合并之后的重建、`recluster_kg`）
读到版本 0 就**冷启动**：用新算法从头划分一次。升级后的第一次刷新图谱对每个库都是这样一次重建，
图谱变没变都一样：同一次升级提高了聚类算法版本（`CLUSTER_ALGO_VERSION` 为 4），这次刷新因此重新合并
而不是跳过，重新合并收尾的那次板块重建是强制的，读到版本 0 即冷启动。只有跳过重新合并的刷新才不动
划分，第一次之后，图谱没变的刷新都是这样：它只补分析账本、不划分（所以也不会消掉下文挂着的按需冷启动
请求）。不需要手动步骤，也没有额外一趟，成本就是那一次重建本身。冷启动照样读已发布的
板块来续用 key：新板块的成员大部分来自某个旧板块（互为最佳匹配，Jaccard ≥ 1/2）时沿用旧 key，
所以旧 id 会以 key 的身份留下来。续用按成员比对，而升级后的第一次重建同时把库切到概念种子空间 2，多词
概念的合并后知识对象大多会换 id：主要由这类概念组成的板块这一次会拿到新 key，此后照常续用。删除知识图谱、发布新的索引流水线都会把这两列复位，之后的那次
重建同样冷启动。

**此后每次重建都热启动，`force` 也一样。** 起点是已发布的划分；只有图本身带来真实的模块度增益时
板块才会变。强制重建不是冷启动：每一次真正的重新合并都以 `force` 重建。

**按需冷启动。** `PYTHONPATH=backend python -m app.scripts.recluster_kg <notebook_id>
--cold-partition --confirm-service-stopped` 先把该库的版本写回 0，再重建：丢掉划分的历史，key 仍按
成员续用。请求在某次重建发布它自己的划分之前一直有效，所以中途中断的话，下一次重建照样冷启动。
SQLite 部署下脚本不要求停服，可能已有一次重建在飞：这时脚本自己的那次重建被挡住、不划分，脚本会
如实说明（「请求已记下，下一次真正重建板块图时冷启动」），而不是说已经冷启动。在飞的那次照常发布
板块，但不会覆盖这个请求：它写版本时对自己认领后读到的值做比较再写（CAS），0 保留下来，并记一条
`community_partition_version_held`。

**没装 igraph** 时划分回退到 networkx Louvain，一律冷启动（`partition_mode=cold_fallback`），发布时
版本记 0：那不是当前分区算法的划分，所以下一次有 igraph 的重建冷启动，而不是从它热启动。

**看什么。**

- `communities_rebuilt` 事件带 `partition_mode`（`warm` / `cold` / `cold_fallback`）、
  `partition_cold_reason`（`no_published_partition`、`partition_version_changed`、
  `previous_partition_unusable`、`non_default_level`、`igraph_unavailable`；热启动为 null）、
  `board_keys_carried` / `_minted` / `_rehashed`、`previous_boards` 与 `unstable_components`。图谱分析账本
  在 `community_edges` 那一行的 payload 里以 `partition` 键存同一份统计；只补账本的那一趟没有划分，
  什么都不写。
- `community_partition_unstable`：某个连通分量跑满 64 轮仍未到不动点。划分照样发布、照样确定；
  反复出现值得报告。
- `community_partition_previous_unusable`：已发布的那一代不是一份合法划分；`reason` 为
  `canonical_in_two_boards`（一个 canonical 落在两个板块里）或 `board_without_key`（板块没有
  `board_key`）。重建没有失败，改为冷启动。
- `community_partition_version_held`（reason `version_changed_during_build`）：一次重建发布板块时，
  版本在它构建期间被改过（`--cold-partition` 请求）；请求保留，下一次重建冷启动。
- 哪些库有已发布的板块、且下一次真正重建时会冷启动（两个后端同一条 SQL）——v102 / 0083 之后的
  一次性重新划分、还没被消费的 `--cold-partition` 请求，以及 networkx 回退
  （`community_partition_mode = 'cold_fallback'`）。板块仍在第 0 代的库（批 3 代际化之前建的）包括
  在内；删过知识图谱、重新发布过索引流水线的库没有板块，不在其中。`merge_dbs` 导入的库仍带着概念簇
  时会在列（导入给它补了一条干净的状态行，划分版本为 0）；不带概念簇的没有 state 行，这条查询也看不到：它下一次
  重建因为没有可比的版本而冷启动。

```sql
SELECT u.notebook_id, u.community_partition_mode FROM unified_kg_state u
WHERE u.community_partition_version = 0
  AND EXISTS (SELECT 1 FROM communities c WHERE c.notebook_id = u.notebook_id
              AND c.level = 0 AND c.generation = u.community_generation);
```

## 换描述模型或提示词后重写概念描述

**何时用。** 换了 `kg_concept_description` 工作负载绑定的模型，或改了描述提示词
（`backend/app/services/prompts.py` 的 `concept_description_prompt`）之后。概念描述按
「概念名 + 去重排序后的前 8 条引文」的签名复用，签名里没有模型与提示词：之后的重建
（刷新图谱、`recluster_kg`、`batch_ingest --rebuild-only` / `--fresh`）只会重写名字或
引文变了的概念，其余一律沿用旧描述、不调模型。这是有意的（用户裁决 2026-10-28：
签名口径与自动复用保持不变），整批重写由运维用下面这条命令择时触发。

```bash
# 先看要花多少：要重写多少个概念、会调用多少次模型（不调模型、不写库）
scripts/cli.sh kg rewrite-descriptions <notebook_id> --dry-run
scripts/cli.sh kg rewrite-descriptions --all --dry-run

# 真正重写（一个库，或全部库）
scripts/cli.sh kg rewrite-descriptions <notebook_id>
scripts/cli.sh kg rewrite-descriptions --all

# 分批：本次最多调用 2000 次模型（--all 时是所有库合计，某个库中途报错时它已发出的调用也计入），其余下次续跑
scripts/cli.sh kg rewrite-descriptions --all --limit 2000
```

（等价入口：`PYTHONPATH=backend python -m app.scripts.rewrite_concept_descriptions ...`，
与在役服务同一份 `.env`。）

**它做什么。** 只处理重建描述阶段会描述的那些概念：已发布的、跨来源合并出来的多成员
概念（成员数按未弃用、非 Memory 的概念对象计，且至少有一条引文）；单成员概念不写描述，
本命令也不碰。输入的算法与重建完全相同（同一个函数），所以同一个概念算出的签名与重建
算出的一致。每个**不同**的输入调用一次模型（名字与引文都相同的两个概念共用一次），
并发取所绑定物理服务的 `max_concurrency`。写入只改 `concept_clusters` 的描述与签名两列，
走已发布代的正常写入路径：同一事务推进 `cluster_mutation_seq`（分析看板里依赖合并结果的
那几项会显示落后、下次更新分析时重算），`kg_mutation_seq` 不动（聚类输入没变，刷新图谱
照样可以跳过）；变更捕获开着时这些行变化照常进同步日志。写完之后的重建按签名复用的就是
新描述，不会再调模型，也不会被重建自己的描述 checkpoint 改回旧文本（命令发布时一并删掉
那份 checkpoint）。

**成本。** dry run 报的 `model_calls` 就是要付的模型调用次数，大库可能是十万级，按描述
模型的单价与吞吐估算时长与费用；`--limit` 用来分几次跑。暂存与续跑都按「描述模型标识 +
描述提示词指纹」记账：

- 每生成 16 条就把结果落进 `kg_rebuild_checkpoint`（阶段 `concept_desc_rewrite`），
  中断（Ctrl-C、进程被杀、`--limit` 截断）之后重跑同一条命令，已生成过的输入**不再调
  模型**，直接发布；
- 同一模型、同一提示词下已经写好的概念不再重写（dry run 里计入 `up_to_date`）；
- 再换一次模型或提示词就是新的一轮，全部重写。指纹只取模型标识（模型服务配置里的
  `model`）与提示词：只改服务地址、并发、密钥或思考模式不算换模型，不会触发重写；
- 重建期间按新模型生成出来的描述不在暂存里，本命令会再生成一次（dry run 的计数里已包含）；
- 上一次以 `done` 结束的库，只要库里什么都没变，就不再重读：那次运行把一个指纹与结果一起
  记下——库的两个变更计数、已发布代与 reset epoch、已发布代的概念簇行数——同一模型、同一
  提示词下的后续运行或 dry run 直接据此作答（该库那一行的 `plans` 为 0；一次主键点查加一次
  只走索引的计数）。推进了任何计数的写入都会让记录作废；唯一已知不推进计数的写者——KG
  抽取关闭时重新解析来源，会连同簇行一起删掉该来源的对象——会改变簇行数，同样作废。换了
  模型或提示词，永远不会用上一版写下的记录作答。

整库完成后，其它模型 / 提示词版本的暂存行与已不对应任何概念的暂存行一并删除。删除该库的
知识图谱时删掉本命令的暂存行（用户裁决 2026-10-28：它们是从那张图写出来的），重建自己的
checkpoint 行照旧保留；删除笔记本时全部删掉；重建自己的 checkpoint 清理（含 `--fresh`）
不动暂存行。

**失败与退出码。** 单条模型调用失败（异常、返回不是 JSON、描述为空）只记一条日志——
笔记本 id、这条输入的序号、签名前缀与异常类名；不记概念名（概念 id 就是归一化后的名字，
所以也不记）、提示词和回复——计入 `failed`，这一条保留原描述，其余照常写；重跑会重试失败
的那些。某个库在处理中遇到数据库异常（锁超时、语句超时、被选为死锁牺牲者、连接断开），
这个库以一行 `{"notebook_id": ..., "status": "error", "error": "<异常类名>"}` 结束，接着
处理下一个库。退出码：`0` 全部完成（或 dry run）；`1` 未完成（有失败、被 `--limit` 截断、
发布时有概念的输入已经变了、有重建在跑、或有库以 `error` 结束），重跑即可；`2` 参数错误、
笔记本不存在、`KG_CONCEPT_DESC_ENABLED=false` 或 `kg_concept_description` 未绑定模型；`3`
库不在本构建的 schema 版本（本命令从不迁移）；`130` 被中断——处理中断那一刻已经返回的
模型调用（包括还没来得及取走的）全部先暂存，然后经 `os._exit` 立即退出：不等仍在途的
调用（结果丢失，下次重新生成），也不关闭模型服务客户端，所以这些被放弃的调用的服务健康
观测也会丢失。发布阶段被 Ctrl-C 打断时，先释放认领再退出。每个库结束时打印一行 JSON 计数
（`canonicals` / `up_to_date` / `to_rewrite` / `model_calls` / `generated` / `failed` /
`remaining` / `rewritten` / `moved` / `plans`），并写一条 `kg_concept_description_rewrite`
事件；最后的汇总行另列 `incomplete_notebooks` 与 `errors`。

**可以不停服。** 本命令以 schema guest 打开库（不迁移、不 seed），不要也不接受
`--confirm-service-stopped`：

- 规划与生成阶段只读已发布的数据、只写自己的暂存行，不持任何锁，可以跑几个小时；
- 发布阶段按库持一次派生代认领（与刷新图谱、`recluster_kg` 的跨进程单飞同一把）。每页
  一个短事务、至多 2000 行概念簇（按规划时的行数切）：持概念簇写锁，复核已发布代与
  `kg_reset_epoch` 没变，续租认领，重新读这一页概念的行（PostgreSQL 上
  `FOR UPDATE ... SKIP LOCKED`，不等任何别人持有的行），**只有持有这个概念的全部行、且
  输入仍与生成时一致**才写——期间有新成员并入（在线融合）、来源被删、Knowhow 重投影改了
  成员、或恰有一行被别的事务持有的概念一律跳过，计入 `moved`，重跑时补上；
- 行数超过 2000 的概念（枢纽概念）不持任何锁先核对，再按每批 2000 行分批写，每批一个短
  事务，只有库的变更计数恰好等于核对时的值加上已写批次的推进时才写；其间库有任何写入，
  这个枢纽概念就此停下（`moved`），在下次运行之前它的行可能新旧两种描述并存，两者都是
  这个概念的描述；
- 每个改了行的页或批次各推进一次 `cluster_mutation_seq`，在它自己的提交里（已发布代写入
  的规则）。所以大库会在一两分钟内推进约「行数 ÷ 2000」次。以它为键的 KG 缓存在每次推进
  之后的第一次读时重建，所以在线一直有人检索这个库时，一次发布期间大库的这些缓存（PPR 图、
  簇映射等）最多会重建「行数 ÷ 2000」次——大库请在低峰运行。分析看板里依赖合并结果的几项
  会显示落后这么多代，直到下一次「更新分析」；
- 发布时有重建在跑，本库报 `busy`、什么都不写（生成结果已暂存，稍后重跑只发布、不再调
  模型）；规划之后有重建发布了新的一代，本库自动按新一代重新规划再发布（最多 3 次）；
- 发布期间（每库通常几秒到一两分钟）在线点「刷新图谱」会和遇到另一次重建一样得到「正在
  进行」的提示。发布期间命令被 `kill -9`（或机器故障）时认领不会释放：这个库的重建会一直
  得到「正在进行」，直到认领的 TTL（`KG_DERIVED_BUILD_TTL_SECONDS`，默认 4 小时）到期或
  服务重启（启动恢复会清掉它）。Ctrl-C 会正常释放；
- 命令进程与服务进程各有自己的模型调度器，两边的并发不合并计算：在线跑的时候，模型
  服务承受的是服务自身的负载加上本命令的 `max_concurrency`，高峰期跑请先确认服务的余量，
  或用 `--limit` 分到低峰。

## Agent token 权限五档

升级到 **PostgreSQL 0069 / SQLite v89** 时，每个 Agent token（含已撤销的）的权限改写为五档
（`read` / `ask` / `contribute` / `manage` / `delete`），规则是「持有该档主权限就给整档」（完整规则见
[Memory 与 Agent MCP](./product-and-api_zh.md#memory-与-agent-mcp)）；同时新增可空的 `token_plain` 列，
存量为 NULL（旧 token 不可再复制）。一个事务，不调用模型，成本与 token 行数成正比。

**迁移日志**（只有计数）：SQLite 写进应用日志（`silicon_notebook.sqlite.maintenance`）
`agent-token-tiers migration: tokens=… rewritten=… emptied=…`；PostgreSQL 写进服务器日志（`RAISE LOG`）
`agent-token-tiers migration: tokens=… emptied=…`。`emptied` 是**未撤销**且换算后一档都没有的 token 数——
它们原来只持有次要权限（例如只有 `agent_profile:read`），升级后所有数据工具都会报缺档。

**升级后核对。** PostgreSQL 上：

```sql
SELECT count(*) FROM agent_access_tokens
WHERE scopes_json = '[]'::jsonb AND revoked_at IS NULL;
```

SQLite 上把条件换成 `scopes_json = '[]'`。结果不为 0 时，这些 token 的主人需要在 **Agent 接入**页（`/agents`）
对它们点 **修改权限**、重新勾选所需的档位（或撤销后重新签发）；在此之前这些 token 什么也做不了。

## 可观测性 / 日志

后端通过统一的 `EventLogger`（`app/core/event_logging.py`）输出结构化日志：每条事件一行 JSONL 写入 `.local/logs/`，并附控制台简要行。写日志是 best-effort，绝不影响它所观测的请求或管线；未配置模型时 LLM 通道为 no-op。

- `requests.jsonl` — 每个 HTTP 请求（方法、路径、状态码、耗时、`request_id`）。超过 `SLOW_REQUEST_MS`（默认 3000ms）标 `SLOW`；响应头带 `X-Request-Id` 关联前后端。路径里带内容或凭据的段，在这里和 Uvicorn 访问日志里都记成占位符：图谱分析问题的主键（`…/kg-analysis/findings/{rule}/{subject_key}/dismissal`）、邀请与公开分享口令（`{token}`）、自定义对象类型名（`{object_type}`），以及按合并后知识对象的 canonical id 读概念详情、邻居、对象上下文时的那一段（`…/concepts/{canonical_id}/detail`、`…/objects/{canonical_id}/neighbors|context`：canonical id 是类型前缀加成员归一后的名字；`ko-` 开头的对象 id 不是内容，照常记）；实际请求不变（`backend/app/core/log_paths.py`；浏览器调试日志同一规则，见 `frontend/features/kg-maintenance/kg-api.ts`）。
- `events.jsonl` — 异步来源管线：各阶段（`parse` / `embed` / `extract`）耗时与每次状态机跃迁。卡住时能看到当前阶段及已运行时长；失败记录真实异常（以及来源的 `error_message`）。KG 抽取丢了窗口时另按来源发一条 `kg_window_failures` 事件（`failed` / `total`，以及 `reasons`：按稳定原因码计数，如 `provider_unavailable`、`malformed_response:invalid_json`，绝不带回复正文）。来源页那句「部分内容未完成分析（N/T 段失败）」刻意不写原因——逐窗口异常为了隔离被吞掉，原因只记在这条事件里。
- `default_ceiling_library_skipped`（字段 `notebook_id`、`reason` ∈ `timeout|saturated|queue_deadline|unavailable`）：提问开始时，挂载参考库的可见来源清单在 5 秒内（全部挂载库合计 10 秒）读不出，该库不参与本次提问；不会在没有天花板的情况下检索它。同一次跳过也记在本次运行的 scope 上（`current_skipped_mounted_libraries()`，只有库 id 与原因码），供答案的结果提示使用：浏览器与 MCP 的回答都会注明这个库（`skipped_libraries`）。每个问答入口与每个报告阶段开始时都会读取这份天花板——没有挂载库的笔记本一次提问三次读取（个人记忆通道关闭时四次），每个挂载库再加一次——运行中的每次漂移检查是一次单行指纹读取。4.9 万来源、机器负载 7–8 实测：MCP 或 API 提问里每次 SQLite 9–23 ms、PostgreSQL 5–13 ms（chunk 提问检查 3 次，带重排 6 次，reasoning 提问 7–10 次）；深度报告阶段内每次 SQLite 11–16 ms、PostgreSQL 6–10 ms（一份 6 节报告规划时检查 3 次、生成时 31 次）。报告各章节在同一进程里并发，其他章节做计算时检查要等 Python 解释器锁（GIL），会更慢——负载 20–36 时实测 SQLite 最多约 130 ms、PostgreSQL 约 50 ms。全选、未漂移、库里没有其他成员个人记忆的运行不绑定来源清单，词法 lane 的路由检查因此跳过；剩下的检查守的是全图、PPR、关系与精确查找通道。
- `ask_report_followup`（字段 `notebook_id`、`receipt_status` ∈ `read|skipped`、`reason_code`、`references`、`restored`、`gone`、`over_budget`、`sections_total`、`sections_read`、`summary_truncated`）：挂了深度报告的每一轮问答（含仅检索输出）在保存时按最终回执记一条，只有计数与原因码，不含报告题目、正文或问题。字段叫 `receipt_status` 而不是 `status`，因为事件日志把 `status` 读作严重程度。`ask_report_followup_failed`（`notebook_id`、`error_type`、`status="failed"`）：读报告行、引用归属、参与集或复原时出错，这一轮按「不读报告」继续（回执 `read_failed`），只记异常类名。产品行为见[就深度报告追问](./product-and-api_zh.md#就深度报告追问关联报告)。
- `llm.jsonl` — 每次大模型调用：chat（prompt/响应/token/耗时，按 `LLM_LOG_MAX_CHARS` 截断）、embedding（仅摘要，不存原始向量）、以及 deterministic fallback 容易让人忽略的错误。

Schema 协商中的传输层 `StructuredModelResponseError` 可能已被共享业务 JSON 边界恢复。
判断是否丢失回复前，用安全 `support_id` 对照 `model_json_repair`（`status: "fallback"`、
`reason: "schema_mismatch"`）及调度调用的最终结果。连续不合规会记
`model_json_schema_capability`（`status: "unsupported"`、`reason: "schema_not_enforced"`、
生成的 `schema_name`）；仅该格式在当前模型身份下保持普通 JSON，不再探测。阈值与生命周期见
[模型 JSON 恢复](./product-and-api_zh.md#模型-json-恢复与流保活)。这些事件不含回复或提示词正文。

浏览器 DevTools console 会镜像请求为 `[api] 方法 /路径 -> 状态 N毫秒 (request_id)`——查询串只记键、值记成 `*`，上面那些带内容的路径段同样记成占位符（请求的 `logPath`，见 `frontend/app/api-client.ts`）；轮询期间 UI 显示当前阶段/已用时长，失败时点名是哪个来源。来源的 `error_message` 由后端写成 Python 异常字符串，因此进 console 而不上屏。

错误信息按受众分流。用户看到的一律是中文：前端把 HTTP 状态码映射成人话（「没有权限进行这个操作」「没找到，可能已被删除」），裸状态码和后端异常原文都不会出现在界面上。**除非后端明确声明「这句是写给用户的」，否则一概不原样展示**——API 会给这类响应打上 `X-User-Message` 头，只有它们才透传（如「用户名已被占用」，比泛化文案更具体）。其余一律泛化，**包括恰好是中文的后端文本**：像「解析失败：不支持的文件类型」这种串，同样可能是一条原始异常，光看内容分不出来。5xx 无论有没有标记都泛化，避免内部错误外泄。压根没产生 HTTP 响应的失败（断连、后端没起来、藏在流式事件、后台任务记录、失败的报告、来源解析失败里的错误串）走同一条规则，不会把原文直接印出来。

开发者与 MCP agent 看到的东西不变：后端 `detail` 在 API 响应和日志里保持原样，而完整诊断——状态码、状态文本、原始响应正文、以及能和 `requests.jsonl` 对上的 `X-Request-Id`——在每次请求失败时写进 DevTools console；凡是被界面换成泛化文案的错误，其原文也一并进 console。所以「它说我没权限」这类问题靠 console 里的 request id 定位，而不是猜是哪道校验拒的。

### 生产事故即时采集

在 Ubuntu 24.04 上通过 `npm run start` 启动的部署中，SSH 到主机，在**卡顿仍在发生时**
从仓库根执行主命令：

```bash
ssh <production-host>
cd <silicon-notebook-repository>
python3 scripts/diag.py incident
```

正常的单 Uvicorn worker 会自动发现。若报告显示进程发现为 missing、ambiguous 或
incomplete，请从服务管理器或主机监听信息取得**仍在运行**的后端 PID，然后重试；不要重启：

```bash
python3 scripts/diag.py incident --pid <backend-pid>
```

默认结果是一段可整体复制、最多 **32 KiB** 的 UTF-8 文本。所有采集共享一个最长 10 秒
的总截止时间；进程采样、两次线程栈、loopback 健康探测、有界历史日志读取，以及自身最多
一秒的 DB 探测都消耗同一个时间预算。后端把 `SIGUSR1` 注册为**不终止进程**的全 Python
线程 faulthandler dump；它只采线程栈，不采任何局部变量值，成功采集后后端继续存活。

运行态心跳每两秒原子写入 `.local/diagnostics/runtime.json`；超过六秒即判 stale，活跃工作
字段不会参与高置信结论。线程栈采集使用 `.local/diagnostics/incident.lock`，追加到
`.local/diagnostics/thread-dumps.log`；一次成功采集后 dump 文件保持在 8 MiB 内。只读 DB
分析使用 `.local/diagnostics/db-snapshots/` 下的有界临时快照。采集器只允许创建、替换或
截断这些诊断工件。运行时只接受当前用户控制的 `0700` diagnostics 目录，以及同一用户拥有、
单硬链接、普通文件类型的 `0600` heartbeat/dump 文件；已有路径不安全或目录路径被替换时，
诊断降级且不会跟随链接或截断敌对目标。

`.local/diagnostics/` 是 `DIAGNOSTICS_DIR` 的默认值（相对路径锚定仓库根）。部署设置该项后，
后端把 `runtime.json`、`incident.lock`、`thread-dumps.log` 放在那里。配置的目录要么尚不存在
（后端会按 `0700` 自建），要么已是服务用户所有的 `0700` 真实目录（不能是符号链接）；其它情况（例如先用 `mkdir -p`
建成 `0755`）会让运行态静默跳过 `runtime.json`，`incident` 随后只报 runtime 不可用。
`incident` 按以下顺序确定目录：显式的 `--diagnostics-dir <path>`；其次是已配置的
`DIAGNOSTICS_DIR`，按服务同样的口径解析（先进程环境变量，再 env 文件：
`SILICON_NOTEBOOK_ENV_FILE` 或 `.env`）；最后才是 `<--local>/diagnostics`。`--local` 从不改变
后端写到哪里，所以配置了 `DIAGNOSTICS_DIR` 时它也不会改变 `incident` 读的目录。DB 快照
workspace 仍位于被分析的 SQLite 文件（`<local>/silicon_notebook.db`）旁边的
`diagnostics/db-snapshots/`。后端测试进程会把 `DIAGNOSTICS_DIR` 指向本进程的临时目录，测试
不会写 checkout 里的这份。

按以下顺序解释输出：

- `Confidence-ranked diagnoses` 最多列三个确定性规则生成的假设。`high` / `medium` / `low`
  表示证据强度，不等于确定性；单个弱信号不会被宣称为根因。
- `Observations`、`Relevant stacks`、`Database and host signals`、`Log metadata` 给出排序所用
  的元数据证据链；`Safe next commands/actions` 只建议下一步检查，不执行修复。
- `Missing/degraded evidence` 是正式结果而非被隐藏的错误。snapshot stale 通常说明采集太晚；
  PID 缺失或歧义时用上面的 `--pid` 重试。DB busy/locked、权限不足、deadline、损坏或 malformed
  日志、信号路径不可用、进程/文件发生竞态时，对应证据会被排除，其余采集继续。
- 空闲部署可能正确报告没有多信号结论达到有效置信度。应在操作肉眼可见地卡住时重跑，不能用
  空闲采集臆造根因。

可复制输出绝不打印原始不透明 id：允许出现的 notebook/request/job 引用会一致地映射为假名，
其它原始 id 直接省略。它也绝不打印用户控制的原始文件名、request body、来源正文、Ask 问题/回答、prompt 或模型消息、Memory/Knowhow 内容、SQL
文本或参数、authorization header、cookie、token、secret、原始命令行或局部变量。即使输出已
脱敏，分享给可信团队之外的人之前仍必须人工复核。

`incident` 不需要 root 或第三方 Python 包，不 import `app`，也不会重启或终止进程。七个诊断
命令对应用数据都只读：不执行 delete/其它业务写入，不做 SQLite checkpoint/vacuum/analyze/reindex，
不跑 migration，也不自动修复。`incident` 仅可按上述约束维护诊断目录（默认
`.local/diagnostics/`）下的有界工件。

### 七命令诊断速查

新增 notebook API 路径时，在 `backend/app/core/diagnostics_runtime.py` 登记精确安全路径形状。
未登记的深层路径只能降级为 `/api/notebooks/{id}/{redacted}`，不得为保留路径而放宽到回显原始 id。

`scripts/diag.py` 只提供以下七个命令：

| 命令 | 用途 | 运行边界 |
| --- | --- | --- |
| `python3 scripts/diag.py incident` | 首选的线上即时有界采集；自动发现不能唯一选中 worker 时加 `--pid <backend-pid>`。 | Ubuntu/Linux 活体进程证据；纯 stdlib，不 import app。 |
| `python3 scripts/diag.py slow --since 24 --deep` | 从历史日志、DB 聚合与 scale-index manifest 分析慢路径；`--deep` 会增加可能耗时数分钟的只读 DB 检查。裸跑 `python3 scripts/diag.py` 仍等于 `slow`。 | 离线、纯 stdlib，不 import app。 |
| `python3 scripts/diag.py latency --last 500` | 从 `ask_stage` 事件统计各 Ask 阶段 P50/P95/max。 | 离线、纯 stdlib，不 import app。 |
| `python3 scripts/diag.py locks --top 20` | 从 `db_write_lock_slow` / `db_write_lock_stats` 事件按调用点聚合 SQLite 写锁争用。 | 离线、纯 stdlib，不 import app。 |
| `python3 scripts/diag.py open --local .local` | 分析打开笔记本的查询/端点耗时、缓存冷成本与 mutation-sequence churn。 | 离线、纯 stdlib，不 import app。 |
| `python3 scripts/diag.py db --db .local/silicon_notebook.db` | 有界、源端无副作用地采集 SQLite/WAL/表/FK 索引/query plan 证据。 | 离线、纯 stdlib，不 import app。 |
| `python3 scripts/diag.py base-recall [active_notebook_id] --db .local/silicon_notebook.db` | 仅用元数据诊断挂载 base 的可用性与最近报告的 tier 引用计数。 | 有界、源端无副作用的 SQLite 快照；纯 stdlib、不 import app；不执行检索、不回显查询/正文、不构造 repository、不迁移、不用 SQLite 打开源库。 |

`base-recall` 与 `db` 共用 `O_NOATIME` pin、非阻塞锁、文件身份复核的 DB/WAL 拷贝，只在自己
拥有的快照上执行固定聚合投影。安全边界不可用时只输出 category-only 降级信息，绝不回退为活体
SQLite 连接。单段 UTF-8 报告最多 32 KiB，只含计数、固定状态标签和本次报告内假名；不包含原始
notebook/user/report/object/chunk id、标题、问题、正文、文件名、路径、异常、凭据或 secret。

历史读取器会覆盖、去重并限制 `requests`、`events`、`llm` 三通道的全部支持布局：legacy
`<channel>.jsonl`、daily `<channel>-YYYY-MM-DD.jsonl`、daily gzip
`<channel>-YYYY-MM-DD.jsonl.gz`，以及下一层 per-user 日志目录。malformed 行和字节/时间窗口截断
会作为 degraded metadata 报告。既有独立引擎脚本继续可用于存量运维笔记与 cron；新操作优先走
这个七命令统一入口。

`python3 scripts/diag.py locks [--log PATH] [--top N]` —— 从 `events.jsonl` 按调用点聚合
SQLite 写锁争用。`wait` 是写者排队等锁的时长（用户感知为「页面卡住」），`hold` 是持锁时长
（谁害的）。按 `hold_max` 降序，最该改的排最前。输出两张表：超阈值违规
（`db_write_lock_slow`，按 site 限流，只见「尾巴」）与周期性全量快照
（`db_write_lock_stats`，不做阈值过滤，但只是某一时刻的累计快照）——某个调用点即使从未
超阈值也可能很忙，这种情况只有第二张表能看见。采集阈值由 `DB_WRITE_LOCK_WARN_MS` 控制
（默认 200）。

**日志可视化页面 — `/dev/logs`。** 针对上述 JSONL 通道的只读 debug 页面（v1 聚焦 LLM 通道）。左侧列表可按 kind / status / model 过滤并全文搜索；详情区完整展示发给 LLM 的内容（`system` / `user` 消息与 `schema_hint`）以及模型回复、token 用量、耗时。由门控的后端接口 `/api/debug/logs/...` 提供，需显式设置 `DEBUG_LOGS_ENABLED=true` 才会开启（默认关闭——完整 LLM 记录可能包含私有来源材料）。

## SQLite → PostgreSQL 正向影子同步

已交付的影子链路可以在不改变 active application backend 的情况下持续把 SQLite 复制到
PostgreSQL。它是单向复制，不是应用 dual-write，也不是 cutover：整个过程必须让
`DATABASE_URL` 保持指向 SQLite。`SHADOW_DATABASE_URL` 只标识 PostgreSQL 目标，单独设置
不会启动任何任务。只改 `DATABASE_URL` 不会复制、迁移或同步既有数据。

### 准备与启动

启动前必须对 SQLite 数据库**及 storage 目录**和 PostgreSQL 目标做当前备份与恢复演练，记录
证据 ID，并确认目标可用空间。目标应为专用的 PostgreSQL 16 UTF-8 数据库，且
`pg_trgm` 位于 `public`；禁止应用或其他迁移 run 写入。请在仓库根目录、owner-only shell
中执行，并把 JSON/token 输出视为私密数据。

```bash
export DATABASE_URL=sqlite:////srv/silicon-notebook/silicon_notebook.db
export SHADOW_DATABASE_URL=postgresql://shadow_user:secret@pg:5432/silicon_notebook_shadow
export SILICON_NOTEBOOK_STORAGE_DIR=/srv/silicon-notebook/storage
export RUN_ID=shadow-20260725
export WORK_DIR=/srv/silicon-notebook/shadow/$RUN_ID

umask 077
mkdir -p "$WORK_DIR"
chmod 700 "$WORK_DIR"

PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py preflight \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --json \
  --disk-evidence-id capacity-20260725 --available-target-bytes 500000000000 \
  --backup-evidence-id restore-test-20260725 \
  --confirm-source-backup --confirm-target-restore >"$WORK_DIR/preflight-output.json"

CONFIRMATION_TOKEN="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["confirmation_token"])' \
  "$WORK_DIR/preflight-output.json")"
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py start-forward \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" \
  --confirmation-token "$CONFIRMATION_TOKEN"

scripts/shadow.sh start "$RUN_ID" "$WORK_DIR"
```

`preflight` 为只读操作，把 run 绑定到两端 live database identity、schema pair、容量证据和
备份/恢复确认；在同一私有工作目录重跑时会重新验证绑定并签发新 confirmation token。
`start-forward` 可续跑：它安装 run-scoped SQLite capture 与逻辑键 guard，执行正式
PostgreSQL migration/control 初始化，创建原子 SQLite snapshot，复制 60 表 baseline、发布
H0，并写入有效期一小时的 worker 启动 token。若一小时后需要重启 worker，先重跑
`preflight`，再幂等重跑 `start-forward` 以刷新 token。

### 监控与校验

```bash
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py status \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --json

# 较晚执行校验前，先用 preflight 重新签发 confirmation token。
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py verify \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --level structural \
  --confirmation-token "$CONFIRMATION_TOKEN" --json
PYTHONPATH=backend python scripts/shadow_sqlite_to_postgres.py verify \
  --run-id "$RUN_ID" --work-dir "$WORK_DIR" --level full \
  --confirmation-token "$CONFIRMATION_TOKEN" --json
```

健康状态要求 `worker_live=true`、`poison_count=0`，且 checkpoint 持续追上
`source_high_water`。在把影子库认定为可供后续、另行评审的切换阶段使用前，应观察零 lag
至少 60 秒，并保留两次连续 `full/complete`、coverage 100% 的校验报告。这些只是证据；
当前版本没有 cutover 命令，也不授权修改 `DATABASE_URL`。

worker 是单消费者、前台进程。`scripts/shadow.sh` 提供本机 PID identity 校验的 supervisor；
生产环境也可交给 systemd 或容器生命周期管理，但同一 run/direction 必须恰好一个 worker，
停止时发送 SIGTERM。SIGTERM/SIGINT 会完成当前原子批次，并尽量释放精确的数据库时钟 lease；
目标不可用时只留下短时自动过期 lease。

```bash
scripts/shadow.sh status "$RUN_ID" "$WORK_DIR"
scripts/shadow.sh stop "$RUN_ID" "$WORK_DIR"
scripts/shadow.sh restart "$RUN_ID" "$WORK_DIR"
```

最小 systemd unit 仍运行同一个前台命令。environment file 与工作目录应由
`silicon-notebook` 用户拥有，权限分别为 `0600`/`0700`。由于 worker 启动 token 会过期，
请使用 `Restart=no`：进程退出后先检查 `status`，重跑 `preflight` 与幂等的
`start-forward` 刷新 token，再启动 unit。

```ini
[Unit]
Description=silicon-notebook SQLite to PostgreSQL shadow worker
After=network-online.target

[Service]
Type=simple
User=silicon-notebook
WorkingDirectory=/opt/silicon-notebook
EnvironmentFile=/etc/silicon-notebook/shadow.env
UMask=0077
ExecStart=/opt/silicon-notebook/.venv/bin/python scripts/shadow_sqlite_to_postgres.py worker --run-id shadow-20260725 --direction forward --work-dir /srv/silicon-notebook/shadow/shadow-20260725 --confirmation-token-file /srv/silicon-notebook/shadow/shadow-20260725/worker.confirmation
KillSignal=SIGTERM
TimeoutStopSec=120
Restart=no
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

### 故障、保留与回退边界

- 连接、serialization、deadlock、lock、statement-timeout 等瞬态失败会对整个目标事务做有界
  重试；checkpoint 只与对应业务行同事务推进。
- 确定性的 identity/schema/continuity/conversion/constraint 失败会写入一条脱敏 poison 并停止
  推进。不得删除或跳过事件。停止 worker，保留两端数据库和 `$WORK_DIR`，诊断漂移，并以新
  的受评审恢复流程/run 处理，不得手改 control 表。
- `users` 表 `lower(username)` 表达式唯一索引上的冲突不可 park，同样会使影子停跑；它来自源库
  里仅大小写不同的用户名互相改名形成的循环。先在源库消除这个改名循环，再以新的受评审 run
  重启复制。
- retention 由 worker 尽力执行：只删除已经 FULL 验证的旧前缀，同时保护 active verifier
  barrier、replay checkpoint、poison 位置，以及至少 7 天/100,000 条 tail。首次 FULL 成功前
  不清 change log。retention 失败只会多保留数据，不会停止复制。
- 影子期间持续备份 SQLite 与 storage。PostgreSQL 只有数据库行，不包含上传/索引文件的第二份
  副本；未来 cutover 主机必须能在配置路径访问经过验证的 storage tree。
- 停止影子 worker 不影响 active SQLite 应用。系统没有 PostgreSQL→SQLite 复制。不得把业务
  流量指向影子库，也不得通过切换 `DATABASE_URL` 走捷径恢复；保留证据并评审故障后，才能
  丢弃/恢复 PostgreSQL 影子或开启新 run。

SQLite-active 影子期间，`scripts/batch_ingest.py` 必须继续指向 active SQLite，绝不能对 shadow target 执行。正式切换完成后，它可以在下文“离线批量摄取”所述的停服确认与 advisory lock 边界内操作 active PostgreSQL。

Authority 交换和 PostgreSQL→SQLite 回滚机制属于单独的
[正式 cutover/rollback 计划](./superpowers/plans/2026-07-22-postgresql-cutover-and-rollback.md)；
正向 shadow 阶段不得执行该未来计划。

## SQLite → PostgreSQL 停写快照迁移与切换

停写 importer 与正向影子同步彼此独立。它使用 `scripts/migrate_sqlite_to_postgres.py`，必须使用
另一个 PostgreSQL 目标库，绝不能指向任何 shadow run 已占用的数据库。

运行时只有一个 active database，应用不做 dual-write。仓库内 importer 只提供单向
SQLite→PostgreSQL 快照迁移；只改 `DATABASE_URL` 只会打开另一份数据存储。它不迁 MySQL、
不持续捕获后续写入、不回放 PostgreSQL→SQLite，也不复制 source/upload/asset 文件。

本节是「为什么这么设计、拒绝做什么」的真源。要按步骤执行（分阶段、每步判据、必须由人
拍板的节点、以及那些本就应该失败的失败），走
[docs/postgres-migration-runbook.md](postgres-migration-runbook.md)；两者冲突时以本节为准。

### 1. 准备空目标并预检

创建专用的 UTF-8 PostgreSQL 数据库。不要指向已有应用库：任一业务表有行都会 fail closed。
URL 通过环境变量传入，不放进命令参数：

```bash
export POSTGRES_MIGRATION_URL='postgresql://USER:PASSWORD@HOST:5432/EMPTY_DB'

python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/to/.local/silicon_notebook.db
```

默认只做只读 preflight：检查 SQLite 身份/schema 与 PostgreSQL UTF-8、current schema、空库和
migration ledger，然后退出；不会创建快照或写目标。目标用户还必须能在 `public` 安装/使用 `pg_trgm`。

工作目录要按**源库大小的两倍**准备，不是一倍；演练与正式切换共用同一目录时要三倍。密封快照在
整个导入期间常驻；源库 schema 落后于代码时还会另拷一份完整升级工作副本；而激活阶段会**无条件**
再生成一份完整快照作为停写锚点，它先完整写成临时文件、**之后**才按 hash 与密封快照判重，所以
即使内容完全相同，峰值也确实是两份。演练是在 SQLite 仍在线时做的，到正式窗口时源库通常已经变了，
两次的密封快照 hash 不同、文件名不同，会同时留在盘上。500GB 的源库因此是：正式窗口用独立目录
需要 1TB，与演练共用需要 1.5TB；建议演练用单独目录，并在窗口开始前确认它已归档或删除。
按 1× 准备会在成功导入数小时之后、激活那一步失败。目标库要分开估：PostgreSQL 的数据加索引通常大于 SQLite 文件，重建索引还需
额外临时空间，应采用演练实测值（`SELECT pg_size_pretty(pg_database_size(current_database()));`），
不要用 SQLite 文件大小推。

### 2. SQLite 在线时先做演练

```bash
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/to/.local/silicon_notebook.db \
  --work-dir /protected/path/postgres-migration \
  --apply
```

工具使用 SQLite backup API，能包含已提交 WAL，不会错误地裸复制 live `.db`。它只升级私有
快照副本，按 FK 顺序和有界 batch 流式 COPY，保留历史 ordinal，把旧 JSON 向量转换为
float32 `bytea`；PostgreSQL 无法表示的 NUL codepoint 会规整为字面文本 `\\u0000`(单向规整——PostgreSQL 文本/JSON 无法存 NUL)。随后
逐表做内容 checksum，并把每张已校验的表连同一条 per-table checkpoint 一起提交。run 头绑定
sealed snapshot hash，使中断的导入能从最后完成的表续跑，而不是整体重来；finalize（ordinal
reseed、重建索引、`ANALYZE`）是幂等的。这里**刻意用整体单事务原子性换取可续跑**——最终激活阶段
会在任何切换前重算每张表的 checksum。无凭据 receipt 记录每表数量/checksum、全部 NUL
normalization 与所用调优。退役 SQLite 表为空时只记录不复制；只要其中一张非空就拒绝迁移，
绝不静默丢历史数据。

SQLite-only 的 `shadow_capture_control` 与 `shadow_change_log` 是运维状态而非业务数据：即使旧
shadow run 留有行，停写 importer 也会明确排除它们，并把这一受审排除写入 receipt；退役用户
数据表必须为空的规则不因此放宽。

若导入中途停止（崩溃、远程连接断开、机器重启），重跑同一条命令即可:copier 会复用绑定到同一停写
源的 checkpoint，跳过已提交的表继续。要避免每次重试都重新快照数 GB 源库，显式传入本工具生成的
sealed snapshot：

```bash
python scripts/migrate_sqlite_to_postgres.py \
  --source /absolute/path/to/.local/silicon_notebook.db \
  --work-dir /protected/path/postgres-migration \
  --snapshot /protected/path/postgres-migration/sqlite-vNN-HASH.snapshot.db \
  --apply
```

工具会重新验证目录、文件名、SHA-256 前缀、`quick_check`、schema 版本以及不存在 WAL/SHM；
快照 hash 必须与已记录的 run 一致;快照记录的**源身份**也必须与所选 `--source` 一致——复用一个
从**别的库**封出的快照(或缺少源身份记录的快照)会 fail closed,而不会把错的数据导进去。不要
因为旧演练成功就拿其 `--snapshot` 做正式切换:快照之后的 SQLite commit 不在里面。

### 2a. 大库的调优与前置条件

源库很大时，吞吐与可靠性由几个杠杆主导：

- **把 CLI 跑在 PostgreSQL 本机（或同一高速网络内）。** 每次 COPY 与读回校验都过连接；远程链路
  会把整份数据来回搬两遍。
- **抬高建索引预算。** 在已装满的大表上重建索引是 finalize 最慢的一步。传
  `--maintenance-work-mem 2GB`（或在主机内存允许下更大）和 `--max-parallel-index-workers N`；
  二者都是会话级、只影响本次导入。
- **会话级批量装载设置。** 导入用一条独占连接跑，带 `synchronous_commit=off`、
  `statement_timeout=0`、`idle_in_transaction_session_timeout=0`（可用 `--keep-synchronous-commit`
  关掉第一项）。确认服务端没有会掐断数小时长拷贝的全局 `statement_timeout`/
  `idle_in_transaction_session_timeout`，长连接有 TCP keepalive，`pg_wal` 有空间——大库装载在
  checkpoint 回收 WAL 前会累积大量 WAL。
- **先量后切。** 正式切换前，在目标主机上用生产数据的副本实跑一次 `--apply` 量真实吞吐。逐表进度
  行（`COPY i/N`、`VERIFY i/N`、`INDEX i/N`）能看出时间花在哪，续跑对复用的表会打
  `SKIP i/N ...（checkpointed）`。
- **`--batch-rows`** 界定 SQLite 取数 / COPY 的批大小（默认 1000）；窄表可调大，超宽行压内存则调小。
- **`--source-timezone`** 指定把旧的 *naive* SQLite 时间戳按哪个时区解读再转 UTC。默认取导入
  主机的本地时区——只有当导入运行在与 SQLite 部署同时区的主机上才正确。若把导入跑在不同时区
  的 PostgreSQL 主机上,必须显式给出 SQLite 主机的 IANA 时区(如 `--source-timezone
  Asia/Shanghai`),否则每个 naive 时间都会平移一个偏移量。所用时区会记入 receipt。
- **正式激活要以部署 env 文件的属主(或 root)身份运行。** 激活把凭据 `.env` 写成 `0600`;当它以
  与后端服务账号**不同**的用户运行时,会把文件属主恢复为原属主以保证服务仍能读取,若没有权限则
  fail-closed,而不是切换后把服务锁在门外。

### 3. 正式从 SQLite 切到 PostgreSQL

1. 公告维护窗口。停止所有 API、后台 worker、会写数据的 MCP 客户端、batch/maintenance 和
   scheduler；等进行中写入结束后停止后端。
2. 创建一个**新的空最终 PostgreSQL 数据库**。演练目标保存的是旧时间点，会被工具主动拒绝。
   同时按部署策略完成 SQLite、PostgreSQL 常规备份与恢复演练。
3. 对已停止的 SQLite 源重新执行 preview，然后用一个命令完成最终迁移和本地配置原子激活
   （所有路径必须是绝对路径）：

   ```bash
   python scripts/migrate_sqlite_to_postgres.py \
     --source /absolute/path/to/.local/silicon_notebook.db \
     --work-dir /protected/path/postgres-migration \
     --apply \
     --activate-env /absolute/path/to/.env \
     --source-timezone <SQLite 主机的 IANA 时区> \
     --confirm-service-stopped
   ```

   激活阶段会再次生成 SQLite 快照并重算 PostgreSQL 每张表的 checksum，全部匹配 receipt 后才
   原子替换 `.env`；不匹配时 `.env` 保持不变。大目标上可加 `--fast-activation` 只跳过这第二遍
   PostgreSQL 全表 checksum（导入时已逐表校验并落 checkpoint），而 SQLite 源重新快照（证明没有
   写入偷偷混入的切换锚点）与 schema/清单校验仍会执行。保留最终 sealed snapshot、receipt 和权限受限的
   `.env.pre-postgres-*.bak`。确认新部署仍能访问同一个 `SILICON_NOTEBOOK_STORAGE_DIR`；若换主机，
   单独复制并校验这个目录，因为 DB importer 不复制文件。已经完成迁移且 SQLite 此后一直停写时，
   可用 `--activation-receipt /absolute/path/migration-*.receipt.json` 代替 `--apply`，仍会执行相同
   的全量校验。CLI 把 PostgreSQL 写成唯一 `DATABASE_URL`，旧 SQLite URL 只保存为惰性的
   `SHADOW_DATABASE_URL`；CLI 不负责停止或启动进程。
4. 重启后端，部署仍固定 `--workers 1`。receipt 校验和启动之间不要再手工改 selector。
5. 放流量前要求 `curl -fsS http://127.0.0.1:8000/api/ready` 返回 `"ready": true`；分别用 admin
   和普通用户登录；按 receipt 核对 notebook/source 数量；检查搜索和 Ask/Knowledge/Memory/
   Knowhow/report 代表性读取与引用文件；最后做一次明确批准的 canary 写入并等其后台任务结束。
   全部通过后才恢复流量。

### 4. 安全切回 SQLite

- PostgreSQL 尚未接受任何业务写入时，可以停后端、把 `DATABASE_URL` 恢复成 SQLite、以单 worker
  启动并重复 readiness/认证/数量/读取 smoke。
- 注意这条边界的实际位置。**启动后端必然写入**，与数据内容无关：`_initialize()`
  （`postgres/bundle.py`）每次启动都用新盐重算 admin 密码哈希，并无条件 `UPDATE` 内置的
  `user-local` 行。另有两类取决于数据：`recover_interrupted_jobs()` 在 readiness 之前把遗留的
  `ask_jobs`/`merge_review_jobs`/`extraction_runs`/`kg_build_jobs` running 行、`knowhow_rows` 的
  syncing/pending、`sources` 的 extracting/queued/parsing 收敛到终态，清理已到期的
  `retained_user_activity` 行与已到期的全局问答留存轮次（`global_ask_jobs.retained_until`，连同
  因此清空的会话），并清空两张 KG scratch 表；
  `_reproject_legacy_knowhow_tables()` 在 `mark_ready()` **之后**运行，对仍带旧版固定 KO 的
  knowhow 表调度后台 cell 级重投影，**会替换 KG 对象**。所以**「可证明零写入」的回滚必须在
  第一次启动 PostgreSQL 之前决定**——不存在「已启动但没动过」的状态。bootstrap 与恢复性写入
  回滚无实质损失（SQLite 端启动做同样的事），但遗留 knowhow 重投影属于业务数据变更。
  再往后，登录成功会经 `create_session()` 写 `auth_sessions`，此后回滚丢的是会话（重新登录即可）。
- 第一次 PG 业务写入之后，直接改 URL 会丢这次及后续写入。仓库没有 reverse importer 或
  dual-write log；必须再次停写，在外部完成 PostgreSQL→SQLite 对账（包括 storage 副作用），
  验证两端后才能恢复 SQLite。若这套流程没有设计并演练，PostgreSQL 就是回滚边界。
- 开发时反复切 URL 只是选择两条彼此独立的历史，任何一边都不会自动同步。不得对 PostgreSQL
  运行 SQLite-only maintenance，也不得在应用/后台 writer 仍在线时执行直连批处理写入。

删除笔记本并写入一批新的用户活动摘要时，同一事务也会清理已经到期的旧摘要。
`expires_at` 读闸才是权威边界：即使一个长期运行的进程尚未遇到启动或下一次删除这两个
物理清理时机，行到期后也立刻不再进入管理员统计、活动流和详情；无需人工运行维护命令。

## 跨环境笔记本同步

`scripts/cli.sh sync export/import/status/capture/prune-log` 把笔记本内容（材料、向量、KG、
Knowhow、记忆）从一个部署搬到另一个部署，**单向**：源端写，目标端只对同步来的内容做交互。
它不涉及用户交互数据（问答、回答、反馈、报告、全局问答、活动留痕、许愿墙）。范围、身份
映射、目标端写入围栏与包格式见[设计文档](./incremental-sync-design.md)（§7 变更日志窗口、
§8 包格式）。

`sync export` 不需要运维显式选模式，两种包二选一：**全量**（表扫描，`from_seq=0`）或
**增量**（读该 `--target` 上次成功导出以来的 `sync_change_log` 窗口，设计文档 §7）。只有
同时满足三个条件才走增量：变更捕获开着、该 target 上一次导出留下的水位带 `captured`、
且没给 `--full`/`--notebook`；三者缺一都回退到全量。`--full` 强制全量，即使本来会走增量，
仍然正常推进水位。`--notebook`（可重复）把一次导出限定到指定笔记本，永远强制全量、且**永远
不推进水位**（即使同时给了 `--full`）——manifest 写 `base_package_id=''`、`from_seq=to_seq=0`，
该 target 在 `sync_export_state` 里的行原样不动。这不是疏漏：水位是「这个 target 已经完整
看到过多远」的承诺，若限定笔记本的导出也推进水位，日志里**没被选中的其它笔记本**在这次
导出之前发生的变更就会永久落在下一次增量窗口（`seq > W`）之外——既不在这次的子集包里，
也再不会被任何一次增量窗口捕获到。只有覆盖当前全部非镜像笔记本的导出才配推进水位（源端
`status` 如 `copying`/`deleting`/`importing` 不参与这个判断，只有 `sync_origin` 决定是否
跳过，见设计文档 §7「笔记本范围与镜像」）。
导入器同时接受全量包与增量包（设计文档 §8）；增量包必须**按链序**导入——它的
`base_package_id` 必须等于目标端对该 `source_env` 记的「链头」（同源已应用、且没有任何
更晚的 `done` 包越过它的那一个包的 `package_id`）——下面「按天导出的操作节奏」说明这在实践
中意味着什么。

```bash
# 源环境：设置一次环境标识，开启捕获，再跑第一次（全量）导出——这是之后每次增量导出的基线。
export SILICON_NOTEBOOK_SYNC_ENV=prod-shanghai
PYTHONPATH=backend python scripts/sync_notebooks.py capture enable --json
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing --json   # mode=full, captured=true

# 之后每次用同一条命令导出，自动就是增量：
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing --json   # mode=incremental

# 无论水位状态如何，强制来一次全量（比如重建基线）：
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing --full --json

# 或只导出指定笔记本（恒为全量、永远不推进水位；可重复传 --notebook）：
PYTHONPATH=backend python scripts/sync_notebooks.py export \
  --target prod-tokyo --out /srv/silicon-notebook/sync/outgoing \
  --notebook nb-aaa --notebook nb-bbb --json

# 目标环境：把包目录搬过去，先 --dry-run 再真正引入。
# （按链序导入——见下面的操作节奏说明）
# 正式导入还会顺手重建被它作废的 scale 索引；不想要就加 --rebuild-scale skip，
# 改为事后手动跑 build_scale_index.py。
PYTHONPATH=backend python scripts/sync_notebooks.py import \
  /srv/silicon-notebook/sync/incoming/sync-prod-shanghai-0-42-<id> --dry-run --json
PYTHONPATH=backend python scripts/sync_notebooks.py import \
  /srv/silicon-notebook/sync/incoming/sync-prod-shanghai-0-42-<id> \
  --create-missing-users --verify-files --json

# 任一端：查看导出水位与已引入的包。
PYTHONPATH=backend python scripts/sync_notebooks.py status --json

# 定期执行：清掉不再被任何目标环境的 captured 水位需要的日志行。
PYTHONPATH=backend python scripts/sync_notebooks.py prune-log --keep-days 30 --json
```

### 按天导出的操作节奏

1. 在源端执行一次 `sync capture enable`，在你想当作新基线的那次导出**之前**。这会清空每个
   目标环境的水位，所以每个目标的下一次导出都会被强制打回全量，不管之前跑的是什么。
2. 那次全量导出的报告 `captured=true`——它的水位背后现在有一段变更日志做后盾。
3. 之后每次导出，只要捕获保持开着、且没有什么强制走全量（`--full`、`--notebook`，或水位
   丢了 `captured`），不用加任何参数就自动是增量。
4. 把包目录搬到目标环境，跟搬全量包一样（`scp`/rsync/对象存储——用现有的传输方式）。
5. **按链序逐包导入，一次一个。** `sync import` 只在增量包的 `base_package_id` 点名目标端
   已经应用、且没有任何更晚的 `done` 包越过它的那个包（§8「链头」——`--notebook` 限定导出
   与 `captured=false` 的全量导出都不推进源端自己的水位，所以正常情况下不会被任何真实增量
   包当成 base，即便目标端这条校验本身并不单独排除它们）时才接受它。另外，只要本环境这个
   `source_env` 还有别的包处于 `failed` 或 `running`（不是这次要 `--resume` 的那一个），
   增量包会在检查 base 之前就先被拒绝——增量包只携带自己的窗口，永远不能替一个未完成的包
   把它本该应用的东西补上，所以不允许叠在它上面；先处理或 `--resume` 那个包，或者确认它已经
   死了就 `--take-over`。顺序错了或跳过了一个包，会在预检阶段就拒绝、什么都不写，错误信息会
   同时点名找到的链头和被拒包的 `base_package_id`，并给出两种出路：点名的 base 本身还是
   `failed` 或 `running`——先处理或 `--resume` 那个包；base 根本没到、被丢弃了、或已经被更晚
   的包越过——从源端重新导一次全量基线（`sync export --full`）重新起链。每天跑 `sync export`
   本身不要求把每个包一落地就立刻引入——包可以先在目标端排队——但引入顺序必须和产出顺序
   一致，中间每一个包都要先导入（或被一次新的全量基线取代），后面的包才会被接受。目标端
   `sync status` 会打印每个 `source_env` 当前的链头——通常一个，偶尔不止一个（见下面
   `status` 一节），据此判断下一个该导入哪个包。
6. 一次窗口为空的增量导出仍会产出一个包（`rows/*.jsonl`、`deletes.jsonl`、`kg_epochs.jsonl`
   都在，只是空文件），水位照样推进——报告的 `empty` 字段会说明这一点。这保证导出链不断：
   每个包的 `base_package_id` 都指向它接续的上一个包，某一天没有变化不会打断下一次导出的
   链条。
7. 增量包的引入不像全量包那样整目录交换——它按文件逐个合并，每个文件的字节先暂存到
   `storage/.sync-staging/<package_id>/<root>/<笔记本 id>/...`，再原子 `os.replace` 换到
   最终路径——**不是**在目标文件名后面加 `.sync-tmp` 后缀。`.sync-tmp` 现在只会作为**目录名**
   后缀出现在全量导入的整目录交换里（`<笔记本 id>.sync-tmp`，笔记本 id 命名空间，绝不会出现
   在 `storage/notebooks/`/`storage/assets/` 下的某个文件名上）。增量导入进行期间你可能会看到
   `storage/.sync-staging/<package_id>/` 这个目录出现又消失——这是正常现象，不用管它。如果
   导入被杀掉、它还留在那——清理规则按「谁的、完没完成」分三种：自己这次重跑同一个包，见到
   自己的残骸直接删，不发提示；目标端 `sync_imports` 已经标成 `done` 的某个包留下的残骸，删掉
   并报告（那次导入本该自己清理却没清，不正常，但现在不再是问题）；既不是本包、也不是已完成
   包的（同一目标上并发跑着别的 `source_env` 的导入是正常形态）——判断依据是这个暂存目录
   里 `.heartbeat` 文件的 mtime（复制开始前先建好、合并期间至少每分钟摸一次），不是暂存目录自己的 mtime：
   目录自己的 mtime 只在直接在它里面创建/删除条目那一刻才会动，合并真正的写入发生在更深
   一层（`<root>/<笔记本 id>/...` 下面），如果拿目录自己的 mtime 判断，一次正在老老实实写
   的导入整个跑下来都会显得像没人动过，被错判成废弃。没有 `.heartbeat` 文件的目录（比如
   这套机制上线前遗留的）退回按目录自己的创建时间判断。一小时这个阈值和**导出侧**判断自己
   staging 是否陈旧用的是同一个值。一小时内被碰过的原样不动，超过一小时没被碰过才当废弃
   删掉，两种情况都会报告。
   `storage/notebooks/`/`storage/assets/` 这两棵目录树下的任何东西，不管名字长得像不像暂存
   文件，都**不会**被当成暂存——那两棵树下全是用户内容，`sync export` 从不因为某个文件长得
   像暂存产物就跳过它（一个真实上传件名字恰好以 `.sync-tmp` 结尾也照常打包带走）。文件合并
   中途被打断也可以安全地 `--resume` 续跑：单个文件的替换本身是原子的，已经替换过的文件重放
   一次只是原样再覆盖一次。
8. 若增量包的 `deleted_notebooks` 点名了一本已同步的镜像笔记本，一条行级删除条目该怎么处理
   由**目标端自己解析出的归属**拍板，绝不能只凭条目自称的 `notebook_id`——主键导出后原样
   不动、从不重新分配，目标端此刻这个主键下的行完全可能已经属于另一本仍在范围内、没被删的
   笔记本 M（被什么别的机制重新归属过）；只凭条目自己的话就折叠或跳过，会让 M 的这一行既
   没被重放、也没被任何删除作业清理。所以条目自带的 `notebook_id` 只当一个便宜的初筛（如果
   已经确定属于正在拷贝的笔记本，直接跳过不用查询）；凡是它说属于「即将打墓碑」的笔记本的，
   都先按下不动，等真正读到这一行在目标端的归属之后再判一次——只有**这个解析出的归属**说了
   算。归属定下来之后：目标端正在对它做深拷贝（`status='copying'`）的，本次**整本原样不
   动**——行和 `status` 都不碰，同时计入 `notebooks_delete_skipped` 与
   `deletes_skipped_for_copying`——因为那份拷贝这一刻正在读这些行，这时候删会把拷贝搞坏；
   等拷贝结束或放弃之后再删这本笔记本（手动删，或者等以后某次增量包的重放接住）。目标端确实
   持有（不在拷贝中）的笔记本则会被打上墓碑——翻成 `status='deleting'` 并交给和
   `DELETE /api/notebooks/{id}` 同一条删除作业队列（见下面「笔记本删除作业」）——它的行级
   删除条目**不会**逐条重放，而是计入 `deletes_folded_into_notebook_deletion`：删除作业马上
   要清空这本笔记本的每一张表，先在这里逐条重放几千个键只是白做的工，随后又被作业撤销。
   **`deletes_folded_into_notebook_deletion` 非零、而这本笔记本的行在导入返回之后仍然还在，
   是这套设计本该有的样子，不是 bug**——那些行归删除作业清，不归这次导入清；导入本身只负责
   把作业排进队列，人读摘要会用一句报喜的 warning 点名这些笔记本。**但要留意另一种、以
   `INCONSISTENT:` 开头的告警**——折叠这个决定和「这本笔记本真的被打上墓碑」这件事分属两个
   不同的相位，判折叠时以为会打墓碑，真正轮到打墓碑那个相位时结果可能不一样了（比如这段
   时间里它变成了 `copying`）。这种情况下，被折叠掉的那些行谁都没清——既没被逐条重放，也
   没被纳入任何删除作业——`INCONSISTENT:` 告警会点名具体是哪（几）本笔记本，提示重新导入
   一次这个包（等目标端稳定下来），或者手动处理这些笔记本。真正的清理（不带 `INCONSISTENT`
   前缀的那种正常情形）见上面 `sync status` 的「等待删除作业的镜像」计数，以及下面「笔记本
   删除作业」一节，包括为什么需要目标端应用自己的删除作业消费者在跑它才会发生。

9. 每次导入之后在目标端跑一次 `sync status`，看三样：链头是否唯一（下一个包该接谁）、
   「等待删除作业的镜像」计数（非零说明目标端应用没在跑删除作业消费者）、以及「镜像笔记本」
   巡检的 `lagging`/`no_chain`/`unknown` 三个分类（处置见下面 `status` 一节；`lagging` 非零
   可以直接当报警条件）。`kg_index`/`kg_viz` 不随包走，`sync import` 默认（`--rebuild-scale
   auto`）在导入置 `done` 之后自己按服务内的判据同步重建，首次全量基线在大库上可能跑数小时，
   想把它挪到别的时段就传 `--rebuild-scale skip`，事后手动跑离线构建；重建失败只给警告，
   不改变导入结果。

升级到 schema v85/0065 会把每个目标环境的水位重置为 `captured=false`（这是新列，升级之前
写下的水位行没有这一列、背后也没有变更日志窗口）。升级之后对每个目标的第一次导出因此必然
是全量，不管升级前捕获是开是关——这是预期行为，不需要额外处理；那之后的下一次导出会自己
回到增量。**如果这个部署曾经开过捕获，跑这个迁移之前先看下面「变更捕获」一节**——它加的
那个索引在日志表很大时会让锁窗口超过连接池自己的超时，安全的顺序是先关掉捕获。

这个版本同时把包格式从 v1 升到 v2（`manifest.json` 的 `format_version`）。`sync import` 会拒绝
任何它不认识的 `format_version`，所以旧（PR-2/PR-3a 时代）checkout 产出的 v1 包，在目标端升到
这个版本之后就再也导不进去了——改为在源环境重新导出（跑这个版本的源端会自动产出 v2；已有的
v1 文件没有转换器）。若升级目标端时还有 v1 包在途（已导出、还没导入），直接丢弃，等源端也
升级之后重新导出。

导入会在应用任何表之前整轮拒绝两类包：包里带有私有 Memory 投影的段落（会进入目标端共享段落索引），或包里
某来源 id 的类型与目标端不同、且其中一方是 Memory。目标端不写入任何内容（`--dry-run` 同样拒绝）；报错给出
涉及来源的数量和最多 20 个 id（按序排列，其余记为 "(and N more)"），并说明怎么处理：段落一类，把源环境升级到
本版本（其 schema 迁移会删除这些段落）后重新导出**全量**包再导入，被拒的包不能续跑；类型冲突一类，报错会
说明同一来源 id 在两个环境里类型不同（受支持的路径不会产生这种状态），并用中文提示先核对两边、让类型一致后
再同步。

用 `--full` 可以在不动捕获开关、不直接改水位表的前提下，主动重置某个目标的基线——比如隔了
很久没导出过，或者单纯想给出一个自包含、不依赖 `base_package_id` 链上任何更早的包就能导入
的包。`--full` 导出仍然正常推进水位，所以它之后的下一次导出（如果捕获开着）会自动回到
增量。

`scripts/cli.sh sync export|import|status ...` 等价，且走共享 Python 启动环境（预加载仓库根
`.env`）；上面的独立 `scripts/sync_notebooks.py` 形态不预加载它，需要自行导出
`DATABASE_URL`/`SILICON_NOTEBOOK_STORAGE_DIR`/`SILICON_NOTEBOOK_SYNC_ENV`，或用你自己的
`--env-file` 包装。

`export` 需要 `source_env`：显式传 `--source-env`，或按部署设置一次
`SILICON_NOTEBOOK_SYNC_ENV`，日常导出就不用每次重复。两者都没有则退出 2 并提示需要设置
的变量。`--notebook <id>`（可重复）把一次导出限定到指定笔记本，恒强制 `mode=full`（见上面
的模式判定），且**不推进**本环境对该 `--target` 的水位；省略它则导出全部非镜像笔记本
（源端 `status` 不是过滤条件，只有 `sync_origin` 才是），模式按判定规则自动选，并正常
推进水位。`--full`（不带 `--notebook`）强制全量，同样
正常推进水位。人读摘要与 `--json` 报告都会打印 `mode`、`from_seq`、`to_seq`、
`base_package_id`（全量包与任何 `--notebook` 限定的导出都为空）、`deletes`（条数）、
`deleted_notebooks`、`empty`、`captured`，以及 `run_id`（本次导出持有的租约 id，等于
`package_id`；`--notebook` 限定的导出不占租约，为空——见设计文档 §7「在途导出租约」）。

`import` 幂等：重复引入同一个包目录会短路为 `already_applied`（退出 0），不会重新应用行——
而且这一步查得很早，在任何需要看目标端**此刻**状态的检查（链校验、增量包的父键目标端
二次解析）之前就做。包自己内部的完整性照样每次都验（分类形态、校验和、文件围栏），但依赖
目标端状态的检查不会有第二次失败的机会：一个曾经正确应用过的包，不会因为目标端后来正常
演进（比如它当初依赖的某一行，被后续更新的包合法清理掉了，或者那本笔记本本身已经被删）就
被重新拒绝——只要包自己的完整性没问题，对一个已经 `done` 的包，`already_applied` 是
无条件的。`--dry-run` 只做到身份映射与预检为止，不写入任何数据，只输出会发生什么——正式
引入前务必先跑一次。`mode`/`from_seq`/`base_package_id` 凑不成一个认得出的形态时（`mode` 是未知值、
`mode=full` 但 `from_seq≠0`、`mode=incremental` 但 `from_seq=0` 或 `base_package_id` 为空、
或者任一模式下 `kg_epochs` 非空）在预检阶段就会被拒绝，什么都不写，错误点名具体是哪个字段
不对。一个形态本身没问题的 `mode=incremental` 包，若它的 `base_package_id` 不等于目标端
当前链头，同样在预检阶段被拒绝（链头判据与两种出路见上面「按天导出的操作节奏」）。
用户按 `username` 匹配：先精确匹配，精确没匹配上的再按 ASCII 忽略大小写匹配（包里的 `A1`
落到目标端的 `a1`；`Ä`/`ä` 仍是两个名字，首尾空白不去掉）。每一对按大小写折叠匹配上的都列在报告
`user_mapping.case_folded` 并发一条警告（`源 X → 目标 Y`）。忽略大小写后对应多个目标用户、或会和另一个
包内用户落到同一个目标用户时，导入在认领前（dry run 同样）被拒绝并列出：先在一侧改名。
`--create-missing-users` 为源端每个在目标端按 `username`（忽略大小写也）
找不到匹配的用户创建一个无凭据本地用户（设计文档 §4）；不加它时，引用不到的用户按各表自己的规则处理（跳过该
行、置空该列，或视列而定使整个笔记本导入失败）。
群组只按名字匹配，**导入从不建组**（也不动目标端组的成员）：新建镜像笔记本的群组授权要用到的每个组，
目标端必须恰好有一个同名组、包里也只能有一个同名组，否则导入在认领前（dry run 同样）被拒绝并报出组名
（`目标端没有名为「X」的群组` / `目标端有多个名为「X」的群组` / `包内有多个名为「X」的群组`）：先在目标端
建组或改名再重跑。授权引用了包里根本没有的组时同样拒绝。只被已有镜像的授权引用的组用不上（那些
授权边不会再被写入），不会挡住导入。组的成员名单从不随包走（包里没有 `group_members` 行，`groups` 行
只带 id 与名字，组的所有者、创建者不进 `users.jsonl`）；身份映射与 `--create-missing-users` 只考虑本次
真正会写入的行引用到的用户。**两端一起升级**：本构建写的包是 `format_version` 3，旧导入端会拒绝；本构建
仍能读 format 2 的包。升级前先让在途导入跑完：旧构建的导入若中断在建组与播种成员之间，那个组会没有成员，
需管理员补成员或删除——续跑时导入会发警告点名这些组。
Knowhow 编辑历史（`knowhow_milestones`/`knowhow_changes`）只有**导出端**设置
`SILICON_NOTEBOOK_SYNC_KNOWHOW_HISTORY=true` 时才随包走（默认关；包在 `manifest.knowhow_history` 记下，
导入端照包的声明处理）。不带历史的包对目标端已有的历史原样保留，全量包也不删。若对一个一直收着
不带历史的包的目标环境把它打开，之后对该目标跑一次 `sync export --full`：在那之前每次增量导入都会
警告历史不完整（报告里 `knowhow_history_complete=false`），因为关着那段时间的改动不会经窗口补上。
从其他环境导入的记忆在 provenance 里带 `sync_origin=<源环境>`，记忆面板据此说明来源回答在那个环境，
不在本环境里找。`--verify-files` 在导入时对每个复制的文件
再做一次 sha256 校验，不只信任包自带的 `checksums.json`——更慢，包经过不受信或可能损耗的
传输通道时用它。`--resume` 必须显式传才能续跑一个中断了一半的导入（它在 `sync_imports` 里
的行还是 `running`）：不传的话，同一个 `source_env` 的第二次 `import` 会被直接拒绝，防止
误把两个不相关的包接到一起。`--resume` 只对「仍是该 `source_env` 最新一个包」的 `failed`
包有效；一个 `failed` 包如果已经被更新的导出取代（变成 `superseded`，见下面 `status` 值域
说明），就不能再续跑——需要重新导出一个新包再导入。

**但一个 `failed` 的增量包不总能被取代，这一点没有例外可讲。** 全量包的行级对账明确豁免
`memory_items` 及其三张子表和 `notebooks`（§5「允许共存」）——这四类的删除永远只靠增量包
自己的删除重放和笔记本删除排队来做，全量基线的对账扫描从来不管它们。如果一个增量包在
做完这两个阶段**之前**就失败了，这时候要是放任一个更新的全量基线把它标成 `superseded`
（连同进度一起清掉），它还没重放的 memory 删除、还没排队的笔记本删除就永远没人补了——不会
有任何后续动作再回头处理，目标端会把源端已经删掉的内容悄悄留着。所以一个 `failed` 的增量
包，只有它的两个删除相关阶段**都**做完了（失败发生在那之后，比如卡在文件合并或收尾）才能
被取代；只要缺一个，新包就会被拒绝，错误点名缺的是哪一步，正确做法是对那个失败的增量包
本身 `--resume`，把它做完——`--take-over` 同样绕不过这条：接管一个已死进程的行，剩下的
还是同一份未完成的工作，还是要 `--resume` 去补，不是靠接管跳过去。

`--take-over` 显式接管一个还是 `running` 的 `sync_imports` 行，用于那个打开它的进程其实
已经死了（主机崩了、进程被杀）而不只是跑得慢的情况。这里**没有**按时间自动接管的机制——
只有确认那一行真的死了才用：跑一次 `sync status`，看那一行的心跳（人读摘要里的「心跳:」，
`--json` 里的 `report_json.heartbeat_at`，`import_package` 每提交一张表就刷新一次）。心跳
是 `-` 说明这行刚被认领、还没跑过第一次提交。接管一个其实没死的行，会让两个进程并发写
同一个包。

预检失败会打印原因并退出 2，不写入任何东西：schema pair 不一致、`EMBED_RUNTIME_DIM` 不
一致、校验和失败，或者——真正的目标端冲突判定——**包里携带的笔记本 id 在目标端已经存在，
且那个笔记本的 `sync_origin` 不等于本包的 `source_env`**（纯本地笔记本，或者别的源环境的
镜像，都不会被导入覆盖；这是按 id 判断，不是按名字查重，所以目标端一个同名但 id 不同的
笔记本不构成冲突）。包的 `created_at` 若**早于**同一 `source_env` 最近一次 `done` 的包，也
会被拒绝：应用它会把目标端往回拨到已经拥有的内容之前。`files/notebooks/**`/`files/assets/**`
里出现了 `manifest.notebooks` 没声明过的笔记本 id，同样会被拒绝——而且是在任何一个字节被
哈希、暂存或复制之前；一个形态正常的包不会产出这种目录，看到这条错误说明包本身构造有误或者
在传输途中被改动过。

目标后端是 SQLite 时，`import` 要求先停止应用再执行（导入器写在后端自己的请求串行写路径
之外）；`status`/`--dry-run` 不需要。报告里带了这条提示时，人读摘要会原样打印出来（在
"警告:" 之下）——这不是单独的开关或代码路径，就是 `import_package` 写进报告里的内容。

`status` 只读列出：本环境对每个目标环境的导出水位（`sync_export_state`）与本环境已引入的
每个包及其结果（`sync_imports`）。它作用于 `DATABASE_URL` 当前选中的后端。
`sync_imports.status` 取值四选一：`running`、`done`、`failed`、`superseded`——`superseded`
表示这个包的导入曾经失败，之后被同一 `source_env` 更新的、已成功应用的包取代（它的
`sync_import_progress` 断点行已清空，也不能再 `--resume`）；人读摘要对这类行会附一句
「被 `<package_id>` 取代」，取值来自 `report_json.superseded_by`。对 `running` 行，摘要改附
「，心跳: `<heartbeat_at>`」（第一次提交之前是 `-`），取值来自 `report_json.heartbeat_at`——
这就是判断 `--take-over` 是否安全要看的证据。`--json` 原样带 `status` 与完整的
`report_json`（有的话含 `superseded_by`/`heartbeat_at`），不做改写。

`status` 还会对本环境曾经从中导入过的每个 `source_env` 打印当前**链头**——同源已应用、且
没有任何更晚的 `done` 包越过它的每一个包的 `package_id`/`to_seq`/`created_at`。「越过」**按
记录顺序判，不再比较 `to_seq` 的大小**（设计文档 §8）：包 B 算越过了包 A，当且仅当 B 是
`done`、跟 A 同源、导出时间（`created_at`）比 A 晚，且 B 本身不是 `--notebook` 限定导出。
故意不比 `to_seq`：`sync capture disable` 再 `enable` 会清空变更日志与全部水位，之后对每个
目标的第一次全量导出，如果恰好在下一次捕获真正写入日志之前完成，读到的 `to_seq` 合法为
0——比重置之前某个历史更高水位的旧包还小。按 `to_seq` 大小判断「越过」的话，会把那个历史
更高水位的旧包错判成越过了这个新基线（尽管它其实是重置之前、更早导出的），导致这个新基线
永远排不上"无人越过"的链头，之后每一个想接它的增量窗口都会被拒。`--json` 里的
`chain_heads[source_env]` 永远是一个列表，哪怕只有一条（最常见的形态）也是列表。**它可能
真的不止一条**：一个全量基线和一个记录在附近的 `--notebook` 限定导出包可以共存，谁都没
越过谁——限定导出永远不算越过任何东西，只要没有更晚、且不是限定导出的包出现，也没有谁
越过它。这种情况下，人读摘要会把每个候选都打出来，并附一句「链头不唯一；源端下一个窗口的
base 会是其中记录更晚且非限定导出的那个」——照字面读：几个共存的候选里，源端下一个窗口
真正会续接的那个，是其中记录更晚、本身又不是限定导出的那个，不是恰好共存在一起的限定导出
旁支。拿符合这个描述的那一条当「链头」判断下一个该导入哪个包；只有一条候选的常见情形不
需要这样读。它同时打印有多少个
镜像笔记本**在等删除作业**——
`status='deleting'`、`sync_origin` 非空、但还没有一条 `notebook_delete_jobs` 跑完。一次
增量导入传播源端笔记本删除时只会把这本笔记本翻成 `status='deleting'` 并排一条
`notebook_delete_jobs`（设计文档 §8「笔记本删除传播」）——真正的清理，即 `DELETE
/api/notebooks/{id}` 那条路径排的同一个六相位作业，要等目标端应用自己的删除作业消费者跑
起来才会执行；如果导入完成时目标端应用没在跑，或者当时没跑，笔记本就会在 `deleting` 上停着。
这个计数就是用来发现这种情况、判断该启动（或重启）应用，而不是误以为导入失败了。

`status` 最后还打印一段**镜像笔记本**巡检，按 `sync_origin` 分组：本环境从该源持有多少本
镜像、下面每个分类各多少本，以及除「已跟上」之外每个分类逐本一行（每个分类最多列 20 行，
超出打「另有 N 本」）。这背后**没有**逐本的水位列（设计文档 §9）——判据全部从
`sync_imports.report_json` 推导：窗口包覆盖源端整个同步 scope，逐本记账只会与链头重复；唯一
能让单本掉队的是 `--notebook` 限定导出包，而它已经在自己的 `report_json` 里记下了带走的是
哪几本。对每一本镜像，`status` 找出该 `source_env` 下**最后写过这本**的 `done` 包——按目标端
自己的 `started_at` 排序，因为镜像行里是什么取决于谁最后**应用**过它：一月导出、六月才导入
的包，压在六月之前应用的一切之上（没有 `started_at` 的旧行退回 `created_at`，这一步只用来挑
候选，不参与判定）——并据此判定：

- **已跟上**（`in_sync`）——要么这个包参与链，所以这本跟链一样新（**包括之后再没有任何窗口
  点名它**：窗口只装自己范围内有变更的本，没被点名只说明它没变过）；要么它是一份更旧、但
  什么都没盖掉的 scoped 快照。
- **落后**（`lagging`）——一份 scoped 快照压在了某个已经带过这本改动的窗口之上，把那些行盖了
  回去。判据是存在参与链的 done 包 Q 同时满足：Q 的 `notebooks` 含这本、Q 的**导出**时间晚于
  这份快照、Q 的**导入**时间早于它。后续窗口不会修复这件事（窗口只装自己范围内有变更的本）。
  处置：**现在**对它再做一次 `sync export --notebook <id>` 并导入（今天取的快照必然不早于
  链头），或者等下一次全量包。`lagging` 条目的 `head_package_id`/`head_created_at` 填的是被盖
  掉的那个 Q（而不是链头），好让你知道丢的是哪一次。
- **领先**（`ahead`）——带过它的 scoped 包导出时间不早于链头，所以它不可能缺链头已经应用过
  的东西。下一次窗口会按幂等 upsert 覆盖，无需动作。
- **无链**（`no_chain`）——该 `source_env` 只有 scoped 导入，从来没有一个包在这里覆盖过它的
  整个 scope。先导入一次全量包（增量包在这种状态下本来也会被拒——没有链可续）。
- **不确定**（`ambiguous`）——**参与链的**链头不止一条（见上面链头那一段）；先确定以哪个包为
  链头，再回来读这一段。
- **未知**（`unknown`）——没有任何 `done` 导入记录能说明这本的位置：该 `source_env` 在本环境
  从未导入过、只有 `failed`/`running` 的行，或者带过它的那行早于本记账（没有
  `notebooks`/`package_created_at`）、`report_json` 不可读。先看上面的「已引入的包」确认该源
  环境的导入状态；实在无据可依就导入一次全量包。
- **待删除**（`deleting`）——这本已经排进删除作业队列（`status='deleting'`，即上面那个计数）。
  它**单独占一个桶**，不会被算成落后，所以 `len(lagging) > 0` 可以直接当报警条件。

判法上有两点要说清。其一，**按记录顺序判，不比水位高度**：scoped 包的 `from_seq`/`to_seq` 在
导出端就被硬写成 0（「子集包不对序列区间做任何声明」），导入时原样写进 `sync_imports`，所以
比序列号只会把每一本被 scoped 包碰过的镜像都判成「恒定落后一个链头水位」，永远得不到别的
结论；人读行与 `--json` 里都不带任何序列号，就是这个原因。真正比的是两个包的**导出时间**
（`created_at`）**加上导入时间**（`started_at`）：旧本身不是问题，「又旧、又压在更新的东西
上面」才是。先导入一个 `--notebook` 快照、再导入下一个窗口，是正常的日常节奏，永远不会被
报成落后。

其二，这里比的基准比上面打印的链头列表**更窄**，是故意的：只有**参与链**的链头（即不是
`--notebook` 限定导出包、也不是一个根本没有链的环境里的 `done` 行）才代表「源端整个 scope
已经覆盖到这里」。所以在最后一个窗口之后临时导入一个 `sync export --notebook` 包，它会作为
第二条链头出现，但不会把该 `source_env` 的每一本镜像都变成「不确定」——只有它真正带过的那
一本会拿它来判。

`--json` 里是同一份内容，放在 `mirrors[source_env]` 下：`total`，以及每个分类各一个列表，
列表条目是 `{notebook_id, name, applied_package_id, applied_created_at, head_package_id,
head_created_at, deleting}`，不适用的字段给 `null`。JSON 不截断——20 行只是人读输出的显示
规则。本环境一本镜像都没有时，打印一行说明，`mirrors` 序列化成 `{}`。

所有子命令失败都退出 2（stderr 一行，无堆栈），成功（包括 `already_applied`）退出 0。
`--json` 把底层的导出/引入报告或状态快照整个打印成一个 JSON 对象，而不是人读摘要；需要
`skipped_rows`、`warnings`、`missing_files` 打印摘要之外的细节时用它做脚本化处理。

`kg_index`/`kg_viz`/`kg_index_partitions` 是派生工件，不随包走（设计文档 §6），所以一次正式
（非 `--dry-run`）导入之后，目标端已发布的 scale 工件描述的还是导入**之前**的那批行。
`sync import` 因此在导入置 `done` 之后，自己同步把它们重建一遍——`--rebuild-scale auto` 是
默认值；传 `--rebuild-scale skip` 可以完全不做，改为事后手动跑
[离线 / 异机 scale 构建](./operations_zh.md#离线--异机-scale-构建scriptsbuild_scale_indexpy)。

候选是本次导入实际应用的那些笔记本，减去同一次跑里已经被导入自己排除掉的两类：
`notebooks_deleted`（给它建索引会和删除作业抢同一批工件根目录）和 `notebooks_delete_skipped`
（目标端正在深拷贝，那种本不算 live，构建器本来也会拒绝）。在组装任何东西之前，先跑
`build_scale_index.py` 用的那同一道迁移 ledger 闸：执行导入的 checkout 与线上库差一个迁移
时，一本都不建——用错版本的代码建出来的索引是静默错误的，而它会原子换名顶掉一份健康索引。

每一本只问一个问题，而且是**服务内那一个**，不在同步工具里另立阈值：`scale-index/status` 的
`eligible`——这本到底要不要 scale 索引？（base tier、磁盘上已有工件、被别的笔记本挂载、超过
chunk 建议阈值，或者干脆大到不能整本拷贝。最后这条就是为什么小库不需要另设一条规则；它被
记成 `skipped:not_eligible`。）

eligible 的本一律**全量**重建。在线路径那套 `state` 闸和 fold/full 的 `auto` 解析在这里刻意
不用：它们都假设上次构建之后只发生了内容**追加**——delta 是按「不在已发布 manifest 里的
source id」算的，所以折叠正确的前提是现有工件仍然是本库内容的子集。同步包破坏了这个前提：
它对已经建过索引的行是**替换**语义（同一条 source 的 chunks/knowledge 被原地覆盖，或者整条
source 被删）。这种导入之后 delta 可能是空的，而工件已经不对了：`state` 读出来是 `indexed`，
fold 原样返回旧 manifest——两道闸都会把一份陈旧索引留在线上。全量是唯一一种正确性不依赖那个
前提的模式。代价是真实的——大库每次导入都要重建一次——这笔时间归运维安排：
`--rebuild-scale skip` 把它交还回去，改成低峰时段手动跑 `build_scale_index.py`。构建逐本串行，
取的是普通的跨进程逐库 claim。

其中两种结果是「拒绝」而不是「出问题」。构建 claim 被别处持有的那一本记 `skipped:busy`
（注意进程内的 `building`/`queued` 状态查不出这件事：在新起的 CLI 进程里它们恒为空，跨进程
claim 才是真答案）。**这一条一定会附一条警告**，点名笔记本以及等对方结束后要手动跑的
`build_scale_index.py build --notebook <id> --full`——不要假设持有 claim 的那一方替这次导入
做了该做的事：`build_scale_index.py export`（只把工件拷出去）和在线 delta fold（只追加、不
替换已索引内容）用的是同一把 claim，它们和一次导入重叠时，必需的全量重建就静默丢了，而重导
同一个包也救不回来——第二次导入是 `already_applied`，什么都不会建。构建器在动手之前直接拒绝
的——对写入准入检查不算 live、或 indexing pipeline 不可用——记 `skipped:refused_by_builder`，
不发警告：这本现在谁也建不了，手动跑同一条命令也会被同样拒绝。

所有结果都只是回执，不是退出码：这一步开始时导入已经提交并收口，所以**重建失败不会改变
导入的结果**——`sync import` 仍然退出 0，`sync_imports` 仍然是 `done`，失败的那本会给一条
警告，点名手动重跑用的 `build_scale_index.py` 命令。Ctrl-C 同样被吸收：剩下的本记
`skipped:interrupted`，导入照样报成完成，**不要**重跑这个包。人读摘要在重建开始**之前**就
打完（重建可能跑几个小时），scale 段接在它后面：`scale 索引: 重建 N、跳过 N、失败 N`，
然后跳过和失败的逐本一行（与镜像段同口径封顶 20 行，其余折成「另有 N 本未列出」），最后是
重建自己的警告，放在 `scale 重建警告:` 下。`--json` 带 `scale_rebuild`（笔记本 id →
`built`/`skipped:<原因>`/`failed:<异常类名>`；失败形态只记异常类名，因为构建失败的
文本可能带上存储路径）、`scale_rebuild_mode`（本次用的 `--rebuild-scale` 取值，所以空映射
永远不歧义）和 `scale_rebuild_note`。这三个字段由 CLI 合并，**不**进
`sync_imports.report_json`：那一行在重建开始前就已经关闭，「done 即 done」。

`--dry-run`（什么都没写，也就没有什么被作废）、`already_applied` 的重复导入（第一次已经做过）
以及 SQLite 后端都不会重建。SQLite 是单进程部署，没有跨进程建索引 claim，离线构建器在那里
根本不可用，所以记成 `skipped:sqlite_backend` 并打一行说明；索引会在服务下一次处理该笔记本
时在进程内建起来。

### `sync prune-log`

```bash
PYTHONPATH=backend python scripts/sync_notebooks.py prune-log --keep-days 30 --dry-run --json
PYTHONPATH=backend python scripts/sync_notebooks.py prune-log --keep-days 30 --json
```

`sync_change_log` 只靠写入增长，没有东西会自动从里面删——包括增量导出做的压缩：那次折叠
发生在单次导出内存里，是为了缩小那次产出的**包**，不会删掉底层的日志行（另一个水位更旧的
目标环境可能还需要它们）。`prune-log` 删除的是「未来任何一次导出——包括正在跑的那一个——都
不可能再需要」的日志行。一行要**同时**满足三个条件才会被删：它的 `seq` 小于等于
(a) 全部 `captured` 水位里最小的 `exported_through_seq` 与 (b) 全部**活着**的
`sync_export_runs` 租约（还没发布水位的在途导出，见设计文档 §7「在途导出租约」）的
`floor_seq` 这两者合起来的最小值；在 PostgreSQL 上，它的 `txid` 还要小于
(a) 全部 `captured` 水位的 `exported_snapshot` 取 `pg_snapshot_xmin` 后的最小值 与
(b) 全部活租约的 `floor_xmin` 这两者合起来的最小值——`floor_xmin` 是占用租约的**同一个
事务**里读到的值，那个事务严格早于导出自己的读快照，这个先后顺序正是 `floor_xmin` 能当下界
用的全部理由，也是 `floor_seq` 单独做不到的事：它护住的是**下一次**导出补偿窗口要重读的、
`seq` 低于水位的那些日志行（详见设计文档 §7「在途导出租约」）；它的 `changed_at` 早于
`--keep-days`（默认 30）指定的天数（哪怕前面的条件都满足，一行按 `changed_at` 还不够旧也会
被留下）。`captured` 水位那两次取最小值**只看带 `captured` 水位的目标环境**：一个从未导出
过、或者最近一次因为捕获关着而落到了全量的目标环境，对这个上限「弃权」，不参与取最小——不会
因为它没有 `captured` 水位就把上限硬拖到 0、挡住所有别的目标环境的清理。死租约（心跳超过
一小时，或读不出来）同样不参与取最小——这只是「弃权」的那一半。真正执行（非 `--dry-run`）
的那一次不止把它排除在判据外，还会**删掉这一行**，就在算完下界的同一个已加锁的事务里
（SQLite `begin_immediate`；PostgreSQL 先对全部租约行——活的死的都算——`SELECT ... FROM
sync_export_runs FOR UPDATE`，再读任何东西），按刚刚分类出来的确切 `(target_env, run_id)`
删除——绝不重新核对一遍 `heartbeat_at`：删除必须依据分类那一刻在同一把锁下作出的判断，不能
用一次新的时钟读数重新问一遍。这让「判死」变得不可逆：一个离开超过一小时之后又恢复的导出，
发现自己的租约已经不在了，发布时会被拒绝（`export lease ... was taken over`，和上面「同一
target 互斥」那条一样的归属校验）——看到这个报错，直接重跑一次 `sync export` 就行，不用等
那个卡住的进程自己成功。人读摘要在真正执行时打印「已删除死租约」，在 `--dry-run` 时打印
「会被删除」——`--dry-run` 分类与点名死租约（`dead_leases`，现在带 `run_id`）的方式完全一样，
但从不删除：它走的是只读的 `source.read()`，不加锁、不写。只有**一个 `captured` 水位都不
存在**时，命令才会直接拒绝并点名——单独一个活租约不能顶替这个前提，因为它是在给一个还没
发布的水位设下界，不是替代一个已经发布的水位。PostgreSQL 上一条**活**租约若是 `floor_xmin`
为 `NULL`（正常不该出现——占用租约的事务总会读到一个），`prune-log` 不会猜一个数顶上去：
它点名这个 target、直接拒绝整条命令，直到这条租约发布水位或被判定为死租约。`--dry-run`
只报告会删掉多少行，不真的删。真正执行删除 `sync_change_log` 行时按每批 5000 行分批、每批
各自一个事务（在算下界与清租约的那个事务**之后**、彼此独立——日志行从不被租约占用，不需要
跟它抢锁），避免清理一段长期没清过的日志时占住一个长事务或跑一条不设上限的 `DELETE`；报告
里的 `batches` 字段是实际跑了几批。

### 变更捕获（`sync capture`）

每个部署都自带同步层全部 48 张表的 AFTER INSERT/UPDATE/DELETE 触发器（设计文档 §7；SQLite
上是 144 条——每表每种操作各一条，因为 SQLite 没有合并写法的 "AFTER INSERT OR UPDATE OR
DELETE"；PostgreSQL 上是 48 条，每表一条；其中 46 张随 v84/0064 装上，`kg_analysis_findings`
随 v97/0077 装上，`kg_concept_ranks` 随 v109/0090 装上），但默认是**关**的：全新迁移不会播种
`sync_capture_control` 这一行，运维显式执行 `sync capture enable` 之前什么都不记。门开着，
`sync export` 就会读这份日志自动产出增量包（见上「跨环境笔记本同步」）；门关着，每次导出
都是全量快照，日志也不增长。

```bash
PYTHONPATH=backend python scripts/sync_notebooks.py capture enable --json
PYTHONPATH=backend python scripts/sync_notebooks.py capture status --json
PYTHONPATH=backend python scripts/sync_notebooks.py capture disable --json
```

**什么时候开**：在你想当作「新基线」的那次导出**之前**——之后每次增量包都从它续起。
`enable` 会清空 `sync_export_state` 的全部行——开启之前产出的包，是变更日志完全没有记录的
一份快照，永远不能被接成增量包，所以每个目标环境的**下一次**导出会被强制打回全量，重新
建立一条日志能完整覆盖的基线。已经开着时再执行 `enable` 是空操作（不会挪动 `enabled_at`，
也不会再清一次水位），对一次退出码含糊的调用不放心时重新跑一遍是安全的。

**导出进行中执行 `sync capture enable`/`disable` 现在是自我纠正的，不再只是一条「别这么做」的
建议。** 写水位的事务（`_advance_watermark`）重读门状态之前先拿写锁：SQLite 用
`BEGIN IMMEDIATE`（跨进程串行，`sync capture enable`/`disable` 走同一把锁，不存在第三种交叠
顺序），PostgreSQL 对 `sync_capture_control` 那一行 `SELECT ... FOR UPDATE`。「重读门 → 写
水位 → 提交」这段区间因此不是一个可能被插入的无锁窗口，谁也插不进一次 `disable`+`enable`。
导出在自己读快照打开的那一刻，把门的状态记成一对世代 `(enabled, enabled_at)`；写水位的事务
在锁内重读同一对，与导出开始时记下的比较，据此决定要不要认领 `captured`：
- 导出开始读快照时门是关的，之后几分钟执行了 `enable`：这次导出的 `captured_through_seq`
  读自门打开之前就已经固定的快照，所以这次的 `captured` 是 false，不管门后来怎么变（这个
  答案是对的——日志确实没能覆盖这次导出），并且会让这个目标**下一次**导出也被打回全量——
  如果运维几分钟前刚执行过 `enable`，看到这次导出结束后水位却是 `captured=false`，会像什么
  都没发生一样，但这正是这次跑该有的结果。
- 导出开始读快照时门是开的，中途完整跑完一次 `disable`+`enable`：重读到的这一对世代和开始
  时记的对不上（第二次 `enable` 的 `enabled_at` 是新的）——即使 `enabled` 这个布尔值本身看
  起来没变——这次导出的 `captured` 因此降到 0，报告里带一条 warning 点名前后两次读到的世代。
  `exported_through_seq`/`exported_snapshot` 仍然如实记录，只是「日志能接得上」这个承诺被
  收回。这个目标的下一次导出同样是全量。

两种情况都不会留下一个日志已经接不上、却还标着 `captured=true` 的水位——这种交叠不存在会
悄悄污染增量链的窗口。开启/关闭捕获前先让在跑的导出跑完仍然是好的运维习惯（能避免一个意外
的 `captured=false` 水位和它带来的一次额外全量导出），但已经不再是正确性意义上的必须。

同一条发布路径还带另外两条保证（设计文档 §7「在途导出租约」/「导出水位」）：

- **同一 target 的两次导出互斥**：不限定范围的导出在开读快照之前先占一个租约
  （`sync_export_runs`）。同一 target 上第二个不限定范围的导出，若第一个还在跑，会被直接
  拒绝，并点名对方的 `run_id`、`started_at`、`heartbeat_at`；心跳超过一小时没刷新的租约视为
  死租约，会被接管（带一条 warning），不会一直卡住这个 target。租约被拿走的那次导出如果其实
  没死——只是卡过了一小时、后来自己又恢复了——恢复之后也发布不了：写水位的事务落笔之前会先锁
  住并重新校验 `sync_export_runs.run_id` 是不是还是自己（PostgreSQL 用 `FOR UPDATE`，SQLite
  在同一个 `BEGIN IMMEDIATE` 下校验）。这一行如果已经被接管、或者已经被接替者发布水位之后
  删掉，这次跑就不发布，删掉自己刚写完的包，报错 `export lease ... was taken over`。**被接管
  的导出恢复后不会发布，运维看到这个报错直接重跑一次 `sync export` 就行**，不用等它自己成功。
  （为什么光比 `seq` 不够：恢复的这次跑，它的 `seq` 可能和接替者已经发布的水位一样，但它自己
  的读快照更旧——接替者的快照更晚，等到了它快照里还在途的那些事务提交、纳入了包，`prune-log`
  甚至可能已经按接替者的水位把这些事务对应的日志行清理掉了。让卡住的这次跑覆盖过去，会把这些
  已经进链的事务从基线上抹掉，光比 `seq` 相不相等看不出这个问题。）
- **发布本身是条件写，对着前驱校验**，不是后写者胜出：增量导出写水位要求这一行此刻的
  `package_id` 仍然是这个包出发时记的 `base_package_id`；全量导出要求现存的
  `exported_through_seq` 还没有超过本次。任何一条校验不成立，说明另一次导出已经先发布过
  了——这次的水位写入被拒绝，刚落盘的包目录也会被删掉，不会留下一个没有任何水位指向它的包。

`sync prune-log` 的 seq 下界与（PostgreSQL 上的）txid 下界同样尊重在途导出的租约
（`floor_seq`、`floor_xmin`），和尊重 `captured` 水位是同一套逻辑——见下面
「`sync prune-log`」一节。

**关闭的代价**：`disable` 会同时清空 `sync_export_state` 与 `sync_change_log`。日志从这一刻
起不再增长，所以关闭之后的下一次导出又是一次全量快照，跟从未开过时一样——没有「暂停后再续上」
这回事，续不上日志的连续性。已经关着时再执行 `disable` 是空操作。

**开着时的成本**：不是零成本，但正常写入量下很小——见设计文档 §7 的实测表（20k 行批量插入
上大约 1.2×–3.9×，视后端而定；SQLite 的相对开销更大，因为它没打补丁的基线本来就非常快）。
对一次性写几万行的批量导入/回填场景会有感，日常交互使用不会。

**日志增长**：导出会把一段窗口压缩成每个变更键一条，但这只是缩小那次产出的包，不会缩小
`sync_change_log` 本身——水位更旧的另一个目标环境可能还需要那些被新目标折叠掉的行。定期
（在你关心的每个目标都有一个覆盖到想清理的行的 `captured` 水位之后）跑一次上面的
`sync prune-log`。一直开着捕获却从不清理，日志依然会无上限增长——没有自动的保留策略。

大库升级到 v84/0064 本身也有一条运维提示——迁移会给 `knowledge_object_sources`/
`community_members` 现场补主键，运行迁移前先看
[设计文档 §7「升级窗口」](./incremental-sync-design.md#7-源端变更捕获)估计锁窗口。

**升级到 v85/0065，只要这个部署开过捕获，就有它自己的锁顾虑。** 迁移里的
`CREATE INDEX idx_sync_change_log_txid ON sync_change_log (txid, seq) WHERE txid IS NOT NULL`
是一条普通（非 `CONCURRENTLY`）的建索引语句，建完之前会一直持有 `sync_change_log` 上的
SHARE 锁；门开着
期间，全部同步表的每一次业务写都会经触发器往这同一张表写一行，这些写就会排在建索引
后面等。启动期迁移走的是应用自己的连接池，池的默认值（`POSTGRES_STATEMENT_TIMEOUT_SECONDS=30`、
`POSTGRES_LOCK_TIMEOUT_SECONDS=5`）是按请求路径上的查询定的，不是按建索引定的——日志表大到
建索引跑得比这两个上限还久时，迁移会被掐断，服务启动失败，而且只要底层原因不解决，每次
重启都会复现同一个失败。**运维步骤**：升级前先跑一次 `sync capture disable`（它顺带清空
`sync_change_log`，建在空表上的索引瞬间建完）→ 跑 v85/0065 迁移 →
`sync capture enable` → 每个目标环境的下一次导出都会是全量，重新建立基线（设计文档 §7
「导出水位」/「模式判定」）。只有从未开过捕获、或者日志还很小的部署，才能不走这一套直接
升级。

## 笔记本单文件导出

`scripts/cli.sh notebook export` 把一本笔记本导出为一个 `.snbk` 文件（zip 包，格式
`silicon-notebook.notebook-archive` v1，定义在 `app.domain.notebook_archive`）；
`scripts/cli.sh notebook inspect` 校验这样的文件；[`scripts/cli.sh notebook import`](#笔记本单文件导入)
把它导入本部署或另一个部署。库主也可以在浏览器里做同样的事，受 `NOTEBOOK_TRANSFER_WEB_MAX_MB` 约束
（[网页作业](#网页导出与导入作业)）；命令行没有这个上限，写出的是同一种格式。

与[跨环境笔记本同步](#跨环境笔记本同步)的区别：同步在两个保持关联的环境之间搬目录型包（保留源
id、按用户名映射、目标端成为只读镜像、记忆随行）。导出文件是一本笔记本一个文件，内容恰好是
「复制笔记本」复制的那些：材料与原文件、附件、元素、切块、向量、知识图谱和 Knowhow 表。它从不
携带 Memory 或任何由 Memory 派生的内容（保留行里夹带的 Memory 证据会被剥掉），也不带交互数据
（对话、回答、报告、反馈）、成员、授权、分享链接和挂载的参考库；导入会建一本换了新 id、归导入者
所有的独立新笔记本。

```bash
bash scripts/cli.sh notebook export --notebook nb-xxx --out ./nb-xxx.snbk
bash scripts/cli.sh notebook export --notebook nb-a --notebook nb-b --out-dir ./exports --json
bash scripts/cli.sh notebook export --notebook nb-xxx --out-dir ./exports --no-vectors
bash scripts/cli.sh notebook inspect ./exports/nb-a.snbk [--json]
```

- **只读，schema guest。** 导出经共享 guest 入口打开数据库（从不迁移、不 seed；库不是本构建的
  schema 时以退出码 3 拒绝），可以与服务并存。它不受复制上限（`NOTEBOOK_COPY_MAX_ROWS`、
  `NOTEBOOK_COPY_MAX_SNAPSHOT_ROWS`）约束：逐表、分页流式读取。
- **每本一个读事务。** PostgreSQL 在一个 REPEATABLE READ、READ ONLY 事务里用服务端游标读完所有表；
  大笔记本的这个事务会在整个导出期间保持打开，推迟 vacuum 的回收水位。SQLite 持有一个 WAL 读快照，
  WAL 检查点推不过它。超大笔记本尽量选在业务低峰导出。
- **文件。** 笔记本的 `storage/notebooks/<id>/` 与 `storage/assets/<id>/` 两棵目录在行事务之后读取
  （与深拷贝一致），只收普通文件。每个文件都以不跟随符号链接的方式打开，并在同一个描述符上确认是普通
  文件：符号链接、FIFO、设备（包括列目录之后才被换成链接的）以及本身就是链接的目录根都会跳过并计数；
  导出期间被删掉的文件计为缺失，导出继续。存在但读不了的文件或目录（权限、I/O 错误）会让导出失败，
  不会被悄悄漏掉。大于 1 MiB、压缩后会超出读取端压缩比上限的文件改为不压缩存放。
- **导出时规范化。** 笔记本行去掉分享链接；`sources.file_path` 改写为相对笔记本文件目录的路径；
  指向导出范围之外的软指针被清空（`knowledge_objects.source_id`/`source_candidate_id`、
  `knowledge_source_facts.global_object_id`、`knowledge_source_fact_backfills.after_object_id`、
  `knowledge_relations.source_id`、`knowhow_tables.hidden_source_id`）；来源已不存在的附件连同文件
  一起丢弃；成员对象不在导出范围内的成簇行丢弃。报告逐项列出条数。挂载边不随文件走，manifest
  只记录条数。
- **`--no-vectors`** 让四张向量表为空（`vectors_included=false`）；问题向量（`chunk_questions.vector`，
  非空列）照常携带。manifest 按 embedding 工作负载记录所绑模型的协议与名称、`EMBED_DIM` 和
  `float32-le`，未绑定的记 `null`，供导入端判断向量能否沿用。
- **原子落盘。** 先写唯一命名的 `<out>.<随机串>.part` 并 fsync，再用硬链接发布（`<out>` 已存在则失败；不支持
  硬链接的文件系统先以 `O_EXCL` 占住 `<out>`，改名失败时再删掉这个占位文件）；发布后对目录 fsync，`manifest.json`
  是最后一个条目，失败时删掉 part 文件。已存在的输出文件绝不覆盖，两个导出写同一路径也不会互相破坏：后完成的
  那个失败。
- **残留的 part 文件。** 被直接杀掉（SIGKILL、OOM）的导出来不及删除自己的 `<out>.<随机串>.part`。下一次导出到
  同一路径时，超过一小时的这类文件会作为警告列出（`--json` 报告里是 `stale_part_files`），但不会自动删除——
  其中可能有正在进行的导出；确认没有导出在写这个路径后手工删掉。
- **多本导出**按顺序进行、遇到第一个失败即停；已写好的文件保留，`--json` 无论成败都输出
  `{"exported": [...], "failed": [...]}`。
- **`inspect`** 只读文件本身：按读取端上限检查 zip 目录（条目数、解压总量、单条压缩比、JSONL 单行长度，
  具名常量在 `app.domain.notebook_archive`）、条目名白名单（拒绝绝对路径、`..`、反斜杠、重名、加密或
  非普通文件条目）、manifest 字段与格式版本（更新的版本被拒绝），以及每张表和每个文件的大小、sha256
  和行数。

退出码：0 成功；1 文件校验失败或导出失败；2 参数错误、笔记本不存在或输出已存在；3 库不是本构建的
schema。

## 笔记本单文件导入

`scripts/cli.sh notebook import` 把一个 `.snbk` 文件变成本部署的一本**独立的新笔记本**：全新的 id，
归 `--owner` 所有，与他自己的笔记本一样可编辑，与导出的那本此后毫无关联。同一个文件可以导入
多次，每次都是另一本笔记本。与[跨环境笔记本同步](#跨环境笔记本同步)的区别：同步保留源 id、按
用户名映射、目标端成为只读镜像（`notebooks.sync_origin`），下一个包会刷新它；导入从不设置
`sync_origin`、从不沿用 id、也不会被刷新。Memory、成员、授权、分享链接和挂载边都不在文件里，文件也
无法指定其中任何一项（导出时去掉的挂载边只计数）。

```bash
bash scripts/cli.sh notebook import ./nb-a.snbk --owner alice --dry-run           # 只预检 + 预演，不写入
bash scripts/cli.sh notebook import ./nb-a.snbk --owner alice --confirm-service-stopped --json
bash scripts/cli.sh notebook import ./a.snbk ./b.snbk --owner alice --confirm-service-stopped
bash scripts/cli.sh notebook import ./nb-a.snbk --owner alice --name "导入的副本" \
  --reembed skip --rebuild-scale skip --confirm-service-stopped
```

- **走维护仓库写入。** schema guest（不迁移、不 seed；库不是本构建的 schema 时退出码 3），持全库运维
  锁。PostgreSQL 上要求 `--confirm-service-stopped`，与批量导入工具同一口径：先停 API 与所有后台写入
  方。`--dry-run` 只读（不取锁、不需要确认）。
- **写入前先预检。** zip 目录与条目名（不许绝对路径、`..`、反斜杠、重名、链接、加密条目、压缩炸弹）、
  manifest 与格式版本（更新的版本拒绝）、每张表和每个文件的大小、sha256 与行数、恰好一本笔记本、每个
  列名都是本库有的普通标识符（本库没有的列会被拒绝：导出端版本较新，请先升级本部署），以及携带的文件
  路径（在大小写不敏感或 Unicode 归一化的文件系统上会撞名的两条路径拒绝），以及服务路径因「本部署只会存成
  一种形状」而直接信任的值：附件的 MIME 类型不是附件路由会内联返回的图片类型之一，或来源链接不是 http(s)
  地址时，整份文件拒绝。
- **严格引用。** 结构列指向文件里没有的行时整份文件拒绝（「文件内容不完整」）——导出端已清掉所有越出
  闭包的指针，这只会发生在不完整或被改过的文件上。存储的 JSON（payload、evidence、元素 id、元素的附件
  id）里指向不存在之物的 id 置空并计数；所属来源不在文件里的附件连同文件一起丢弃并计数。表示「谁拥有或
  编辑了它」的列改为导入者：笔记本的所有者、对象类型/Knowhow 表/附件的创建者、Knowhow 代码的最后编辑者
  （`updated_by`）；`sources.uploaded_by` 与 `sources.agent_profile_id` 清空（上传者为空即视为笔记本
  所有者，与复制一致）。导出时仍在解析或抽取的来源导入后为失败、需重新解析。JSON 列的值不是文本（导出端
  只写文本或 NULL）、JSON 嵌套超过 64 层或根本不是 JSON 时，整份文件拒绝。
- **向量。** 按 embedding 工作负载比较 manifest 的 `(model, dim)` 与本部署的绑定和 `EMBED_DIM`：一致
  就逐字节搬入（逐行核对为 `4 x dim` 字节），否则丢弃（用 `--no-vectors` 导出的文件视为「全部不一致」）。
  文档切块与 Knowhow 切块的向量分开判断（`chunk_embedding` / `knowhow_embedding`）。不能保留的问题向量
  （`chunk_questions`，NOT NULL）在发布前用 `chunk_embedding` 重新嵌入；该模型未绑定或调用失败时丢弃
  这些问题，并让对应切块重新进入问题索引。
- **对象类型：本部署没有定义时，以源端实际生效的定义为准。** 图谱用到而本部署没有的全局自定义类型，建成
  本笔记本自己的类型，并替换掉本笔记本里同类型的 `proposed` 行（报告记为 `proposals_superseded`：提议
  只是待审，源端实际用的是全局定义）。本部署已有的类型以本部署的定义为准；本地 active 或 disabled 的行
  遮蔽全局定义，原样保留；全局类型本身只是 `proposed` 的，在源端从未生效，不创建（`skipped_proposed`）。manifest
  把同一类型列出两次时整份文件拒绝。
- **概念簇保持原来的种子空间。** 文件记录簇所在的种子空间（`kg.concept_seed_version`），导入后记到新笔记本
  上（与复制相同），新材料才能与携带来的概念正确归簇。没有这个字段的旧文件，簇的种子空间未知：笔记本
  以「待重建」开始，报告注明 `seed_space_unknown`。
- **发布后同步执行：** 先把每张 Knowhow 表重新投影一遍，再跑报告列出的重新嵌入腿（`notebook-reembed`）。
  报告列出导入写了行的每一条腿（切块、元素、对象、关系；Knowhow 表算切块、对象、关系三条，因为投影会重建
  它的对象和边、给源端从未投影过的单元格新建切块，保不住向量时这些都没有向量），不看向量判定：模型一致的
  文件也可能缺源端当年没算出来的向量。每条腿只补存储里仍然缺的，所以向量齐全的笔记本不会调用模型；
  `not_needed` 表示笔记本里没有任何一条腿要嵌入的行。`--reembed skip` 留给之后再跑（报告列出这些腿）。然后在 `--rebuild-scale auto` 且重新嵌入成功或无需重新嵌入时，于 PostgreSQL 上全量重建 scale
  索引（与 `sync import` 一样先核对迁移台账，再走 `scale_build_cli.run_build`）；向量没补齐时建出的索引
  不完整，所以重新嵌入被跳过或失败时 scale 记为 `skipped:reembed_not_done`。SQLite 记为跳过。
- **失败零残留。** 发布之前，导入写在一条 `status='importing'`、`sync_origin` 为空的隐藏行后面，
  `updated_at` 就是心跳。这一行在写第一个文件之前就提交；读每一页、写每个文件、问题重新嵌入的每批之间
  以及校验前后都会刷新心跳（最多每 30 秒一次），所以只有某一步本身超过 `NOTEBOOK_IMPORT_STALE_SECONDS`
  时，下面的收割才可能收掉一个仍在进行的导入——它随即报错退出、不留任何东西。任何失败都会删掉它写的行和它新建的两棵目录：笔记本在复制上限
  （`NOTEBOOK_COPY_MAX_ROWS` / `NOTEBOOK_COPY_MAX_SNAPSHOT_ROWS`）以内时一个事务删完，超出时交给分批的
  删除作业。导入进程被杀时隐藏行会留下；下次服务启动时，心跳早于 `NOTEBOOK_IMPORT_STALE_SECONDS`
  （默认 3600）的这类行交给删除作业收割。正在同步导入的镜像（`status='importing'` 且 `sync_origin`
  非空）永远不会被碰。

退出码：0 全部文件导入完成（重新嵌入或 scale 的问题只报告，导入本身已完成）；1 某个文件被拒绝或因任何
原因导入失败（该文件什么都不留；不是拒绝时错误只给出异常类名）；2 参数错误、用户不存在或缺 `--confirm-service-stopped`；3 库不是本构建的
schema；130 被中断（Ctrl-C）。多个文件按顺序导入，遇到第一个失败即停；`--json` 在任何情况下都输出
`{"imported": [...], "failed": [...]}`，不含连接信息。

**Ctrl-C。** 笔记本发布之后（Knowhow 投影或重新嵌入期间）被中断：笔记本与它的回执都保留（重跑这个文件会
再导入一本）；回执里重新嵌入记为 `interrupted`，并列出补齐剩余向量的命令（切块、元素、对象用
`scripts/cli.sh batch embed --notebook-id <id>`，关系用 `scripts/cli.sh kg backfill-relations <id>`，两者都
只补没有向量的），投影被打断的表记为投影失败（在表内重建投影即可），本次运行的任何笔记本都不建 scale 索引
（记为 `skipped:interrupted`，附建索引命令），后续文件不再导入，所有回执照常输出（人读格式与 `--json`）。
发布之前被中断：该文件什么都不留（导入会补偿），它之前那些文件的回执照常输出。

## 演示文稿生成作业

演示文稿作业使用单 API 进程。状态和工作文件位于
`<storage>/presentations/<notebook_id>/<presentation_id>/`。服务启动时会将中断的大纲规划及
初次绘制作业标记为失败，将中断的单页和框架调整恢复到原成品。离线工具打开仓库时保留演示文稿作业状态。
已保存的大纲仍可在重启后确认。通过演示文稿删除接口可清理单个作业及其文件。永久删除笔记本会取消其中正在运行的
演示文稿作业，在工作线程退出后清理该笔记本的文稿目录。参见[演示文稿 API](./product-and-api_zh.md#从问答回答生成可编辑演示文稿)。

## 网页导出与导入作业

库主在浏览器里导出、任何登录用户在浏览器里导入（契约见
[产品参考](./product-and-api_zh.md#笔记本导出与导入snbk)）；两者都作为作业跑在 API 进程里，受
`NOTEBOOK_TRANSFER_WEB_MAX_MB` 约束（见部署参考）。用的是与上面 CLI 相同的归档格式和同一个导入器；网页导入与
在线服务并存运行（不需要 `--confirm-service-stopped`），所以超过网页上限的笔记本走 CLI。

**状态只在这一个 API 进程里。** 作业注册表、一次性下载票据与每人的作业名额都在内存里；每个作业另有
一份 JSON sidecar。不加表、零迁移。第二个 API 进程既看不见另一个进程的作业，也认不得它的票据：只跑一个。工作在
重活池里执行（受 `BACKGROUND_MAINTENANCE_CONCURRENCY` 约束），诊断里的名字是 `notebook-export-<job>` 与
`notebook-import-<job>`；导入的重新嵌入是下文的 `notebook-reembed` 作业，由名为
`notebook-transfer-watch-<job>` 的线程等待，最长等待时间见产品参考「读懂一次成功的导入」；超过就把重新嵌入记为仍在运行，不请求索引。日志
（`silicon_notebook.notebook_transfer`）只记作业 id、笔记本 id 与异常类名；下载与上传请求的 query 从不进日志。

**文件，位于存储根目录（`SILICON_NOTEBOOK_STORAGE_DIR`，默认 `.local/storage`）下：**

```text
transfers/jobs/<job>.json                 每个作业一份 sidecar（状态、阶段、id、报告、错误）
transfers/exports/<job>.snbk              完成的导出，保留到作业过期
transfers/exports/<job>.snbk.<random>.part   正在写的导出（写完以改名发布）
transfers/imports/<job>.upload.part       正在接收的上传
transfers/imports/<job>.snbk              已接收的上传，导入结束即删除
```

上传文件在导入结束后一律不保留，不论结果。磁盘按每人「每个可同时进行的作业一个网页上限大小的在途文件」（每人上限见产品参考）加「保留到过期的已完成导出」
估算（每人每本一个：同一本较新的导出会取代较旧的）。

**过期清理。** 已结束的作业——记录、sidecar 与导出文件——保留 `NOTEBOOK_TRANSFER_TTL_SECONDS`。
每次读取（一个作业、列表、铃铛、票据）都把过期作业整个删掉——记录、sidecar、票据与它自己的文件——但不扫描目录；清理——服务启动时、每次建作业时、以及为下一个到期作业设定的那一个过期定时器——还会
删除 `transfers/` 下没有作业认领、且这么久没被写过的文件（被杀掉的导出留下的 part 文件、请求中断的上传）。服务
启动时没有作业认领的文件一律立刻删除，因为此时不可能有人还在写它。这三个目录里的东西都不需要手工删；也不要往里
放别的文件，清理会把它们删掉。

**重启恢复。** 服务启动时加载全部 sidecar：

- 原本 `queued` 或 `running` 的作业判为失败：`export_interrupted`、`import_interrupted`（导入尚未发布，什么都
  不留），或在数据库表明笔记本已发布（行存在且不再是隐藏的 `importing` 占位行）时记为
  `import_followup_interrupted`——那本笔记本保留、归导入者；作业的文件删除；
- 文件已经不在的已完成导出直接丢弃；其余已结束的作业保留到过期；
- 启动日志写 `startup: marked N interrupted notebook transfer job(s) failed`。

发布之前被杀掉的导入会留下它的隐藏占位行；与 CLI 一样，它在某次服务启动时、心跳早于
`NOTEBOOK_IMPORT_STALE_SECONDS` 后被收割（`startup: handed N abandoned notebook import(s) to the delete job`）。
重启早于这个时长时，它会隐藏到之后的某次启动；用户永远看不到它。

**补完后续没有完成的导入。** 有四种情况会让一本已发布的笔记本缺东西，再导入一次文件都补不上（只会多出一本）：

- **`import_followup_interrupted`**（发布之后重启）或 **`import_followup_failed`**（发布之后作业自己的运行遇到意外
  错误）：作业失败；重新嵌入没有（再）提交，没有请求 scale 索引，Knowhow 投影也可能被打断。
- **`succeeded` 的导入，`reembed.state` 是 `failed`**（运行失败或没能提交）或 **`running`**（作业等待结束时仍在跑）：
  `index` 是 `skipped`。`running` 的那次运行可能自己跑完，修复前先看 H4/H5。
- **`succeeded` 的导入，`index.state` 是 `failed`**：向量齐了，scale 索引请求失败。
- **`succeeded` 的导入，`report.projection_failures` 非空**：这些 Knowhow 表没有重新投影（导入面板会说出张数）。

这几个字段怎么读见产品参考「读懂一次成功的导入」。要么库主删除这本笔记本、重新导入文件（失败作业的提示文案建议的
做法），要么只补缺的，按下面的顺序：

1. **Knowhow 表**：`projection_failures` 里列出的表（后续失败或被打断时是全部表），在「Knowhow 表」里逐张打开、点
   「重新同步」（`POST /api/notebooks/{id}/knowhow/{table_id}/reproject`）。先做这一步：投影会重写表的边，连带删掉
   它们的向量。
2. **向量。** 笔记本「看板」的「来源状态」→「补齐向量」（`POST /api/notebooks/{id}/backfill-vectors`）在服务运行时
   补段与内容块的向量；知识对象与关系的向量用 `scripts/cli.sh batch embed --notebook-id <id>` 与
   `scripts/cli.sh kg backfill-relations <id>` 补（就是 CLI 导入被中断时列出的那两条命令；两者都只补没有向量的，在
   PostgreSQL 上都是离线维护工具，需要停服并带 `--confirm-service-stopped`）。体检 H4/H5 会显示还缺什么。
3. **scale 索引**，向量补齐之后：笔记本的检索索引重建，或 `scripts/build_scale_index.py build --notebook <id> --full`。

## 补齐笔记本缺失的向量（`notebook-reembed`）

`app.services.notebook_reembed` 补齐一本笔记本缺的向量，分四条腿依次执行：chunk、元素、知识对象、
关系。每条腿只嵌入没有向量的行，所以对一本向量齐全的笔记本跑一次不会调用模型。两个入口用它：

- **`POST /api/notebooks/{id}/backfill-vectors`**（体检 H4/H5 的修复按钮）照旧在 KG 作业池里跑
  chunk 与元素两条腿：逐来源持该来源的分块锁，结束时刷新一次 H4/H5。
- **`notebook-reembed` 后台作业**（重活池，受 `BACKGROUND_MAINTENANCE_CONCURRENCY` 约束；诊断里的
  名字是 `notebook-reembed`）可跑任意几条腿。它没有自己的按钮：笔记本导入在发布一本归档向量与本部署
  embedding 模型不一致的笔记本之后跑它的腿（CLI 同步 `.run`；网页导入 `.submit` 提交）。

需要知道的行为：

- **同一本笔记本同时只有一个作业。** 两个入口共用一把进程内守卫。作业进行中再来的请求并入它，
  而不是另起一个：当前这一轮还没开始的腿覆盖它；其余的腿（已在发现中的，或作业本来不跑的）
  在作业结束前再跑一轮，可能跑在另一个入口的池上。守卫与作业记录只在 API 进程内，重启即丢
  （重跑是安全的）。
- **Knowhow 表用它自己的模型，且只写向量。** 表格的 chunk 属于 `knowhow_embedding`，chunk 腿
  从不用 `chunk_embedding` 嵌入它们（修复按钮以前会这么做）。它在该表的投影锁下按
  `embed_batch_size` 成批补齐缺向量的 chunk，别的什么都不改写：不重新投影该表，所以表的图谱
  对象、边及其向量、统一图状态和各行的投影状态都不变。离线 `embed --missing-only` 同样如此。
- **写入了对象向量的一轮会把统一图标记为过期**，下一次统一图重建不会因计数未变而跳过。
- **只计可嵌入的行。** 空白 chunk、没有 payload 文本的对象、没有文本的关系永远不会有向量，
  因而从不被计为缺失；体检 H4 用同一条空白 chunk 规则。H4 也不计已无表引用的 Knowhow 隐藏
  来源（删表过程中崩溃留下的）：它不可达，也没人去补。
- **修复按钮只受理补得了的缺口。** H4 把文档 chunk 和 Knowhow chunk 合在一起计；
  `chunk_embedding` 与 `knowhow_embedding` 只绑定了一个时，只有缺口属于那一类才受理。
- **管线切换会中止这一轮。** 每条腿开始前、每把来源锁里、chunk 腿的 Knowhow 一半开始前、每把
  Knowhow 表锁里都会检查索引管线门；门拒绝时作业失败、不再写入任何东西、守卫释放。
- **补齐从不覆盖更新的向量。** 对象和关系的向量只在该行仍是嵌入时的内容、且还没有向量时才
  插入；Knowhow chunk 的向量只在该 chunk 仍是嵌入时的文本时才写入（判断与写入都在同一条语句
  里）。模型计算期间落地的编辑重嵌或重建保留它自己的向量，这样的行也不算缺失：KG 腿和
  Knowhow 那一半在这一轮之后从存储里读出还缺多少。
- **失败留在作业内。** 工作负载未绑定的腿报告为跳过（chunk 腿只缺两个工作负载之一时，跑另一半
  并写明缺的是哪个）；模型批次失败时这些行仍缺向量，该腿标记为未完成；读取失败则该腿失败；
  异常记在 `silicon_notebook.backfill_vectors` 日志下。无论哪种，已写入的都保留，下一次运行
  接着补其余的。

## PostgreSQL notebook-aware 词法索引

PostgreSQL 词法 SQL 始终带 `notebook_id`，但旧的单表达式 trgm 索引无法在索引访问阶段利用
这条边界。大共享表上的常见词会先形成全局 bitmap，直到 heap recheck 才丢掉绝大多数行。
两条运维索引用 `btree_gin` 把 `notebook_id` 放到前缀：

- `idx_knowledge_objects_nb_name_trgm`：对应有效 knowledge object 的 name 谓词；
- `idx_chunks_nb_text_trgm`：对应 chunk text。

热路径修复批 2 的 payload 索引（`idx_knowledge_objects_nb_payload_trgm`，迁移 0042 /
`scripts/build_hotpath_indexes.py`）出于同一理由采用同一复合形；热路径修复批 4 的三条
来源检索索引同理（`idx_sources_nb_title_file_trgm` 带两个 trgm 键 `lower(title)` 与
`lower(file_name)`，让两条 `LIKE` 腿的 `OR` 能对同一条索引做两次扫描再 BitmapOr；另加
`idx_source_authors_nb_name_trgm` 与 `idx_source_paper_meta_nb_ptitle_trgm`，迁移 0048）；批 8 的
`idx_sources_nb_summary_trgm`（`find_sources` 的摘要腿）同形，但没有迁移，只有热路径构建脚本
`--apply` 建过才存在，没有它查询照样正确（实测与约为堆 1.7 倍的体积见
`docs/superpowers/plans/2026-10-28-find-sources-measurement.md`）。
它们都走 `docs/deployment-and-configuration_zh.md` 记录的热路径通道，不经下面这个脚本。

看这几条 trgm 索引的计划前，有两件事值得先知道，都已实测并登记在
`0048_source_search_trgm_indexes.sql` 头注释里。

其一，`pg_trgm` 对短于 3 个字符的检索模式提取不出任何 trigram 键，所以 1~2 字符的 needle
会退化成「本 notebook 的全部行」（只剩 `btree_gin` 的 `notebook_id` 键）加一次 heap recheck。

其二，也是更常见的误判来源：**刚灌完数据就看起来「没走 GIN」，多半不是 planner 嫌它不好。**
GIN 默认开 `fastupdate`，新插入的条目先落在未建索引的 pending list 上，而 planner 会为扫描
这份 pending list 计入代价——在 `CREATE INDEX` 之后大批入库、恢复备份、或基准测试自己灌数据
之后，这笔附加代价会把估算抬高约十倍，PostgreSQL 于是改选顺序扫描或 `notebook_id` 前置的
普通 btree。3 万 source 语料上 `VACUUM` 前后实测：`lower(title)` 那条 arm 从顺序扫描
（代价 1379）变成复合 GIN（85.52）；`title OR file_name` 从 `idx_sources_notebook_status`
（1501）变成对复合索引两次扫描再 BitmapOr（170.80）；论文标题腿从 `idx_source_paper_meta_nb`
（740.55）变成它自己的 GIN（85.38）。对相关表做一次 `VACUUM` 把 pending list 并进索引树，
三条计划就都翻到预期索引；autovacuum 自己也会到达同一状态。所以在新灌数据的库上建完这些索引后，
先 `VACUUM`（或等 autovacuum）再判断计划；若希望永久免掉这笔附加代价，可以用
`WITH (fastupdate=off)` 建索引——迁移里的同名先存索引校验刻意容忍这个 reloption。

**概念排行覆盖索引。** 第 11 批可选覆盖索引 `idx_knowledge_objects_rank_recount` 服务概念排行的 Q 路径成员重算。 它只在 `scripts/build_hotpath_indexes.py --apply` 时构建，没有正式迁移；未建时计数仍正确。 设计 §16 的最坏重算实测从 0.27–1.23 s 降至约 0.14 s，索引体积约为主键索引的 2 倍。 收益依赖 visibility map 与及时 vacuum，未满足时 index-only scan 仍需访问堆；每次写入 大表也多维护一个索引，增加写放大及存储。未建索引的冷读更容易触及重算预算，部分结果 通过覆盖标记披露；收益不是每个部署的时延保证。

从仓库根先只读检查，再在受控的低流量时段执行：

```bash
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py
PYTHONPATH=backend python scripts/build_postgres_retrieval_indexes.py --apply
```

数据库 URL 只从 `DATABASE_URL` 读取且不会打印。apply 使用专用连接取得 session advisory
lock，安装/校验 `public.btree_gin`，逐条执行 `CREATE INDEX CONCURRENTLY`，使用短 lock timeout，
并为建索引关闭 statement timeout。读写可继续，但构建仍可能消耗大量 CPU、I/O、临时/空闲磁盘、
WAL 和副本带宽；先确认当前备份和磁盘容量，并独立监控：

```sql
SELECT pid, relid::regclass, index_relid::regclass, phase,
       blocks_done, blocks_total, tuples_done, tuples_total
FROM pg_stat_progress_create_index;
```

中断后可安全重跑：已完成且定义正确的索引会跳过；本工具留下的 invalid 工件会 concurrent drop
后重建；仍需 extension/index 权限，遇到同名但定义不同的有效索引会 fail closed，不会覆盖。
成功后再次运行只读检查，并对代表性的短/常见词、长/稀有词执行
`EXPLAIN (ANALYZE, BUFFERS)`，确认 planner 选择新索引。

默认保留旧全局 trgm 索引，作为性能回退安全网。只有两条新索引都验证成功，且已确认线上版本的
相应词法查询全部带 notebook scope 后，运维方才可选择 `--apply --drop-legacy`；工具会先验证
两条替代索引再删除，以降低 GIN 写放大，但这不是获得读路径收益的前提。重建或删除这些索引只会
改变 planner 路径，不改 SQL 谓词、similarity 分数、候选 limit 或排序；PostgreSQL conformance
测试必须证明检索结果逐项一致。

### 深度报告中的有界 chunk FTS

上面的复合 chunk GIN 仍是普通 Ask、精确定位/回退、notebook 搜索和质量回滚路径的必需索引。
反复 FTS 超时时不要把全局 `POSTGRES_STATEMENT_TIMEOUT_SECONDS` 调大：那只会让每个失败探针
等待更久。PostgreSQL 通用 chunk 词法调用使用自己的 savepoint 级
`POSTGRES_CHUNK_FTS_TIMEOUT_SECONDS` 预算（默认 3 秒；2026-09-14 之前是 1 秒，正压在语料门控后
7k chunk 探针实测 0.96s 的尾部上，生产一周 283 次探针超时 34 次）；`QueryCanceled` 时只回滚到该
savepoint，首次超时会为当前 retrieval run 的该 notebook 打开熔断，后续通用调用不再发数据库
语句，已经在飞的调用不做强制取消。精确短语/标识符定位是独立通道，绝不进入该熔断。
带来源范围的探针以不预备的方式绑定来源清单，每次执行都按真实清单规划；在更早的版本里，
同一探针在池化连接上约从第 11 次执行起会漂到 generic plan，大库上会周期性地超过这个预算。
因此仍然反复出现的超时来自查询本身（词项、三元组索引或负载），不是计划缓存。

不可变 chunk ANN source sidecar 覆盖完整冻结授权范围时，深度报告 planning/generation 默认跳过
逐自然语言 query 的通用 FTS union；普通 Ask 仍保持 ANN∪FTS。冻结范围混有已索引与等待 fold
的来源时，保留 ANN 核，只给 sidecar 中缺失且已授权的来源补词法检索。没有 producer scope 的
报告调用会先冻结「可见来源 + 当前 actor 自己的隐藏来源」，每库每 retrieval run 只读取一次，
并把同一 ceiling 统一施加到 ANN、有界 FTS、暴力回退、hydrate、delta FTS 与可选候选贡献器。
报告期间即使索引 reload，也不能扩大这份冻结全集。授权探针失败会让该库本轮检索 fail closed
为空，并且只发无正文诊断；绝不把 ANN 扩大或落入无 scope FTS。不可变 source-code/filter 计划按
索引代际与 run scope 只构建一次，不再每 leaf 扫描整份 row sidecar。sidecar 中没有、但本身也没有
chunk 的空来源不会触发 delta FTS；报告每个 leaf 都会重查这些来源是否已有 chunk，因此即使独立的
KG mutation-version bump 失败，已经提交的 chunk 也会在同一 run 内变得可见。所有词法调用仍受
上面的私有 timeout 与熔断保护。
该补偿恢复的是 sidecar 缺失来源的词法可见性，不是对已索引来源内部变更或无词面重合
delta 的语义强一致；这些内容仍须完成 fold 或开启 `SCALE_SEARCH_INCLUDE_DELTA=true`。可设
`CHUNK_FTS_WITH_ANN_ENABLED=true` 做 A/B 或恢复报告的完整词法补召回；ANN 不可用时，跑在**大库**
（`copyable=false`）或整库 chunk 数超过 `CHUNK_BRUTEFORCE_MAX_CHUNKS` 的库上的报告 run 仍用有界
FTS fail-open 回退——这把守卫是**库**的属性，与本次 run 的来源范围无关。跑在小库上的报告 run
走的是有界暴力向量路径（按允许来源取 chunk 行，向量取缓存的整库矩阵并在打分前掩码到这些
chunk 上），所以 `chunk_bruteforce_skipped(large_library_no_ann)` 出现在小库上是需要排查的信号，
不是预期回退。处置前先读这条事件的 `reason`：联邦 chunk 腿对**大参考库**只借用已常驻的索引，
暖索引不在场时它当场降级为有界 FTS 并发 `chunk_bruteforce_skipped(peek_no_warm_ann)`——每个
子查询一条，而那个库的 scale 索引可能完全健康，只是没进常驻位。只有 `large_library_no_ann`
才意味着「去建 scale 索引」；`peek_no_warm_ann` 的条数由 `SCALE_IDX_CACHE_MAX_LARGE` 的常驻
预算和笔记本挂了几个大参考库决定，本身不是缺陷。`scripts/diag_slow.py` 把这两种原因分桶统计。
冻结的全选来源清单在 sidecar 证明全部索引 source code 均获允许时，
也不再支付 HNSW Python filter callback；只要出现未知或未授权 code，就继续走过滤/按范围路径。

诊断时用无正文耗时事件，不要再把旧聚合字段当成纯 ANN：`site=chunk_scale_index` 给出
`scale_index_load_ms`；`site=chunk_ann` 拆出 `ann_prepare_ms`、`ann_open_ms`、`knn_ms`、
`delta_ms`、`lexical_prepare_ms`、`chunk_fts_ms`、`hydrate_ms`、`score_ms`，以及固定枚举的
`lexical_mode`（`report_ann_only`、`report_delta_fallback`、`report_quality_union` 或
`non_report_union`）；`site=_retrieve_scored` 给出宽口径
`candidate_ms` 以及 `scale_index_ms`、`kg_ann_ms`、`kg_lexical_ms`。retrieval-run 汇总另含
`chunk_fts_timeouts` 与 `chunk_fts_circuit_skips`。这些事件还携带兼容的 `stage` / `latency_ms`
字段（`chunk_scale_index`、`chunk_ann`、`chunk_fts` 或 `kg_candidates`），因此
`diag.py slow` 与 `diag.py latency` 都会聚合它们。

单库 ANN∪FTS 联合检索里词法半发生非超时失败时，发一条 `ask_stage` 事件（`stage=chunk_fts`、
`site=chunk_ann_union`、`status=failed_open`，带 `notebook_id`、`lexical_mode`、`recall_role`
与异常类名 `error_type`，不带异常消息）。该事件不带 `latency_ms`，不进延迟聚合；它叠加在叶子
自己那条 `site=chunk_fts`、`status=failed_open` 的耗时样本（叶子查询本身抛错时才有）之上，用
独立的 `site`，免得 `diag_retrieval_latency.py` 把叶子失败计两次。`recall_role=supplement`
表示 ANN 已覆盖全部在范围来源：它们的语义候选不受影响，所以不记 model_error、不上横幅。
`recall_role=sole` 表示范围里还有尚未进入向量索引、可选的 delta 暴力补召回也没取回语义候选
（覆盖只按实际取回 delta 行的来源算；缺 chunk 向量的新来源零行，仍算未覆盖）、只能靠词法召回的
来源：这一失败会让它们缺席，所以照旧记 `chunk_fts` model_error 并上横幅。`recall_role=unknown`
表示这次调用没带来源范围（报告运行之外的直接服务调用；HTTP 请求总会冻结出 `include` 范围），
ANN 跑全库、没有逐来源的覆盖规划，无法判断索引建好后有没有新加来源：按 `sole` 处理，照旧上横幅。

联邦「只借不加载」腿发出的
`chunk_scale_index` 事件额外带 `lane=peek`：它量的是一次字典查找而不是一次索引加载，所以
`diag_slow.py` 把它单列成 `chunk_scale_index(peek)` 一桶，不让它把常驻加载的分位拉向零。
部署后应验证：范围完整的报告 ANN 命中显示
`report_ann_only`，其 `chunk_fts_ms` 接近零；等待 fold 的来源显示
`report_delta_fallback`；一次 FTS 超时只花独立 deadline 而非 30 秒；readiness 已预热全部必需
scale index。

需要可 review 的子阶段分布时运行：

```bash
python3 scripts/diag_retrieval_latency.py --since 24
```

该命令纯 stdlib、只读，不连接产品数据库。它按最近已发布 scale manifest 的 `n_chunks` 给无正文
耗时事件分桶，输出 chunk FTS/ANN/KNN/索引加载和 KG 候选分段的 P50/P95/max，并把 retrieval-run
的 FTS timeout/熔断跳过按 Ask、报告 planning、报告 generation 分开计数。scale 工件不在
`.local/storage/kg_index` 时显式传 `--index-root`。manifest 规模不含水位后的 delta；没有可读
manifest 的事件进入明确的 `unknown` 桶，不能误判为小库。时间窗口扫描会先读最新文件；默认完整
解码所有可能与窗口相交的按日文件，并在解码前跳过更早的按日归档。若现场更看重诊断耗时而非完整
窗口覆盖，可用 `--max-input-mb N` 设置解码字节上限；若 `log_scan` 显示 matched 大于 retained，
应调高 `--max-events`。命中字节或记录上限都会明确报告 `truncated:true`。

### KG 词法补充的总预算与熔断

`POSTGRES_KG_LEXICAL_TIMEOUT_SECONDS` 默认 5 秒，属于部署高级调优（数值护栏见产品/API
参考「KG 词法补充预算」）；设为 `0` 恢复无预算基线。服务只在整库 KG ANN 已返回非空候选后
启用，且有效类型范围必须覆盖四种基础 KG 类型。来源或类型收窄、ANN 为空或缺失、大库仅词法兜底、关系端点探针以及精确定位均不读取、也不
打开这道熔断。SQLite 不启用此 PostgreSQL 优化。

全部词法 SQL 阶段共享一个单调递减的 deadline，后续阶段不重新获得完整预算。每条物理语句
在 savepoint 内只使用剩余预算，不放宽调用方已有的更严格超时；取消时只回滚本探针并恢复
连接设置。已完成候选阶段携带名称，在内存中有界评分，因此后续超时不需要再发水化查询，也
不丢弃已取得的命中。未完成的数据库语句不返回部分行。

首次预算耗尽会为当前 retrieval run 的该库打开独立 KG 补充熔断，之后符合条件的调用保留
ANN、跳过词法 SQL，已经在飞的调用允许安全收束。这道熔断与 chunk FTS 独立，并随本轮结束。
它限制的是补充数据库等待，不包括向量化、ANN 准备、连接池获取或整个问答耗时。有界的内存
评分和事务清理可能在 SQL deadline 后完成，不承诺整次调用的严格墙钟上限。

`stage=kg_lexical` 的 `ask_stage` 叶子事件记录 `ok`、`timeout`、`skipped_circuit_open` 或
`failed_open`、耗时、命中数和配置预算，不记录查询正文或候选身份。`retrieval_run_stats`
新增 `kg_lexical_timeouts`、`kg_lexical_circuit_skips`。现有
`scripts/diag_retrieval_latency.py --since 24` 按状态分开统计实际执行与跳过的耗时分布，
KG 熔断计数与 chunk FTS 分开汇总。
run 的超时计数按每库首次打开熔断计数，不是每个并发超时调用都加一；实际预算耗尽的调用数
应统计叶子的 `timeout` 事件。

上线后应比较可比问题的候选阶段/整题耗时、超时和跳过次数，以及代表性的标识符、引号短语、
中文术语回答。词法耗时下降或出现零毫秒跳过，不代表召回质量不变。若遗漏仅靠词法取得的
证据，应设零回滚，或在已验证的护栏内增加预算，不通过削减词项/候选配额掩盖影响。

### KG 词法自适应路由（`POSTGRES_LEXICAL_KNN_ENABLED`）

生产逐词项 plan 已证明，全局 GiST 不能一把梭覆盖所有词项。在抓到的 33 词查询中，26 个 CJK
三字词消耗约 28.5s（73.7%），通常只返回 0–1 行，却每词扫描 1–2s；54 字整句耗时 5.2s、触碰
约 33.1 万 shared buffers。`Rows Removed by Filter` 为零，说明慢在 GiST ordered scan 本身，
不是跨库后过滤。同一个 CJK run 走 notebook-scoped 非 KNN plan 只需约 2.8ms。反过来，常见短
Latin 词仍适合 GiST KNN（此前 910 万行实测 7.4s → 123ms）。

因此默认开启的路由保留全部召回词，只按词项选择访问路径：

- 含 CJK，或长度超过 `POSTGRES_LEXICAL_KNN_MAX_TERM_CHARS`（默认 32）的词项，绕开
  `<->` ordered KNN，走 notebook-scoped 拆分 trigram arm；
- 短、非 CJK 词项只有在未按来源收窄、库规模达到 `POSTGRES_LEXICAL_KNN_MIN_ROWS`、且精确
  GiST 形状可用时才进入 KNN；
- KNN 正常完成但页取不满时，复用已取得的全部 `%` 命中，只补查独立有界的 literal-ILIKE
  arm；并集去重后仍按 `similarity DESC, id COLLATE "C"` 取 top-k，保住仅 ILIKE 命中的
  结果，同时避免第二次 `%` 扫描。满页 KNN 与来源/viewer 限定的 legacy 路由不变。

短页结果等价性以稳定数据快照为前提：未达到配额的页已取尽 `%` 命中。并发写入可能使两条
语句之间的候选变化；复用会保留初次相似度读取，和既有满页 KNN 一样，不改变事务隔离级别，
也不改变下游权限检查与水化。短页复用本身不减少召回词项或候选配额；上文独立配置的补充
预算耗尽时，返回的已完成候选可能减少。

拆分路径把 `% OR ILIKE` 变为两个分别排序/截断的 arm，union 去重后再按原来的
`similarity DESC, id COLLATE "C"` 取 top-k。每个输入各取 top-k 一定覆盖二者 union 的 top-k，
所以它消掉 planner 的昂贵 BitmapOr，却不减召回、不改额度与最终排序。短 Latin KNN 的等相似度
并列抖动仍是已登记取舍，召回 A/B 仍须重复采样。每个拆分 arm 的物理计划仍由 PostgreSQL
选择：可以是既有 notebook-aware 复合 GIN，也可以是其他可用 bitmap 组合；应用保证的是避开
ordered KNN，不是强制某个索引。上线时用生产 `EXPLAIN` 验收实际 plan。

启用只需一条 additive 的 GiST 索引；可用性按**形状**探测，之前为 bench 建的同形索引直接
生效，不需要为命名重建：

```sql
CREATE INDEX CONCURRENTLY idx_knowledge_objects_name_knn_gist ON knowledge_objects
  USING gist ((((payload ->> 'name') COLLATE "C")) public.gist_trgm_ops(siglen=128))
  WHERE status != 'deprecated';
```

如果 `scripts/build_postgres_retrieval_indexes.py` 安装的复合 GIN 与上面的 GiST 都已 valid，本次
不需要新增索引；尤其不要为这次事故加复合 GiST，生产证据已排除 notebook 后过滤是主耗时。部署
新代码，保持 `POSTGRES_LEXICAL_KNN_ENABLED=true`，通常也保持最大词长默认 32。索引可用性按
物理表在进程期缓存；若确需删除 GiST，必须先关开关并重启，再删索引，否则缓存的 available 判定
会让查询退化为无索引距离排序，直至重启。

上线后运行 `python3 scripts/diag_retrieval_latency.py --since 5`。`_retrieve_scored` 组件会拆出
`kg_lexical_knn_ms`、`kg_lexical_legacy_ms`、`kg_lexical_short_fallback_ms`；路由汇总会统计总词项、
KNN 词项、直接 legacy 词项与短页回退词项，且不记录 query 文本或对象 id。对于上述生产形态，
CJK/长词应进入 `direct_legacy_terms`，KNN 耗时只剩短 Latin 探针，`kg_lexical_ms` 不应再跟着旧的
25–30s GiST phase 走。

短页复用后，`kg_lexical_short_fallback_ms` 记录仅 ILIKE 补查的耗时；
`kg_lexical_legacy_ms` 仍包含这段时间，不能再次相加。验收时应在可比负载下比较整个
`kg_lexical_ms` 与候选阶段延迟，不能只看回退耗时：初次 KNN 成本仍在，ILIKE 本身慢时也仍会
拖长补查。

## 用 MinerU 解析 PDF

PDF 解析与 GPU 解耦：后端本身不引入 torch，只有在配置 MinerU 时才调用它，否则回退到本地 PyMuPDF4LLM 版面/Markdown 解析（pypdf 只作解析器报错后的最后兜底）。

- **本机 / 无 GPU**：保持 `MINERU_MODE=off`，PDF 走 PyMuPDF4LLM，保留分页 Markdown、标题、阅读顺序和重建表格，不依赖远端服务。
- **GPU 部署机（推荐 HTTP 服务）**：把 MinerU 作为独立服务运行，让后端指向它：

  ```bash
  pip install -U "mineru[all]"      # 在 GPU 机器上
  mineru-api --host 0.0.0.0 --port 8000
  ```

  然后在后端设置：

  ```text
  MINERU_MODE=http
  MINERU_API_URL=http://<gpu-host>:8000
  MINERU_BACKEND=pipeline
  MINERU_FORMULA_ENABLE=true
  MINERU_TABLE_ENABLE=true
  MINERU_TIMEOUT_SECONDS=600
  ```

- **同机 Python API**：如果 `mineru` Python 包与后端装在同一台机器，可改用 `MINERU_MODE=cli`（无需 `MINERU_API_URL`）。这个模式会在隔离子进程里调用 `mineru.cli.common.do_parse/read_fn`，不会调用 `mineru` shell 命令；因为部分 MinerU 版本的 CLI 会自行拉起本地 API server，长文档场景下更容易卡住。

- **远端 VLM 推理服务器**：若只想把 VLM 模型卸载到一台独立的 vllm/sglang 服务器（而非整套 `mineru-api`），用 client 后端并指向该服务器：

  ```text
  MINERU_BACKEND=vlm-http-client        # 或 vlm-sglang-client
  MINERU_VLM_SERVER_URL=http://<vlm-host>:30000
  ```

  `http` 与 `cli` 两种模式都生效；非 client 后端会忽略该 URL。

- **Apple Silicon 本地（MLX，离线）**：Apple Silicon 的 Mac 没有 NVIDIA GPU，但可用 MLX 加速 MinerU，因此本地也能跑同质的高保真解析：

  ```bash
  python -m pip install -U "mineru[core]"
  mineru-models-download -s huggingface -m vlm     # 一次性(~GB)；HF 慢可用 -s modelscope
  ```

  然后在本机 `.env` 写：

  ```text
  MINERU_MODE=cli
  MINERU_BACKEND=vlm-auto-engine     # Apple Silicon 上走 MLX
  MINERU_PARSE_METHOD=auto           # 如需对齐手工 MinerU 结果，可改 txt/ocr
  MINERU_LANG=en                     # 可选；已知 PDF 语言时建议设置
  MINERU_MODEL_SOURCE=huggingface
  MINERU_TIMEOUT_SECONDS=1800        # 本地 VLM 跑完整论文可能超过 10 分钟
  ```

  `.env.example` 默认仍保持 `MINERU_MODE=off`，让其他环境默认离线安全。

**URL 来源（「添加链接」）优先用本地 MinerU。** 只要配置了本地 MinerU 服务（`MINERU_MODE=http`/`cli`），公开 PDF 链接就由本地解析：后端下载后走与文件上传相同的「本地 MinerU→PyMuPDF4LLM」路径。为防 SSRF，下载器会校验初始地址和每次重定向，拒绝 localhost、私网、link-local 与保留地址——例外是 origin 已列入部署的 `URL_IMPORT_TRUSTED_PROXY_HOSTS` 受信代理白名单的 URL（见部署文档；默认空）；其余内部文档请改用文件上传。`MINERU_API_TOKEN` 云端（mineru.net）只在未配置本地 MinerU 时使用——一旦走本地，绝不会再静默调用云端。添加链接需要本地 MinerU 或云端 token 二者其一。文件上传遵循同一条规则：本地 MinerU 未配置、仅配置云端 token 时，上传文件经同一云端 v4 路径解析（含图片、公式、表格）——但只对 MinerU 真能解析的后缀（`.pdf`、`.docx`、`.pptx`、`.xlsx`、`.xlsm`）发起。其余格式（`.md`、`.csv`、纯文本与 Markdown `.zip` 压缩包）一律本地解析、绝不出网：ZIP 仍存为一个来源，后台按每个 Markdown 成员解析相对图片路径、把命中图片写入来源资产，且从不解压到宿主文件系统。把这些格式上传 mineru.net 等于把用户内容外发给一个根本解析不了它的第三方。自建 HTTP 与云端传输会按 `MINERU_MAX_RETRIES` 重试瞬态失败（默认首次后再试 2 次）；URL/文件云解析最终失败或没有可用元素时，后端会下载/打开 PDF 并用 PyMuPDF4LLM 完成本地解析，只有该解析器自身失败时才最后回落 pypdf。

MinerU 输出会映射为结构化 `SourceElement`：公式→`formula` 元素（保留 LaTeX），表格→`table` 元素（HTML 存入 metadata），标题保留层级；PyMuPDF4LLM 的分页 Markdown 也会转换到同一套标题/段落/表格元素模型。Office 兜底同样映射到这套模型，且是分级的：DOCX 先试 mammoth（Word 样式→语义化 HTML→标题/段落/表格元素，保留 `table_html`），失败才用 python-docx 的拍平抽取；PPTX 先试 python-pptx（幻灯片文本、幻灯片表格、图表标题、组合形状、演讲者备注），失败才用原始幻灯片 XML 抽取——后者只看 `p:sp` 形状，幻灯片表格和图表此前整块丢失。两条兜底都会把 Office 公式（OMML）转成 LaTeX：独立公式成 `formula` 元素、行内公式以 `$…$` 留在文本里（细节见 [来源上传与解析](./product-and-api_zh.md#来源上传与解析)；已入库来源需重新解析才生效）。前端用 KaTeX 渲染公式，并直接渲染 HTML 表格。MinerU 降级到本机库解析成功时，来源仍为 `extracted`；原始诊断只留在 pipeline log 和私有 source `error_message`，列表/详情仅返回 `parse_quality_warning`。该警告覆盖**兜底确实有损**的那几个后缀（`.pdf`、`.docx`、`.pptx`），DOCX 悄悄走 mammoth（或再往下的 python-docx）完成时同样可见，不再只有 PDF 才提示。工作簿（`.xlsx`、`.xlsm`）刻意排除：openpyxl 逐格读回原值，降级损失的是表格结构而不是内容；而部署的 MinerU 若根本不支持工作簿，这条警告会永远点亮、重新解析也消不掉。工作簿改由入口处一道更严的闸把关——MinerU 的非空产出会与工作簿自身的非空行数（纯本地、零模型、零网络的流式计数）对账，覆盖行数太少就整份丢弃、改用 openpyxl，因为 MinerU 按渲染页出表，可能整列整 sheet 丢行且不报错。本来就没有 MinerU 路径的格式（Markdown、CSV、纯文本）不会触发该警告——它们的常规解析器不是降级。来源详情会明确提示版面、公式、表格或 OCR 可能有差异，并给 owner「重新解析」「删除来源」操作；后续 MinerU 重解析成功会清掉警告。若某 PDF 仍解析出 0 文本，会给出扫描/图片型 PDF 提示而不是看起来“空成功”。桌面端的来源详情窗口使用常规关闭按钮并可拖动；窄屏继续使用固定弹窗布局，详情正文保持独立滚动。

XLSX／DOCX／PPTX 来源（PDF 表格按渲染页天然有界，不受影响）里，`parsers.py` 会按行边界把超长表格切成多个 `table` 元素，同时受行数与字符数双重上限约束——字符上限直接就是 `chunking.py` 切普通文本用的同一个 `CHUNK_TARGET_CHARS`，不另设参数，改它只对下一次重新解析生效（精确上限见 [来源上传与解析](./product-and-api_zh.md#来源上传与解析)）。这就是为什么一张几百行的宽表不会再折成 `chunking.py` 从不切分的一个元素——旧行为会把靠后的行同时挤出向量嵌入与回答上下文。第 2 段起的检索文本前面会带上识别出的表头行（表头本身长过预算一半时不拼）；`metadata.table_group`／`table_part`／`table_parts` 供来源详情页把连续的分段合并显示回一张表，只出现一行表头。

### 单文件解析自检(`scripts/mineru_probe.py`)

一个单文件诊断脚本，把一个文件(`.pdf`/`.docx`/`.pptx`)沿**应用上传时的同一条内联路径**发出去——即配置好的 MinerU 服务(`MINERU_MODE=http` → `/file_parse`，或 `MINERU_MODE=cli`)，再经同样的 `content_list` → `SourceElement` 映射——并报告能否解析。用于在把某个 MinerU 部署接入摄取前，确认它可达、且确实能解析给定文件。

```bash
python scripts/mineru_probe.py /path/to/paper.pdf
python scripts/mineru_probe.py /path/to/paper.pdf --dump /tmp/content_list.json
```

它会先打印从仓库根 `.env` 读到的生效 MinerU 配置——含 `http_proxy`/`no_proxy` 对 MinerU URL 的解析结果（内网调用被正向代理静默接管是 `504` 的常见根因；注意 `no_proxy` 不识别 `10.0.0.0/8` 这类 CIDR 网段，只认精确主机）——再给出原始块数/类型分布，以及映射后的结构化元素数。退出码 `0`=解析成功(≥1 个元素)；`1`=根本没发请求(MinerU 未开/配置缺失，或文件不存在)；`2`=已发送但失败(不可达、超时、HTTP 错、或返回空/映射为 0 元素)，每种都附一句分类排障提示。它会 import backend 并读仓库根 `.env`，请从主 checkout 根目录运行。本探针只覆盖内联 `MINERU_MODE` 路径——不含 mineru.net 云端(URL 来源)与下面的异步 `/tasks` 批量端点。

### 批量 PDF→Markdown 解析(`scripts/mineru_batch_parse.py`)

独立于 backend 之外的部署侧 CLI,用于批量/离线预解析一整个 PDF 目录(如一批书),对接你自己的 MinerU 部署,产出供下面「离线批量摄取」消费:PDF 目录 → `mineru_batch_parse.py` → Markdown 目录 → `batch_ingest.py` → KG。它递归扫描 `--src` 下的 PDF,把每个文件提交到内网 MinerU server 的**异步** `/tasks` API(提交→轮询→取结果),轮流分派到各配置的 server(每台各自有并发上限),产出与源目录同构的 `.md` 文件树到 `--out`。这与上面应用内联的单文件上传解析(`MINERU_MODE=http`,MinerU 同步的 `/file_parse` 接口)以及 mineru.net 云端路径都是独立的两条路——请指向你自己的、支持异步 API 的 MinerU server。

配置走 `.env`（`MINERU_BATCH_*`，完整的工具专用示例见 [scripts/README.md](../scripts/README.md)）——`--env-file` 用来指定加载哪个 `.env` 文件(默认 `./.env`)——每个 key 都可用对应的命令行参数按次覆盖(`--servers`、`--src`、`--out`、`--list <文件>` 显式给路径列表而非递归扫描、`--limit N` 限制处理文件数)。重跑会跳过已生成的 `.md`;每个文件的结果(`ok`/`skip`/`fail`,若 Ctrl-C 中断则还没轮到的文件记为 `cancelled`)都会追加进一份 JSONL manifest(默认 `{MINERU_BATCH_OUT_DIR}/_manifest.jsonl`),可续跑、可审计;Ctrl-C 会让进行中的文件跑完,但不再派发新的,重跑会重试所有 `fail`/`cancelled`。`--only-failed` 只重跑上次记为 `fail` 的文件(也会列在 `failed.txt` 里)。

```bash
# .env 里配好(MINERU_BATCH_SERVERS / _SRC_DIR / _OUT_DIR ...)
python scripts/mineru_batch_parse.py --dry-run      # 预览 server 分配
python scripts/mineru_batch_parse.py                # 正式跑
python scripts/mineru_batch_parse.py --only-failed  # 只重跑上次失败的文件
```

脚本不 import 任何 backend 代码——只依赖标准库和 `requests`(backend 已有此依赖)——通过普通 HTTP 与 MinerU server 通信,运行它的机器因此不需要 GPU/torch。

### 离线批量摄取(目录 → KG)

**升级后的补连恢复。** 来源分析之后还会执行确定性的同源补连，再补齐向量、重新合并图谱，并按条件重建索引。模型／来源任务池计数归零，不表示这些阶段没有工作。`kg` 命令用 `[relink]` 输出已处理数量、待处理数量、新增关联、耗时及是否恢复任务；持久任务阶段以 `relinking`、`finalizing` 区分补连、后续收尾与 `extracting`。
聚类后的关联聚合、共同提及扫描、预览更新、索引检查以及主题板块与分析阶段，分别输出开始／结束提示和耗时。聚类结束只提示「聚类完成」，不再暗示这些派生阶段已经结束。来源总数尚未确定时，待办准备阶段显示「正在准备补连队列」。

逐来源完成回执与新增关联在同一事务提交。来源图谱再次发布会以新修订重新登记该来源；之后的自动收尾只处理待办。升级后首次使用（或算法版本变化）时，惰性登记一次全量历史来源，包括空／已删来源分区。旧版本中断的任务没有可复用回执，因此首次升级重跑仍需完成这一轮；产生回执后的中断会复用已完成工作。显式手动补连保留整库范围，并恢复尚未完成的全量任务。增量完成不表示整库都已补连。编辑或合并知识对象也会重新登记所属来源；删除对象时，在删除关联前登记仍存活的邻接来源。

晋升会重新登记目标分区；同步导入改变图数据时，只清除所导入库的本地回执，让下次补连检查导入后的图谱。

生产重跑前，停止旧批量进程、API 和全部其他写入者，等待它们退出，再升级代码。备份数据库、安装新版本后，使用该部署原有的环境执行显式迁移与原来的 KG 阶段（下例使用已选定／默认部署环境）：

```bash
bash scripts/cli.sh database migrate --confirm-service-stopped
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id <notebook-id> --confirm-service-stopped
```

已成功分析的来源会复用；尚未完成的失败目标可能重试。本次恢复不要加 `--fresh`，它会清除重建阶段的模型检查点；也不要换成 `--rebuild-only`，它绕过分析后的补连待办处理。正在运行的旧进程不会热加载这些改动。本地维护表 `kg_relink_state`、`kg_relink_work` 不参与同步或笔记本归档；迁移只更新结构，不预先执行补连。

**长种子导致重建失败的恢复。** PostgreSQL 0092 迁移将 canonical scratch 的全文种子索引和簇名称索引改为摘要索引，查询仍校验完整种子或名称相等，保留来源原文和聚类身份。迁移还会重建持久簇表的名称索引，耗时取决于已有簇表大小，完成前保持停写。大库迁移时用仅对本命令生效的维护超时，避免默认 30 秒限制：

```bash
POSTGRES_STATEMENT_TIMEOUT_SECONDS=86400 bash scripts/cli.sh database migrate --confirm-service-stopped
```

如果已确认补连完成、仅在写 canonical scratch 时失败，停掉全部写入者，升级并迁移后，可运行：

```bash
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id <notebook-id> --rebuild-only --confirm-service-stopped
```

此命令跳过抽取和补连，复用已有节点向量（仅补缺），不要加 `--fresh`，以保留模型检查点。聚类会从头重跑：`concept: wrote clusters` 写的是尚未发布的代，全部类型成功并翻转代指针后才发布，并非按类型续跑的断点。命中的合并审查与描述检查点可以复用，但概念扫描、聚类及写簇会再次执行。直接重建也不会把此前失败的持久抽取任务标成完成。若尚未确认补连完成，仍采用前述普通 `kg` 恢复路径。

可移植 phase 还包括 `question-index`；它与下列 phase 一样按 `DATABASE_URL` 选择 SQLite 或 PostgreSQL。

`ingest`、`kg`、`index`、`all`、`embed`、`metadata`、`reparse`、`backfill-source-index`、`backfill-chunk-elements`、`backfill-images` 会按 `DATABASE_URL` 选择 SQLite 或 PostgreSQL。PostgreSQL 直连维护严格属于离线操作：先停止 API 和全部后台 writer，再给命令追加 `--confirm-service-stopped`。该参数只声明运维人员已经停服，不会自行停止服务。所有 phase 都是 [schema guest](#schema-归属只有服务和-database-migrate-迁移)：从不迁移、从不 seed；库不是本构建的 schema（包括服务从未建过的 SQLite 库）时，在打开任何东西之前以退出码 3 拒绝——请先启动一次服务（或停服时运行 `database migrate`）。数据库级 advisory lock 会 fail-fast 阻止两个维护 CLI 重叠；来源、完整/限量 KG 目标、metadata、reextract、向量、关系和反向索引驱动均使用有界 keyset 分页——包括 `index` 阶段的整库向量矩阵加载，现在按页有界读取而不是一条无界 `SELECT`。大库离线维护仍可能在这些流程里**其余**的长语句上撞到在线默认的 `POSTGRES_STATEMENT_TIMEOUT_SECONDS`（`30`，按交互式请求定的——这是仓库默认值，生产实际值以部署配置为准）；给维护 CLI 进程本身的环境变量调大该值（例如 `86400`）——矩阵加载已不再是流水线里最大的单条语句，但离线流水线的其余部分（以及慢盘上的分页矩阵读取本身）仍受同一条逐语句超时约束。在线维护仍应走应用/API，`--dry-run` 不打开 repository——**除 `backfill-images` 外**：它的 dry-run 是一次只读的**数据库**演练（要读每个来源的元素与 chunk 才报得出能补多少张），所以在 PostgreSQL 上同样需要 `--confirm-service-stopped`。`vectors-to-blob` 刻意只支持 SQLite，因为 PostgreSQL 向量已经是 `bytea`；PostgreSQL 会在打开 repository 前明确拒绝。

把一个目录里的 Markdown(及偶发 PDF)离线复用现有管线灌进库。分两阶段:
先 `ingest`(无 LLM、快,chunk 问答即可用),再 `kg`(LLM 抽取,单独可恢复)。超大批量
优先用 `ingest` 再 `kg`,而不是 `all`;并在 CLI 环境里设 `MALLOC_ARENA_MAX=2`,限制多
工作线程下 glibc arena 碎片。

```bash
# 1) 解析+分块+向量(无 LLM):新建库须用 --notebook-name 指定名字
PYTHONPATH=backend python scripts/batch_ingest.py ingest --input-dir /path/to/md_dir --notebook-name "我的库"

# 2) 先小范围验证 KG 质量(只抽前 50 个未抽源)
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --limit 50

# 3) 整批抽 KG(幂等,跳过已抽;失败可重跑续抽)
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx

# 修复最近一次抽取留下部分 KG 的来源（有失败窗口且已有对象）
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --retry-partial

# 或一条命令跑完(ingest 然后 kg)
PYTHONPATH=backend python scripts/batch_ingest.py all --input-dir /path/to/md_dir --notebook-name "我的库"

# 为基准层 notebook 构建可伸缩检索索引(离线;静态基准重建 KG 后需重跑)
PYTHONPATH=backend python scripts/batch_ingest.py index --notebook-id nb-xxxx

# 补该 notebook 缺失的 chunk + 节点向量（幂等；需绑定 `chunk_embedding`）
PYTHONPATH=backend python scripts/batch_ingest.py embed --notebook-id nb-xxxx

# 一次性存储迁移：把旧的 JSON 文本向量转成 float32 BLOB（幂等，不调用模型）
PYTHONPATH=backend python scripts/batch_ingest.py vectors-to-blob --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py vectors-to-blob --all-notebooks --workers 8

# 主动回填「来源删除反查表」（幂等，不调用模型）
PYTHONPATH=backend python scripts/batch_ingest.py backfill-source-index --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py backfill-source-index --all-notebooks
PYTHONPATH=backend python scripts/batch_ingest.py backfill-source-index --notebook-id nb-xxxx --force

# 主动回填「元素→chunk 反查表」（幂等，不调用模型）
PYTHONPATH=backend python scripts/batch_ingest.py backfill-chunk-elements --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py backfill-chunk-elements --all-notebooks
PYTHONPATH=backend python scripts/batch_ingest.py backfill-chunk-elements --notebook-id nb-xxxx --force

# 外科式补回单文件 markdown 导入时丢掉的来源图片（幂等，不调用模型；--dry-run 只读）
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --dry-run
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --mineru-output /path/to/other/output
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --source-id src-xxxx --report /tmp/backfill.jsonl
# 中断后续跑：不重扫已经处理过的那一段
PYTHONPATH=backend python scripts/batch_ingest.py backfill-images --notebook-id nb-xxxx \
    --mineru-output /path/to/mineru/output --after-id src-last-processed

# 补已解析论文源缺失的元数据（幂等；需绑定 `paper_metadata`，不调用 embedding）
PYTHONPATH=backend python scripts/batch_ingest.py metadata --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py metadata --notebook-id nb-xxxx --force

# 构建可选「生成问题 → 原 chunk」索引（需 mode=shadow|on 且绑定两个 workload）
PYTHONPATH=backend python scripts/batch_ingest.py question-index --notebook-id nb-xxxx
PYTHONPATH=backend python scripts/batch_ingest.py question-index --notebook-id nb-xxxx --force

# 修复历史空源:对无 source_elements(上次 parse 未落地)的存量源重新 parse 补 elements,再重抽 KG
PYTHONPATH=backend python scripts/batch_ingest.py reparse --notebook-id nb-xxxx
```

`embed` 子命令只补**缺失**的 chunk、element 与 KG 节点向量（例如某次被限流后留下的空洞）。必须给 `--notebook-id` 且系统配置至少已绑定 `chunk_embedding`；`source_element_embedding` 与 `knowledge_object_embedding` 未绑定时对应类型跳过。它本身就是补向量的命令，故**忽略 `--allow-no-embed`**，`chunk_embedding` 未绑定时直接报错退出。

`vectors-to-blob` 子命令是一次性存储迁移:embedding 向量过去以 JSON 文本存 SQLite,导致把几十万行加载成矩阵(建索引、检索冷启动)时大部分时间耗在 `json.loads` 上。现在新写入统一存成 float32 BLOB(`np.frombuffer` 零解析直接重解读字节),且所有读点都已兼容两种格式——所以这个命令是可选但推荐的升级后操作:它把四张 embeddings 表(`chunk_embeddings`、`knowledge_embeddings`、`element_embeddings`、`relation_embeddings`)里仍是 JSON 文本的旧行原地转成 BLOB,分批事务提交(每批 5000 行)并按表打印进度。它**不计算新向量**（故不需要任何模型服务绑定），且幂等/可中断重跑——只选 SQLite 仍判定为 `text` 类型的行,跑第二遍时天然无行可转。用 `--notebook-id` 限定单个库,或 `--all-notebooks` 转换全库所有 notebook。`json.loads`/重编码这一步(百万行规模下的单核瓶颈)按 `--workers` 个进程并行(默认 `min(32, CPU核数)`;`--workers 1` 完全不启动进程池)——主进程始终独占全部数据库读写,SQLite 单写者不变;进程池崩溃时自动回退串行,绝不丢run。

`backfill-source-index` 子命令主动填充 `knowledge_object_sources` 反查表（`object_id, source_id`），供来源范围 KG 检索以及删除/重解析来源时定位对象。`source_index_backfilled=true` 是完整性证书；`false` 表示历史/导入 notebook 尚未被认证，**不**表示反查表或图为空。新 notebook 从已认证的空索引开始，全部在线 KG 写路径在同一事务内持续维护它。已认证 notebook 的来源范围词法候选和受影响对象都直接查反向索引。未认证 notebook 刻意**不会**在交互请求里惰性回填整本库：删除/重解析使用 keyset 分页的数据库原生 evidence 筛选，真正收窄的 KG 检索则在词法 `LIMIT` 前应用权威 evidence 谓词；两条路径都不在 Python 中逐对象反序列化，也不改变 marker，因此不会仅因证书为 false 就静默返回空。兼容读取仍可能扫描旧 KG 行，大型历史/导入库应离线执行本命令完成认证并提速。默认全选且未漂移的 Ask 不依赖该证书，它保留正常 notebook ANN＋词法候选路径，并在 hydrate 后兑现冻结上限。

显式命令仍是离线预建和修复方式。它不调用模型，且幂等、可中断重跑。SQLite v42 / PostgreSQL v20 为每个 notebook 持久化一行 `source_index_backfills`：起始事务会跳过当前已完成标记、在相同 `kg_mutation_seq` 上续跑 running/failed 账本，或清掉旧索引并按新代次重建。每个有界 keyset 页面把 `knowledge_object_sources` 行与游标/计数原子提交，所以崩溃最多重做未提交页面，不会重做整本库。代次漂移只写稳定的 `kg_generation_changed`，保持快速路径标记为 false，并让下次运行按新代次重置；账本不含证据正文或异常文本。用 `--notebook-id` 限定单个 notebook，或用 `--all-notebooks` 覆盖整个数据库；只有运维人员明确要丢弃当前已完成账本并修复/重建索引行时才加 `--force`。无论索引状态如何，在线删除都会先锁住 source 聚合行，再把每条受影响对象删除 SQL 限制在最多 500 个 id（这是 SQL 参数护栏，不承诺常数时延或后台任务），并用一次数据库往返取回、删除引用图片资产行，再 unlink 文件。界面上的来源行会立即进入“删除中”状态，并在请求结束前禁用删除操作；notebook 级删除墓碑还会拦住导航/列表的旧响应复活已删行。

`backfill-chunk-elements` 子命令填充 `chunk_elements` 元素→chunk 反查表。`chunks.element_ids` 存的是正向关系，所以「哪些 chunk 含这个证据元素」过去要按索引代次扫一遍该 notebook 的全部 chunk 行并逐行解 JSON；回填之后它变成一次有界点查，规模只跟本次查询真正命中的那几个证据元素有关。按**当前笔记本**读的那一本，未回填时逐字保持旧的整库扫描路径、结果不变，所以在那一侧这个命令是性能旋钮——可选，推荐给大库。但对**被别的笔记本挂载为参考库**的那一本，它是功能前置条件而不是旋钮：KG overlay 命中该参考库的知识对象后，把它的 evidence 反查回原文段落这条路**只允许走有界点查**（另一支是对整库 chunks 的全量扫描，而请求用户通常并不是该参考库的成员，这是联邦不该强加的成本），所以未回填的参考库该轮**一条原文都不出**——知识对象照样被引用，只是拿不出它的原文。每次发生都发一条内容无关的 `kg_source_chunks_peer_unindexed` 事件，字段为 `notebook_id`（提问的笔记本）、`peer_notebook_id`（这一轮空手的参考库）、`elements`（有多少条 evidence 元素没反查成）。处置：把反复出现的 `peer_notebook_id` 当工单，对那个库跑 `backfill-chunk-elements --notebook-id <peer_notebook_id>`，之后原文即出现，无需其它改动。该事件不含原文与查询词。

与 `backfill-source-index` 一样，它是**显式离线**操作（绝不从交互请求触发），不调用模型，幂等、可中断重跑。SQLite v46 / PostgreSQL v24 为每个 notebook 持久化一行 `chunk_element_backfills`：起始事务会跳过当前已完成标记、在相同 `kg_mutation_seq` 上续跑 running/failed 账本，或清掉旧行并按新代次重建。每个有界 keyset 页面把反查行与游标/计数原子提交，崩溃最多重做未提交页面。代次漂移只写稳定的 `kg_generation_changed`，保持 `chunk_elements_indexed` 快速路径标记为 false，并让下次运行按新代次重置；账本不含 chunk 正文或异常文本。新写入无需回填：活库够得着的每条 chunk 写路径都在同一个事务里维护反查行，删除来源、重新解析、改写 knowhow 格子都经 chunks 的外键级联带走它们。（整本深拷贝豁免：它不复制 `unified_kg_state`，副本恒走旧全量路径。）用 `--notebook-id` 限定单个 notebook，或用 `--all-notebooks` 覆盖整库；只有要丢弃当前已完成账本并重建行时才加 `--force`。

**已登记的代价**：反查表按 (chunk, element) 一对一行，因此严格大于 chunks 表——每个 chunk 平均带 N 个元素 id 就产出约 N 行。这些行由 `chunks` 的外键级联带走，于是删除来源、重新解析比以前更重：交互式删除的那个事务现在还要级联这张侧表（有 `chunk_id` 索引，因此是逐 chunk 的有界索引删除，不是全表扫描）。大库应预期删除/重解析的事务规模与磁盘占用按比例上升。读侧收益是每次问答兑现的，这是相应的写侧价格。

`backfill-images` 子命令外科式补回单文件 markdown 导入时丢掉的来源图片。历史部署把 PDF 用离线 MinerU 转成 markdown 后只上传了那个 `.md`，于是这批来源既没有图片元素也没有资产：单文件 markdown 解析路径不解析相对路径图片，而空 alt 的 `![](images/<sha>.jpg)` 会被整块丢弃。MinerU 的 output 树里还留着一部分原图，且文件名就是内容哈希，因此可以按名找回。命令会先给一个或多个 `--mineru-output` 树建索引（只认直接位于 `images/` 目录下的文件，所以 `auto`/`ocr`/`txt` 各种方法目录都适用），再按 keyset 分页遍历该 notebook 的 `.md`/`.markdown` 来源，用单调双指针把每篇文档的行与它既有的元素对齐，把命中的图片插在它物理上紧跟的那个元素之后。它不调用模型、不重算任何 embedding、不碰任何 KG 表，chunk id 与 chunk 正文逐字节不变——补回的图片只被 append 到锚点 chunk 的 `element_ids` **尾部**。图注是机会性收割的：图片前后最近的一行若形如 `Figure`/`Table`/`图`/`表` + 数字就取为图注（否则回退到图片自己的 alt 文本）；没有图注的图片照样显示，因为引用带图的准入只要求这条 `image` 元素的 `metadata.asset_id` 非空。

对齐**宁可拒绝也不猜**。markdown 的文本行永远匹配不上的元素类型（`image`/`figure`/`table`/`code_block`）不消耗前瞻窗口，所以一串连续表格或连续带图注的图片不会把窗口吃干、让指针停滞。扫描到结构块时还会**即时**推进指针——一个 markdown 或 HTML 表格块、一个围栏代码块、一条带图注的独立图片各推进**一条**元素，块的起点由显式开/闭状态判定而不是看上一行长什么样（两个中间没有空行的围栏块、或管道表格紧跟一个 HTML 表格，都是**两条**元素，而上一行恰好同类）——于是物理上紧跟在表格/代码块之后的图片锚到那个结构块本身，而不是它**之前**的那个段落。没有这一条，错位是**静默的**：覆盖率仍是 100%，图却挂进了错误的 chunk。空 alt 的独立图片刻意不跨越——解析路径把它整块丢弃，元素侧根本没有它可跨。在此之上还有两道闸：逐张的**锚点新鲜度**（自锚点被匹配以来未匹配文本行过多 → 以 `anchor_stale` 跳过该图）与**整源覆盖率下限**（低于它就整源跳过，reason `alignment_drifted`）。两者都在 `--dry-run` 输出与 `--report` 里逐源可见。手写、硬折行的 markdown（一个自然段跨多行）可能触发覆盖率下限而被整源跳过——这是安全方向（跳过而不是错插，目标语料 MinerU 的段落是单行），而且看得见、不是静默失败。只有**真正的 image 块**会被补回。「独占一整行」是必要条件而非充分条件：列表项、表格单元格与段落中间的内嵌图片一律跳过，而那些**看起来**独占一行的也一样——HTML 表块内部、缩进 4 列以上（缩进代码块、列表续行、段落续行三种都解析不出 image 元素，tab 同理）、以及一行里两张以上图片，全部记 `inline_image_skipped`；表格或代码里的图片语法多半只是个字面示例，不是一张图。`Markdown image N` 的序号同样只数这些真正的块，行内引用不会再把还原出来的独立图的编号顶高。这与在线 markdown 路径「只留 alt 文本、不落资产」的规则一致——也正因为这条规则，行归一化把图片语法折成它的 **alt 文本**而不是整段抹掉：解析路径会把内嵌图片的 alt 留在元素正文里，抹掉它这一行就永远匹配不上自己的元素，短文档里一行就足以把覆盖率压到下限之下、让整源被误跳。来源文件按产品统一的路径约定打开（绝对路径原样、相对路径按仓库根解析），所以历史上存成相对路径的 `file_path` 无论命令从哪个工作目录启动都读得到。同一锚点下的元素 id 是**固定三位**的 `-gNNN`，所以某个锚点要挂第 1000 张时跳过它并记 `anchor_suffix_exhausted`，而不是铸一个在 C collation 下排序错乱的 `-g1000`——`MINERU_MAX_IMAGES_PER_SOURCE` 是在线解析路径也在用的共享设置、没有上界校验，刻意不为一个离线工具去收紧它。

它是**显式离线**操作（绝不从交互请求触发），且幂等：补回的元素记下原始 `src`，所以找回更多原图之后再跑一次只会补新增的那些。中断后原样重跑因此是安全的，但不传 `--after-id` 会把全部来源从头重扫一遍；把上一跑最后处理到的来源 id 作为 keyset 起点传进去就能跳过那一段。新元素写入的是该来源既有元素批次的 `created_at`，这样来源详情的阅读顺序（`created_at` 再按元素序号，见[超过 9 999 个元素的来源](#超过-9-999-个元素的来源按旧顺序生成的派生数据)）与命令目录的来源代次都不会漂；`sources.updated_at` 与 `chunk_elements` 反查行在同一个写事务里推进。`chunked_at` 刻意不清，所以这批来源不会被重新判成需要重新解析。每源图片张数与单图字节上限一律复用部署既有的 `MINERU_MAX_IMAGES_PER_SOURCE` / `MINERU_MAX_IMAGE_BYTES` 设置——新插入与就地补齐**共用同一份**每源预算，分母是已经挂着资产的既有 image 元素，两条路耗尽后都记 `per_source_cap`，`MINERU_RETURN_IMAGES=false` 时直接拒绝运行；**空图片索引**（全部 `--mineru-output` 都不是目录，或任何 `images/` 目录下都没索引到文件）同样拒绝运行——带着空索引跑下去是一次"看起来正常"的全库扫描，每张图都报缺图，运维会读成"原图确实找不回来了"。`--dry-run` 是一次**只读**的数据库演练，逐源打一行（覆盖率、候选数——新增与就地补齐分列、锚定失败数、缺图数、图注命中数），零写入；`--source-id` 把本次运行限定到单个来源（试点用，未命中时会指出是"不属于本 notebook/不存在"还是"不是 markdown 来源"）；`--limit` 限制处理多少个候选来源；`--report <path.jsonl>` 以 append 方式写逐源明细，只含计数与稳定 reason code（绝不含图片字节或文档正文），父目录不存在时会自动创建。停服 preflight **只有 PostgreSQL 有**（`--confirm-service-stopped` 在构造 repository 之前强制），SQLite 上这条命令因此可能与一个仍在跑的服务并发。正因如此，每个来源的写事务**第一件事是 CAS**：重读元素代次信号（`COUNT` 与 `MAX(created_at)`）、每个目标 chunk 的现值 `element_ids`，以及每条就地补齐目标元素的 `asset_id` 是否仍为空，三者任一与计划快照不一致就整个事务回滚。第三条写成**原子条件 `UPDATE` + 受影响行数裁决**，而不是先读后写：PostgreSQL 默认 READ COMMITTED，裸 `SELECT` 不上行锁，两个并发跑会双双读到空 `asset_id`、双双通过，后提交的直接覆盖先提交的。第三条单独承重：纯 metadata 补齐既不改元素代次也不改 chunk，两个并发跑都会穿过前两条，第二个会覆盖第一个刚写的 `asset_id`，被覆盖的那条资产行从此没有任何元素引用，而回收只认本次调用亲手铸的 id——于是它永久泄漏。没有它，一次落在计划与写入之间的重新解析会把旧快照的 `element_ids` 整份盖回换代后的 chunk、把图挂到已经不存在的元素 id 上——三种都不报错，只是把库写脏。CAS 失败的来源记为 `concurrent_change`，本趟资产照常清扫，整跑继续；它与失败**分列计数**，也**不进退出码**——补救办法就是稍后重跑一次。有真正失败的来源时进程以非零退出。某个来源的写事务失败只隔离这一个来源并记为 failed，本次为它写下的资产（行与磁盘文件）会一并回滚——孤儿资产扫描刻意从不回收带 `source_id` 的行。每次调用在收尾时（成功与失败两条路都走）还会回收**自己铸出来**的孤儿，条数以 `orphan_assets_removed` 上报。判据是「这个 id 是本次调用亲手铸的、且没有任何已提交元素引用它」。它堵的是本命令唯一会漏的那个窗口——`save_source_image` **先提交 `notebook_assets` 行、后写盘**，写盘失败时它抛异常而调用方拿不到返回值，所以那个 id 由一个回调在**行提交那一刻**就记下来。判据刻意**不是**任何形式的差集：SQLite 侧本命令可与活服务并存，而在线解析是**先落资产、之后才换元素**，所以执行期间冒出来的行完全可能是并发重解析建的合法数据（CAS 看的是元素与 chunk，不是资产）；文件名也区分不开——在线 MinerU 路径落的同样是 `Path(img_path).name`，即一模一样的 `<sha>.jpg`。修复之前做出的深拷贝副本是第二条理由：那时的深拷贝为 `notebook_assets` 铸新 id 却**不**重映射 `source_elements.metadata.asset_id`，所以这类副本里每条来源图片资产行都「无人引用」（修复之后做出的副本，图片元素指向副本自己的资产行）。更早那些趟留下的残留（进程在那个窗口内被硬杀）因此仍需人工清理：判据是 `notebook_assets` 中 `source_id` 非空、且没有任何 `source_elements.metadata->>'asset_id'` 指向它的行，连同 `<storage>/assets/<notebook_id>/` 下对应文件一并删除，且只在**不是深拷贝副本**的库里这么做。重跑对这类资产是**重建**而不是复用，所以留着它们只费磁盘、不影响正确性。

本命令确实会改写既有元素行，但只有**一处、且已登记**。解析路径对**带图注**的相对路径图片（`![图 1 架构](images/a.jpg)`）会产出一条 `image` 元素、写下 `metadata.src`，但拿不到 `asset_id`——这条行不在"已补过"集合里（那条判据要求 `asset_id` 非空），按只插入处理就会给同一张图造出第二条元素。改为**就地补齐**：落资产之后只 UPDATE 这条元素的 `metadata` 补上 `asset_id`，`text`/`id`/`created_at` 一律不动；它不在任何 chunk 里时才 append 进锚点 chunk。这类计数与插入分列（`enriched` / `candidates_enrich`），它们的图注同样计入 `captions`——补齐不改写 `text`，所以图注取自元素自己。同一个 `src` 底下有多条既有元素时只补 id 序第一条。就地补齐**不受**对齐相关的那几道闸约束：它按精确 `src` 相等找到目标元素，目标不在任何 chunk 时沿**元素 id 序**向前回退找最近的已入 chunk 元素，全程不看 markdown 对齐。这一点很关键——纯图片文档一条文本行都没有，覆盖率**恒为 0**，按覆盖率闸拒掉就等于对这一整类来源永远补不了图，而它们恰恰是本命令要修的主力。覆盖率下限与锚点新鲜度只作用于新插入。

**刻意登记的偏离**：标准分块管线对既无图注又无描述的图片元素一律跳过，而本命令仍会把它 append 进 chunk。这是一次针对历史数据修复的定向例外，判据是 markdown 里图片引用与该段文字的物理相邻关系（原始 PDF 的版面顺序），而不是分块所依赖的「这张图自带可检索文本」。

`metadata` 子命令给 notebook 里还缺论文元数据（标题、作者、机构、期刊、年份）的来源补抽——适用于「论文元数据抽取」上线前就已入库的旧库，或抽取 prompt/校验升级后想刷新一遍。它只处理已解析、且看起来是论文的来源（doc_type 为空或 `academic_paper`）；文本读的是库里已存的解析产物（source elements），原始 PDF 不在磁盘上也能跑。必须给 `--notebook-id`（本子命令绝不新建 notebook），且系统模型配置必须绑定 `paper_metadata` workload；未绑定时直接报错退出，不会静默跳过，也不需要 embedding workload。幂等、可中断重跑：已有元数据行的源默认跳过，加 `--force` 则对本次范围内所有源强制重抽（例如 prompt/校验升级后）。进度按已完成源逐行打印（`[meta <done>] <source-id> <status>`），结束打印各状态计数的 JSON 汇总。

`question-index` 是可选生成问题召回补充的唯一构建命令。它要求 `--notebook-id`、`GENERATED_QUESTION_INDEX_MODE=shadow|on`，并绑定 `chunk_question_generation` 与 `chunk_embedding`。命令按 keyset 分页读取原 chunk，生成有界的可回答问题，对每个问题独立向量化，再原子替换该 chunk 的问题行与完成标记。模型成功返回空列表也会记为完成，重跑不会再次花模型调用；失败 chunk 不盖标记，后续可重试。默认跳过已完成 chunk；prompt/模型变化后只有显式 `--force` 才重生成。每行始终指回原 chunk，在线检索只 hydrate 原正文/证据。rollout 从 `shadow` 开始，查看只含计数的 `chunk_question_index_query` 事件，配对 A/B 证明有收益后才考虑 `on`；精确数值护栏只登记在产品/API 参考。
完成摘要中的 `indexed_chunks` 统计所有已持久标记处理完成的 chunk（包括成功空结果/跳过），其中至少落过一个问题的子集另以 `question_bearing_chunks` 报告。

`reparse` 子命令修复一类历史存量:某些源已建、`parse_status` 看似前进,却没有 `source_elements`(上次 parse 中断或未落地)。KG 抽取有一道零-LLM 接地校验——每个 LLM 抽出的节点必须把引文匹配回该源的某个 element,否则丢弃;一个源若没有任何 element,抽出的节点会被**整源丢光**,导致 `knowledge_objects` 一行不增(抽了等于白抽),且直接重抽永远补不出。旧版 `all` 的续跑分流曾用「有没有 KG」当「是否已 parse」,把这类无-elements 源当成「已 parse、缺 KG」直接送去抽取,正是踩中此坑(该分流已修正,新导入不再遇到)。本命令对该 notebook 内所有缺 `source_elements` 的源重新跑 `process_source`(parse → 生成 elements),收尾一次 KG rebuild;有 elements 的源自动跳过(幂等、可中断重跑)。`--limit N` 只处理前 N 个;`--no-rebuild` 跳过收尾聚类(分批场景)。必须给 `--notebook-id`。

`kg --retry-partial` 修复的是另一种状态：来源仍有 KG 对象，但最近一次 KG 抽取记录为 `windows_failed>0`。普通增量 `kg` 会把“已完成且已有对象”的来源视为已覆盖，不会自动重跑；显式加此参数后，它们会与正常缺 KG 来源一起进入目标集合。部分来源重试期间，旧对象和关系仍保持可读；若任一窗口再次失败或新结果为空，批处理会把本次尝试计为失败/未完整且旧图不变，只有“零失败窗口且非空”的新结果才会在一个事务内替换该来源的图。`--limit N` 限制“缺失 + 部分”合并后的目标数，`--no-rebuild` 可用于分批，末尾 rebuild/index 行为不变。它不是解析修复；没有 `source_elements` 的来源仍应使用 `reparse`。

**中断 `kg` 运行，以及「同一知识库同时只允许一个分析」的守卫。** 同一个知识库同时只能有一个进行中的分析任务（持久任务表上的条件唯一索引）。正常结束的运行——成功、模型失败、Ctrl-C、`kill`（SIGTERM）——都会把任务行落到终态，因此重跑同一条命令即可继续未完成部分。所有 `kg` 抽取形态（含 `--limit` / `--retry-partial`）都会合作式停掉在飞的模型窗口，并**等抽取或 finalizer 线程池返回之后**才释放这个知识库，因此命令最多可能要等一次模型超时才退出。第一次 SIGINT/SIGTERM/SIGHUP 启动这条收尾，原 handler 还原前的重复信号会暂时被吸收，不能再次打断 executor shutdown，避免 durable 守卫释放后旧 worker 仍在写入。收尾不会继续为排队中的来源消耗模型额度；之后知识库里这次分析显示为已中断，已抽取的内容全部保留。`nohup` 运行不受影响：已被设为忽略的 SIGHUP 保持忽略，SSH 掉线不会杀掉批处理。非持久池化阶段（`all`、`reparse`、`ingest`、`metadata`）保持原有信号语义；收到 Ctrl-C/SystemExit 时会先取消排队 future、排空已接受任务，再释放离线维护锁和 repository。

只有无法捕获的终止（`kill -9`、被 OOM 杀、掉电、机器重启）才会把任务行留在「进行中」。离线命令刻意不代为清理——它无法判断那一行是否属于一个仍在运行的后端——而是打印现存任务（阶段、完成/总数、最后更新时间）并以状态码 2 退出，而不是抛出数据库错误。若「最后更新」已长时间停滞，说明这行是残留：**重启后端服务即可清理**（启动时会把上一进程留下的进行中任务，连同搁浅的解析与投影一起落到终态）。若它确实还在运行（另一个 `batch_ingest` 进程，或网页端发起的分析），等它结束后重跑即可。

**MRL 截断质量 spike(`app.eval.mrl_truncation`)。** 回答「把存量向量截断到前 1024/2048 维(+ re-normalize),检索质量掉多少」——这既是进程内向量内存瘦身(4096→1024 约 ÷4)的前置,也是 pgvector HNSW 建索引(维度上限 2000/4000)的 gate。只读、流式分块(百万行表内存有界),并总是先打印该 notebook 四张 embeddings 表的行数。它只读 SQLite（`--db` 收 SQLite 路径，缺省用 `Settings.sqlite_path`）；PostgreSQL 部署不能把 `DATABASE_URL` 交给它，需在有代表性的 SQLite 副本上做质量评估。

```bash
# 邻居保持率模式(默认):零 API 调用,任意 notebook 可跑——
# 从表内采样向量当查询,对比原维 vs 截断维的 top-K 排名重合率
( cd backend && python -m app.eval.mrl_truncation )                          # 自动挑最大的 notebook
( cd backend && python -m app.eval.mrl_truncation --notebook nb-xxxx --tables knowledge,chunk,relation --dims 2048,1024 )
# 超大表(如百万级 relation):语料侧也抽样——排名在同一子集内对比,
# 原维 vs 截断维的相对结论依然成立(稀疏子集读数略偏乐观;边界值请全量复核)
( cd backend && python -m app.eval.mrl_truncation --tables relation --sample-rows 50000 )

# gold 模式（需绑定 `chunk_embedding` workload；每题按原生维 embed 一次）：
# 对提交在仓库里的 gold 集算各截断档的 recall@12 / MRR 相对衰减
( cd backend && python -m app.eval.mrl_truncation --gold app/eval/recall_gold.yaml --notebook nb-b37185f4ae )
```

判据(出自 pgvector 迁移评审 spec):2048 档 recall@12 相对降 ≤1pt 且 top-10 重合 ≥0.9 → `halfvec 2048`;1024 档降 ≤3pt → `vector 1024`;降 >5pt 该档不通过。把整段输出贴回即可出结论。

**大型基础 KG(10^5–10^6 对象)。** 末尾的 unified 聚类是流式的(内存随**唯一归一化概念名数**而非总对象数有界),所以 `kg` 不物化全量向量即可扩展。超大语料可分批抽取、末尾一次聚类:

```bash
# 分批抽取(跳过昂贵的末尾聚类),按需重复
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --limit 1000 --no-rebuild
# 末尾只聚类 +(重)建 scale 索引,不再抽取
PYTHONPATH=backend python scripts/batch_ingest.py kg --notebook-id nb-xxxx --rebuild-only
```

`--limit` 只限本轮**抽取**的来源数;最终聚类始终覆盖整个 notebook。大库(见上文 `SCALE_INDEX_AUTO_ENABLED`)在 `kg` 重建后会**自动重建**可伸缩检索索引(不会陈旧)。`KG_CLUSTER_REP_ANN_MAX`(默认 2,000,000)封顶 rep-ANN 规模——超出则分片建索引并 WARNING(绝不静默截断)。

**批处理并发。** `--workers` 只控制来源/文档任务，省略时回退 `KG_JOB_CONCURRENCY`。它在 `all` 中分派来源 job、在 `ingest` 中控制文件解析；`vectors-to-blob` 中则表示解析/重编码进程池大小（默认 `min(32, CPU核数)`；`1` 关闭该进程池）。

`all`、`kg`、`reparse`、`metadata`、`ingest` 和 `embed` 里的每次模型调用，都与在线请求共用系统模型服务调度器。各 workload 所绑定服务只从部署 TOML 读取一个模型容量参数 `max_concurrency`；批处理 CLI 不再提供模型并发覆盖项，增大 `--workers` 也不会乘大该服务上限。若一次限流留下缺失向量，之后用 `embed` 子命令补修。

`kg` 的所有抽取形态都复用页面“分析”的 notebook 级持久任务：模型探活、单飞、熔断、进度和中断排空使用同一协议。`--limit` 在有界的原始 source keyset 页上累计目标，因此稀疏 PostgreSQL 大库不会为了凑满 eligible 页而无界扫描。批处理先补 KG 节点向量，再做统一聚类；聚类与按需 scale-index 完成后 durable job 才可成功。页面“继续分析”自动包含 partial completed run，CLI 用显式 `--retry-partial`；两者都在完整替换提交前保留旧图可读。

例如：模型容量已经在部署 TOML 声明后，可单独提高来源管线并发：

```bash
PYTHONPATH=backend python scripts/batch_ingest.py reparse \
  --notebook-id nb-xxxx \
  --workers 32 \
  --pool-report-interval 5
```

- `--pool-report-interval` —— `all`/`kg`/`reparse` 阶段每 N 秒打印 producer/source 业务线程池占用（默认 15；`0` 关闭）。它不是模型容量权威来源；每个服务的运行数、排队数、健康状态和熔断状态应在只读「模型服务」状态中查看。

选项：`--owner`（notebook 属主用户名，大小写不敏感，默认 = admin 用户）、`--workers`（来源管线并发 = `KG_JOB_CONCURRENCY`，显式值在 repository 构造前应用到本进程业务 scheduler；`vectors-to-blob` 中为解析/编码进程池大小，默认 `min(32, CPU核数)`，`1` = 不启进程池）、`--limit`（kg 抽取子集——聚类仍覆盖全量）、`--retry-partial`（仅 `kg`：安全重试最近一次有失败窗口且已有对象的来源）、`--no-rebuild` / `--rebuild-only`（分批大库构建时拆分「抽取」与「末尾聚类」）、`--fresh`（清空 rebuild checkpoint，强制 merge 审查全量重裁；用于只换了 KG 模型/阈值、数据没变时——隐含强制 rebuild。它不会重写概念描述：描述阶段仍读已发布的描述，名字与引文的签名没变就直接复用、不调模型；换了描述模型或提示词要整批重写，用 `kg rewrite-descriptions`，见「换描述模型或提示词后重写概念描述」）、`--allow-no-embed`（`chunk_embedding` 未绑定时显式允许无向量降级；默认拒绝、不静默；`embed` 子命令忽略此项）、`--pool-report-interval`（`all`/`kg`/`reparse` 阶段每隔几秒报告 producer/source 业务线程池；默认 15，`0` 关）、`--all-notebooks`（仅 `vectors-to-blob` / `backfill-source-index` / `backfill-chunk-elements`）、`--force`（`metadata` / `question-index` / `backfill-source-index` / `backfill-chunk-elements` / `backfill-source-facts`：有意重建已完成状态）、`--mineru-output` / `--source-id` / `--after-id` / `--report`（仅 `backfill-images`：可重复的 MinerU output 树根、单源试点限制、keyset 断点续跑起点，以及只含计数与稳定 reason code 的逐源 JSONL 明细）、`--dry-run`（只扫描预估；`backfill-images` 的 dry-run 是只读数据库演练而不是输入目录预览）。模型并发不提供 CLI 覆盖参数，只取所绑定物理服务的 `max_concurrency`。`embed` 子命令补缺失的 chunk + element + 节点向量；`question-index` 要求单个 notebook、显式 rollout mode 与两个生成问题模型绑定。

前置：用 `MODEL_SERVICES_CONFIG` 指向部署 TOML，按阶段绑定所需 workload（尤其是 `chunk_embedding`、`source_element_embedding`、`knowledge_object_embedding`、`kg_extract`、`paper_metadata` 和可选的 `chunk_question_generation`），`.env` 只保存 TOML 引用的密钥。`chunk_embedding` 未绑定时 CLI 默认拒绝运行；确需无向量导入须显式加 `--allow-no-embed`。续跑从**数据库状态**推导而非读取进度文件：`ingest` 看内容哈希，`kg` 看最近一次抽取是否完成，`embed` 看向量行是否存在。parse 中断但已写入哈希的来源用 `reparse` 修复；`<storage>/batch_ingest/<notebook>.jsonl` 只是只写运行日志。

SSO 关联后账号的 `username` 即工号，共用的 `--owner` 解析只需该用户名（大小写不敏感）。遇到多账号歧义时拒绝解析，不猜测归属。检索回放也遵循此规则。

### 离线 / 异机 scale 构建(`scripts/build_scale_index.py`)

上面的 `batch_ingest.py index` 是**停服**通道（数据库级全局 advisory lock，要求
`--confirm-service-stopped`）。这条脚本是另一条通道：**与运行中的服务并存**，取
per-notebook 的跨进程构建锁，产物写进按 claim 唯一的 `.tmp-<claim_token>` 目录后
原子 rename 换目录，服务进程按既有的逐请求探测自动换代——**不需要重启**（rename
换上来的是新 inode，manifest 磁盘签名必变）。动机是大库：49 万对象的库曾把 64GB
机器打爆，scale 索引常驻约 5GB，构建要几小时；把这几小时挪到另一台机器上跑，是
让在役服务不受影响的唯一办法。

**只支持 PostgreSQL。** SQLite 部署会被直接拒绝（退出码 2）：单进程部署本来就没有
跨进程锁可取，离线构建者从一开始就没法与在役服务互斥。

退出码：`0` 成功；`1` 已开始但失败（锁被别人占、构建失败、swap 前或 swap 后的身份
复验发现漂移或干脆没能跑完、swap 因盘上 `live`/`.old` 的形态看起来不安全而直接
拒绝执行——见下文「残留与人工恢复」——后两种情况里，只要已经有内容发布出去，都会
先回滚再返回，见下文「Ctrl-C」一节）；`2` 未动手就拒绝（SQLite、未知 notebook、
迁移账本不一致、包校验不通过）；`130` Ctrl-C，包括落在发布后身份复读本身的
Ctrl-C（先跑完回滚再重新抛出——见下文「Ctrl-C」一节）。
数据库 URL 从环境读取，**绝不打印**；收据是无内容的（只有 notebook id、固定文件名、
大小、计数、版本）。

#### 同机在线用法

必须用**生产 `.env`** 运行——storage 根、embedding 维度、已发布的 indexing pipeline
都要与在役服务一致：

```bash
# 只读体检：manifest 摘要、三个工件根的清单与大小、与 DB 版本是否一致、
# .tmp-<token>/.old 残留、以及此刻锁被谁占（探测=非阻塞 try + 立刻释放）
PYTHONPATH=backend python scripts/build_scale_index.py inspect --notebook nb-xxx
```

在线体检和可视化状态只检查元数据，不加载图数组或 ANN 句柄。需要显式完整加载主索引时，
运行 `bash scripts/cli.sh scale inspect --notebook nb-xxx --deep`。应预留足以容纳图数组和
整份主 ANN 的额外内存；大库上可能耗时数十秒。收据新增 `deep_index_corrupt`；
可选 chunk/relation ANN 二进制不做深检。它检查能否加载及主 ANN 条目数，不是密码学校验和验证。

**批 3·W1 PR-2（unified_kg_state.kg_reset_epoch）上线后短暂出现
`version_matches_database: false`**：如果一个笔记本在本次上线**之前**就已经被
`delete_notebook_kg` 清过图（整库重抽端点 `POST /api/notebooks/{id}/kg/rebuild`
今天就会走到它——见
[产品/API 参考文档的「KG 抽取触发」一节](./product-and-api_zh.md#kg-抽取触发)），
它的 `kg_reset_epoch` 会是 `>= 1`，于是它那份（列还不
存在时写下的）磁盘 manifest 的 `version` 列表与重新计算出来的那份合法地不再逐字节
相同，`inspect` 会对它报 `version_matches_database: false`。**这是正确的，不是
损坏**——那份产物确实是在 manifest 写下之后被清空过的库，判它过期是如实报告。
一次重建/折叠后自愈，且对同一个笔记本不会再次出现（此后没有任何路径能让这个代次
倒退）。从未清过图的笔记本不受影响——它的 version 列表在上线前后逐字节相同，不会
被判过期。

```bash
# 全量重建（默认）/ 只折叠增量
PYTHONPATH=backend python scripts/build_scale_index.py build --notebook nb-xxx
PYTHONPATH=backend python scripts/build_scale_index.py build --notebook nb-xxx --fold
```

`--statement-timeout-seconds`（默认 `86400`）是**全局**参数，必须写在子命令**之前**：

```bash
PYTHONPATH=backend python scripts/build_scale_index.py \
  --statement-timeout-seconds 43200 build --notebook nb-xxx
```

在线默认 `POSTGRES_STATEMENT_TIMEOUT_SECONDS=30` 是按交互式请求定的，会把多小时的构建
杀掉。`30` 是仓库默认值，生产实际值以部署配置为准。这个值在**组装仓库之前**写进 settings：连接池的 configure/reset 回调会
`RESET ALL`，在借出连接上 `SET statement_timeout` 会被抹掉，是个典型的假达成。

#### 异机三步：build → scp → import

```bash
# 1) 构建机（连生产库，只读取数据；工件写它自己的 storage）
PYTHONPATH=backend python scripts/build_scale_index.py build  --notebook nb-xxx
PYTHONPATH=backend python scripts/build_scale_index.py export --notebook nb-xxx --to /data/nb-xxx-pack

# 2) 拷回（--to 目录必须不存在或为空；三个工件根各一个子目录）
rsync -a /data/nb-xxx-pack/ prod:/data/nb-xxx-pack/

# 3) 生产机（校验 → 三根各自落进按 claim 唯一的 .tmp-<token> → rename 原子落位）
PYTHONPATH=backend python scripts/build_scale_index.py import --notebook nb-xxx --from /data/nb-xxx-pack
```

`export` **也取锁**——并且每拷完一根就复验一次：多 GB 的 `copytree` 可能比锁会话活得久，
claim 一丢别的构建方就可以合法地在半途 swap 某个根。丢失时删掉本次已写的半成品包并
响亮失败（活树不受影响），而不是把混代包报成成功。swap 是两次 rename，中间那一刻
`copytree` 会拷出跨代混合的集合；
伴生根（`kg_index_partitions`）还是在主 swap **之后**才重建，「主新伴旧」的窗口是设计
使然。导出前会校验伴生根的 `parent_version` 等于主 manifest 的 `version`，**并且两者的
build id 一致**（见下文「代次配对」），不符拒绝导出。
在场却没有可读 `manifest.json` 的伴生根，或 serving 侧加载器读成「没有 viz」的活
`kg_viz`，同样拒绝导出：照拷任意一个都会产出一个本 CLI 自己的 `import` 校验必拒的包。
每根都拷完(并复验通过)之后，`export` 会把每个已拷文件再读一遍，写出
`transfer_manifest.json`——逐文件的完整 SHA-256 与字节数，写在包的顶层(绝不在任何根
内，因此 `import` 不会把它拷进活工件目录)——见下文「两机 pin 清单」。这趟哈希遍历在
**claim 释放之后**才跑：包字节已与活树无关，多 GB 的重读不再拖住在线构建、fold 与
import；哈希途中失败会把本次写出的东西全部清掉，与拷贝失败同款。

服务进程那条独立 **viz** 重建也取同一把 per-notebook claim——整个「构建 + 发布」期间
都持有——并且和其它根一样，`kg_viz` 通过暂存 + 原子 swap 写入。在此之前它是直接写活
目录、只有一个进程内标记做伴，于是 `export` 可能拷到写了一半的 viz 根，`import` 可能
把它从写入方脚下 rename 或退休。拿不到 claim 的 viz 重建直接让路，不等：该产物只是
辅助，下次打开图谱视图就会再触发一次，所以持有 claim 的 CLI 从不会被它拖住。反过来，
CLI 撞上正在持有 claim 的 viz 重建，会拿到常规的「被别人占着」拒绝（退出 `1`），可以
立刻重试——一次 viz 发布是秒级，不是小时级。SQLite 部署根本没有跨进程 claim（本 CLI
也直接拒绝这类部署），viz 重建在那里的行为与一贯完全一致。

**代次配对以「一次构建」为单位，不是以 version 为单位。** 每一次构建——全量重建、fold，
或本 CLI 自己的 `build`——都会给主 manifest 打上唯一的 `build_id`，并把这个值作为
`parent_build_id` 写进同一次构建发布的伴生根 manifest 与每个来源分区 manifest。服务侧
reader、`import` 的包校验、`export` 的活树校验，以及 `prepare_selected_source_graph.py`
背后那个廉价就绪探针，全都要求**两者同时**相等：version 相同**且** build id 相同。同版本
重发是受支持的操作，所以单看 version 分不出两次构建——`import` 在伴生 rename 之后、主索引
rename 之前被打断，会留下**新**伴生配**旧**主索引、而两边 version 相同；在线重建在主 swap
之后丢掉 claim，则是镜像的另一半。这类配对现在一律判为不匹配、退化成「没有伴生」，也就是
预期的 fail-soft；在 build id 之前，它会被当成同一代照常服务。

这个键出现之前写下的根，会有一侧或两侧没有 id。它们仍按 `version` 配对，因此升级后盘上
已有的产物不会突然读不出来——但升级期间要知道一个残余：这类配对在某一次 rebuild 或 fold
把两根一起重发并打上 id 之前，仍保留原来的同版本盲区。没有任何迁移动作，下一次正常的索引
构建就会把它关掉。

`import` 的发布顺序是**伴生 → viz → 主索引**：任何中途失败都让**活着的主索引**停在
上一代，而伴生根的代次闸让不配对的伴生读不出来（退化成「没有伴生」），
不会变成「伴生描述了另一代」。拷贝（慢、易失败的那一半）全部发生在按 claim 唯一的
`.tmp-<token>` 暂存目录里（见下文）；活目录在最后那几次 rename 之前一个字节都不动。
`import` 硬性要求包里带着 `export` 写的传输清单，并且在每根都暂存完成之后，把每个
已暂存文件再读一遍、逐一核对这份清单——完整字节数与 SHA-256，不只是上面那种廉价的
`.npy`/`.npz` 头部检查——核对全部在**任何 rename 之前**完成；任何不符(文件缺失、清
单未列的多余文件、字节数不对、哈希不对)都会让本次运行失败、清掉本次已暂存的副本，
活树保持不动。头完好、载荷在传输中被截断的 `.npy`，或字节数不变但内容被篡改的
`ann.bin`(它本来就没有头部)，靠的就是这一步才能被挡住。

包若**省略**了某个可选根（`kg_viz` 或伴生——主索引不算，缺主索引本来就硬拒），并不是
简单放着不管：如果盘上还留着上一代的活目录，这一根在这次发布里就**发布成空**——
按同一个伴生 → viz → 主索引的位置，把它 rename 成 `.old`，等这一代站住脚之后清掉，
和一次没有替换树的正常 swap 一模一样。没有这一步的话，包无伴生的同版本重发会让**旧**
伴生的 `parent_version` 照样对得上（版本号没变），stat 签名也不变，reader 就会一直
把它跟新主索引配对，尽管这次 import 根本没为它背书——这正是上面发布顺序要挡住的
「伴生描述了另一代」，只是这次是从「省略」这一侧撞进来，不是从「中途失败」。两根都带
build id 时这一闸同样会拒掉这种配对，但退休照做不误：它还覆盖没有 id 的旧产物，而且退休
那一代的目录本来也不该留在活索引旁边。如果
一个可选根在包里**和**活树上都不存在，不受影响：那仍然是普通的「没有伴生」形态，
照旧跳过。

包里 `kg_viz` 或伴生这个名字下若存在一个**普通文件而不是目录**，或一个**悬空软链**
（普通存在性检查会顺着链接看目标、于是漏掉它）——比如一次损坏的传输——同样不会被
读成「省略」：`import` 会在开始任何暂存之前拒绝整个包，而不是悄悄退休一个健康的
活根。

退休这个 rename 与 `swap_staging_directory` 的残留 `.old` 自愈共用同一套（见下文
「`.old` / `.tmp-<claim_token>` 残留与人工恢复」）：如果更早一次被打断的清理同时留
下了一个内容完好的 live 目录和旁边的残留 `.old`，退休该根时会先清掉那个残留
`.old`，再把 live rename 成新的 `.old`——和一次真正的 swap 得到的恢复完全一样，这
种形态在这里也不需要人工介入。

`import` 里每一个会毁灭性动盘的步骤，都在动手前那一瞬复验 claim——每次 swap、上面那种
退休、每根的回滚、每根的 `.old` 清理——验不过就既不 rename 也不删除。丢 claim 在不同
步骤上**含义不同**，因此呈现也不同：

- **swap 或退休期间丢失** —— 不再发布任何东西。这次已经发布的根保持原样：回滚它们和
  发布它们一样是毁灭性动作，而回滚同样要复验这把已经死掉的 claim，于是同样停手。命令
  会把每一个这样的根的活目录 / `.old` / 暂存路径，以及能复原它的那条 `mv` 逐根打出来，
  然后退出 `1`。
- **回滚期间丢失** —— 回滚走到哪停到哪。已经复原的根回到上一代；剩下的仍然是这次
  发布后的样子，并逐根打出各自的复原 `mv`。退出 `1`。如果这次回滚本来就是为了处理
  「Ctrl-C 打断了 swap 后的身份复读」，消息会同时点明两层原因。回滚 rename 中途撞上
  **文件系统错误**时同样就地停走——只是那一根不能再假定处于任何一种既定形态，于是
  改为逐路径报告实测的在/不在，以及人工恢复应该到达的终态，而不是给一条 `mv`。
- **最后清理 `.old` 期间丢失** —— 这次 import 本身**成功了**：每一根都已活着、身份也
  已复核无误，停下的只是上一代的删除——因为 claim 丢失之后，某个 `.old` 可能是第二个
  构建方自己的回滚副本。残留就是被点名那几根旁边的 `.old`，正是下面「残留」一节覆盖的
  形态（用 `rm -rf`，不是 `mv`，因为活目录已经是新一代）。命令仍然退出 `1`，免得这种
  残留被当成一次干净的运行。

以上三种情况都一样：动手之前先跑 `inspect`，确认没有别的构建方占着这本 notebook
（`build_claim: free`）。

import 的 claim 挡不住 indexing pipeline 切换发布新身份——插件启用是完全另一套机制，
所以这份包校验时对齐的身份要再读两次：一次在 rename 开始前（挡住落在拷贝暂存阶段的
切换），一次在主索引换上去**之后**（挡住落在 rename 本身期间的切换——第一次复读看不
到这种）。第一次复读本身若跑不完——同样是 Ctrl-C 或一次瞬时数据库错误——这时还没有
任何东西发布，因此不需要回滚：非 Ctrl-C 的读取失败一律转成 `ScaleBuildCliFailure`，
退出 `1`，本次已暂存的三根包按未发布对待、原样保留在盘上供检查（不像一次普通的暂存
失败——例如拷贝本身报错——那样被删除），可以直接重跑 `import`，不必重新导出；落在
这里的 Ctrl-C 仍按上文「拷贝暂存阶段的中断」处理——删掉本次 staged 的
`.tmp-<claim_token>`，退出 `130`。第二次复读若发现漂移，说明是这次发布自己让身份过期了：把已发布的每一根都
按发布的反序回滚到各自发布前的状态，然后 `import` 才拒绝。这次复读本身若跑不完——
Ctrl-C、或一次瞬时数据库错误——同样触发这套回滚：这项复核没能兑现的发布，不发布比
继续留着更安全。落在这里的 Ctrl-C 会在回滚跑完后重新抛出，因此这一支退出 `130`
（和上面检测到漂移那支固定退出 `1` 不同）；其它读取失败一律转成
`ScaleBuildCliFailure`，退出 `1`。以上任何一种情况下活目录都不会有任何改变，
已暂存的包也都留在盘上供检查；用当前 checkout 重新导出（或干脆重跑一次）即可。

#### Ctrl-C：屏蔽的是哪一段，build 被打断会留下什么

每次 swap **只有两次 rename** 屏蔽 `SIGINT`——`build`/`fold` 与 `import` 一视同仁，
因为屏蔽装在发布原语本身，不在某一个子命令里。Ctrl-C 落在 `live→.old` 与 `tmp→live`
之间会让这个 notebook 一个活索引都不剩，这是本通道唯一一个「Ctrl-C 会丢数据」的窗口。
信号是**延后**而不是忽略：这两次 rename 是毫秒级的，跑完立刻兑现中断。上一代安全落进
`.old` 之后的**删除**不受屏蔽：这时新一代已经活着，Ctrl-C 落在这段（可能是多 GB、
耗时数十秒的）清理期间会立刻兑现，而不是拖到删除跑完——中断留下的残留 `.old` 就是下面
残留一节本来就要覆盖的那种形态。

swap 原语在动手之前还会先清掉一种**陈旧的** `.old`——不是这次 swap 自己产生的，而是
更早一次 swap 自己的收尾没删干净留下的残留——这个预清理同样不受屏蔽：live 此刻确有
内容（下文「残留与人工恢复」一节说明的是它拒绝而不是删除的那一种、不同的形态），所以
删掉一个确认是陈旧的 `.old` 同样不可能让 notebook 变得没有活索引，中断落在这段删除
期间会立刻兑现。

各命令收到中断后的行为不同，因为只有 `import` 全程持有 claim（`build`/`fold` 的
claim 生生灭灭都在普通门面路径内部，见下面残留一节）：

- **`import`**：延后的中断兑现时若三根都已发布，就没有任何东西被放弃——命令说明这一点
  并以退出码 `0` 打出正常收据。落在**拷贝暂存**阶段的中断会删掉本次 staged 的
  `.tmp-<claim_token>`（全程持有的 claim 让它能精确点名自己的目录），退出码 `130`——
  首次导入也一样：「暂存在、live 不在」是首次拷贝的常态形，不是半程发布；只有
  `.old` 才算发布证据。在 rename 与最后清理 `.old` 之间，`import` 还会为每个已发布根
  多留一段 `.old`，专门给发布后的第三次身份复读用（见上文）；中断落在这段窄窗口里同样
  不被延后，只是把那一根的 `.old` 留给下一次 `inspect`/清理，和任何一次被打断的清理
  一样处理。
- **`build` / `build --fold`**：本命令自己从不持有 claim，等它能响应 Ctrl-C 时，
  自己那个暂存目录（如果确实 stage 过）用的 `claim_token` 早已看不见了，因此**一个
  目录都不删**。若中断落在**发布段**里，上一代在 `{dir}.old`、这一代在
  `{dir}.tmp-<token>`，命令会把两个路径连同恢复用的 `mv` 一起打出来——在 `inspect`
  显示出你预期的树之前不要删任何一个，那个暂存目录可能是几个小时构建成果的唯一
  副本。其余情况本命令只会指向 `inspect`；为什么这里说不出更具体的话，见下面
  「`.old` / `.tmp-<claim_token>` 残留」一节。

#### 两机 pin 清单

| 项 | 要求 | 不符时 |
| --- | --- | --- |
| 代码版本（迁移账本） | 生产库 `silicon_schema_migrations` 里记录的版本号必须恰好是 `1..N`（`N` 为构建机 checkout 的迁移数），不缺号也不重号，**且每条已记录的 checksum 与本 checkout 的 SQL 相同** | 组装仓库**之前**用裸连接预检，不等直接退出码 2。checksum 这一层挡的是「迁移条数相同、SQL 不同」（rebase、cherry-pick、手改过的文件）；恰好 `1..N` 这一层挡的是「账本有缺口」（例如 `1, 3, ..., N`，缺第 2 条）——单看 `max(version) == N` 看不出这种缺口，仓库自己的迁移器也会拒绝对着这种账本跑 |
| 笔记本身份 | `manifest.notebook_id` == `--notebook`（该键出现之前构建的包：`manifest.watermark_sources` 必须是本库 source id 的子集） | `import` 硬拒。校验里其它每一项（管线身份、维度、hnswlib）都是**部署级**事实，同一台机器上所有库都一样，所以少了这一条，`--notebook` 敲错就会把另一个库的索引发布到这里并开始服务 |
| 已发布 indexing pipeline | `manifest.pipeline_identity` 与该 notebook 当前发布的身份一致 | `import` 硬拒（不符会让检索侧整体丢弃 scale 核并**静默**退化） |
| `EMBED_DIM` / `EMBED_RUNTIME_DIM` | 生效维必须相同 | `import` 硬拒（不符会让 `open_ann` fail-open → **静默零召回**）；manifest 没有 `dim` 同样拒绝 |
| hnswlib | **严格相等** | `import` 默认硬拒；`--allow-library-mismatch` 可覆盖。`ann.bin` 没有格式版本头，失配可能被 fail-open 吞成静默零召回；任一侧版本未知也按失配处理 |
| `--from` 包路径 | 不得等于或位于该笔记本自己任一工件根（`kg_index`、`kg_viz`、source-partition 伴生）之内，不得在它们的 `.old` 之内，也不得在 `prepare_staging_directory` 会为其中任何一根清理的 `.tmp`/`.tmp-<token>` 暂存目录之内 | `import` 硬拒，退出码 `1`，任何拷贝之前就报错——否则发布会把该根挪成 `.old` 再删掉（若是 `.tmp*` 暂存目录，则在拷贝开始之前就被 `rmtree`），静默删掉操作员自己的输入包 |
| 在场的 `kg_viz` 根 | 包里带的 `kg_viz` 目录必须能被 serving 侧的 `load_viz_index` 读回（manifest.json、viz.npz、viz_adj.npz 齐全且自洽） | `import` 硬拒——空的或残缺的 viz 目录否则会原子地顶掉健康的活 viz 根、被 serving 侧读成「没有 viz」，而 import 还报成功。单纯省略 `kg_viz` 的包不受影响 |
| 主索引数组头部 | 每个必需的 `.npy`（含 `idf.npy`、`chunk_index.npy`——此前两者都不在头探清单里）都要有可读头部，不论 manifest 是否声明了它的条数；`graph.npz` 要有可读矩阵形状（只读头部：多 GB 的包也是毫秒级）。声明了条数的额外还要行数相符：`idf.npy` 对 `n_nodes`（与 `node_ids.npy` 同一条），`chunk_index.npy` 对 `n_chunks` | `import` 硬拒，并在消息里点名该文件为 `truncated or malformed`（或行数不符）。文件在场却读不回来，此前被当成「没检查」跳过：包照样发布、顶掉健康的活索引，随后才被 `load_scale_index` 拒读，笔记本在有人发现之前一直没有 scale 核。manifest 没有声明某数组的条数、或声明了包里不带的那个数组，可读性检查仍然生效，但行数比对不受影响（older-index-stays-valid） |
| source-partition 伴生格式版本 | 包内伴生根、以及导出前的活伴生根，manifest 的 `format_version` 都必须等于本 checkout 的 `SOURCE_PARTITION_FORMAT_VERSION`；只查根清单，不逐个来源分区——每来源清单的同款闸由 reader 在读取时自己兜底，只让那一个来源退化成「不可用」，根级这一步防的是「一次性顶掉整份健康伴生」这个更重的伤害 | `import`/`export` 均硬拒，消息点名 `format_version` 并说明包/活伴生是旧格式导出、需用当前 checkout 重新构建或导出。此前只要 `parent_version`/`parent_build_id` 配对成功就照发布/照导出，旧格式伴生会被 reader 同一道闸立即判 `unavailable`——一次把健康的活伴生换成不可用的一代 |
| 传输完整性 | 包必须带 `export` 写的 `transfer_manifest.json`（逐文件完整 SHA-256 + 字节数）；`import` 暂存的每个文件都必须与它逐一相符（路径集合一致、字节数一致、哈希一致） | 清单缺失或不可解析：`import` 直接拒绝（退出码 `2`，任何暂存之前）；已暂存文件与清单不符：本次运行失败（退出码 `1`），消息点名第一个缺失/多余的文件，或第一处字节数/哈希不符，并清掉本次已暂存的副本——两种情况活树都不受影响。头完好但载荷在传输中被截断的 `.npy`，或字节数不变但内容被篡改的 `ann.bin`（本来就没有头部），都是只有这一步才能挡住的形态，上面那些只读头部的检查看不见它们 |
| numpy / scipy | 建议相同 | 只告警：npy/npz 带格式版本，失配会响亮失败 |
| 生产 `.env` | 构建机必须用生产 `.env`（storage 根可以不同） | 无自动检查——这是运维纪律 |

工件本身是可移植的：manifest 无机器绑定，npy/npz 平台无关，hnswlib `.bin` 是数据。
真正的风险全在上表里：`backend/requirements.txt` 虽然钉死精确版本，但两台机器未必装自
同一版锁文件（或根本不是按锁安装，例如 `SKIP_INSTALL=1`），漂移仍可能发生。
每次构建都会把 `library_versions`（hnswlib/numpy/scipy）写进 manifest，`inspect` 会
把它和本机版本一起打出来。

#### 连接预算

这条通道用的**不是**连接池里的连接：

- 服务侧每一个并发 scale 构建占一条专用非池化连接（锁会话，全程持有）；
- 服务侧每一次独立 viz 重建也占一条，持续时间是那次重建（短得多）——它取的是同一把
  claim，见上文；
- 本 CLI 每次 `build`/`export`/`import` 占一条（锁会话，全程持有）；
- `inspect` 的锁探测也开一条，拿到即刻释放；
- 迁移账本预检另开一条裸连接，读完就关。

锁会话（构建锁与 `inspect` 的锁探测共用同一个专用连接口径）自带客户端传输超时：
`connect_timeout=5`（秒，握手）与 `tcp_user_timeout=6000`（毫秒，已建立连接上的
send/recv）。这两项挡的是验锁查询本身的 `statement_timeout`（5 秒）挡不住的那部分——
`SET`/查询在网络或数据库僵死时的客户端等待——因为验锁在持有进程级构建互斥锁期间执行，
不加界会让全部 notebook 的状态查询与准入一起被拖到 TCP keepalive 才能发现死连接
（约 80 秒起，视平台而定）。`tcp_user_timeout` 依赖 OS 的 TCP 栈支持：生产 Linux 部署上
真正生效；本机 macOS 开发环境上 libpq 会静默忽略这个参数，退化为纯 keepalive 兜底——这是
预期的平台差异，不是回归。

`max_connections` 紧的部署要把「服务池上限 + 服务侧构建锁会话上限 + 同时在跑的 CLI 条数」
一起算进去。两种拒绝都表示「现在别建」，但**分开上报**，因为只有一种是在说这个 notebook：

- **别人占着**：服务侧报 `already_building`，既有的待办条目原样不动；CLI 退出码 `1`；
- **没有空余锁会话**（本进程的预算耗尽）：服务侧把请求**存放**起来等下一个槽位并报
  `queued`（也就是稍后真的会跑）；CLI 退出码 `1` 并在消息里点名预算，`inspect` 报
  `build_claim: unknown`，而不是凭空说有人在建。

第三种情况和预算耗尽同款上报，理由一样——**锁后端本身探测失败**（专用连接开不出来，
或 `pg_try_advisory_lock` 报错）：这同样不是在说这个 notebook，所以取 claim 的命令
（`build`/`export`/`import`）都会干净拒绝，消息点名锁后端不可用、什么都没改；
`inspect` 同样报 `build_claim: unknown`，而不是让裸数据库异常逃逸成一段 traceback。

#### PgBouncer 前提

锁是 **session 级** 的 `pg_try_advisory_lock(namespace, key)`。PgBouncer 的
**transaction pooling** 下，同一 client session 的后续语句可能落到别的后端连接，
session 级 advisory lock 的持有者语义就不成立了。这条通道要求 **session pooling
或直连**；transaction pooling 后面跑它等于没有互斥。

#### 排查独占锁持有者（`pg_locks`）

批 3·W1 PR-3（§4.3）把这把锁变成删除作业相位 4（清扫磁盘产物前）也会取的
**同一把**每 notebook 独占锁——一个 namespace+key 现在同时覆盖「有人在
构建/fold/import 这个笔记本的 scale 索引」与「有人正在删这个笔记本」。
每个持有（或正在尝试持有）这把 claim 的会话都把
`application_name` 设为 `silicon-notebook-notebook-exclusive-lock`
（本次改动前是 `-scale-build-lock`——只查旧名字会一无所获）：

```sql
SELECT pid, state, query_start, wait_event_type, wait_event, query
FROM pg_stat_activity
WHERE application_name = 'silicon-notebook-notebook-exclusive-lock';
```

要查某个 `pid` 具体持有**哪个笔记本**的 claim，需要联查 `pg_locks`
（`classid`/`objid` 就是 `app/repositories/scale_build_lock.py` 里
`advisory_lock_key`/`advisory_lock_oid` 算出的 namespace/key——key 是
notebook id 的 CRC32 哈希，不是 id 本身，没有直接反查 `notebooks` 的
SQL；就近查该 `pid` 连接时间附近的应用日志里的 notebook id，或者从你已知
的 `notebook_delete_jobs`/某个在跑的 `build`/`fold`/`import` 缩小范围）：

```sql
SELECT l.pid, l.classid, l.objid, a.application_name, a.query_start
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'advisory' AND l.classid = 1396919362;  -- 0x53434C42
```

如果查到的 `pid` 属于某条正 `running` 的 `notebook_delete_jobs` 行，那就是
那次删除持有着这把 claim——它在相位 3（rows）开始前取一次，贯穿相位
3/4/5，直到相位 5 提交后才释放（若因拿不到 claim 而落 `queued`，那说明
它压根没拿到过 claim，见上文「笔记本删除作业」）。如果属于某条
`kg_build_jobs` 行或某个 W-CLI 进程，那就是一次普通的 scale 构建/fold/
import 照常持有它。

#### `.old` / `.tmp-<claim_token>` 残留与人工恢复

swap 序列是 `live → .old`、`tmp → live`、`rm .old`。第二步失败会自动把 `.old` 换回去；
连回滚都失败时 `.old` 会留在盘上，并在异常 note 里点名路径。人工恢复：

```bash
# 先确认没有构建在跑（inspect 的 build_claim 是 free），再换回
mv /data/storage/kg_index/nb-xxx.old /data/storage/kg_index/nb-xxx
```

只有两次 rename 屏蔽 `SIGINT`；紧接着的 `rm .old` 不受屏蔽（见上文「Ctrl-C」一节），
所以一次完整发布之后，`.old` 也可能是**被打断的清理**留下的——这种情况下 live 目录
本身没问题，恢复方式一样：先确认没有构建在跑，再删掉它（用 `rm -rf`，不是
`mv`，因为 live 已经是新一代了）。

在动手之前，每次 swap 还会检查一种**拒绝处理**而不是清理的形态：`.old` 在场而
`live` **不在**。这说明**更早**一次 swap 在它自己两次 rename 之间被打断，`.old`
是唯一幸存的一代——在这里删掉它，等于在尝试替换它的那次 rename 还没跑之前就先
毁掉唯一副本，如果那次替换随后失败，两代就全没了；这正是这项检查要堵住的旧
bug。命令会以退出码 `1` 结束，消息点名两条路径与确切修法：

```bash
# error: /data/storage/kg_index/nb-xxx is absent while
# /data/storage/kg_index/nb-xxx.old exists — 先手动恢复：
mv /data/storage/kg_index/nb-xxx.old /data/storage/kg_index/nb-xxx
# 再重新跑构建。这一步没有 rename 也没有删除任何东西。
```

先确认没有构建在跑，跑这条 `mv`，用 `inspect` 确认恢复成正常的单代形态，再重跑。
这和上面「live 在场、`.old` 也在场」的形态是两回事：一旦 live 恢复，旁边留着的
`.old` 就只是普通的陈旧残留，**下一次** swap 尝试自己就会先清掉它——同样不受
屏蔽，和上面被打断的清理一样——不需要人工介入。`import` 的可选根**退休**（见上
文）共用同一套自愈：残留在一个内容完好的 live 旁边的 `.old`，会在退休这个 rename
之前以同样不受屏蔽的方式先清掉，所以更早一次被打断的清理，同样不会挡住下一次
退休该根。

`import` 还会把每一根的 `.old` 多留一段——`keep_old`——专门给主索引换上去之后的
第三次身份复读用（见上文「两机 pin 清单」与「Ctrl-C」）。复读对得上就照常用不屏蔽的
方式删 `.old`；对不上则回滚而不是删除：对每一个已发布的根，按发布的反序，把刚发布的
那棵树换回它自己的暂存名，若之前存在上一代则把 `.old` 换回 `live`——两次 rename，
`SIGINT` 在整个反向循环上被延后，和正向发布同款。中断落在这里不会退出 `130`：延后会
先跑完回滚，`live` 全程未变，`import` 仍然以退出码 `1` 给出常规的「管线身份变了」拒绝
——和上面发布循环「没有任何东西被放弃」是同一个契约，只是这次是撤销发布的循环，不是
做出发布的循环。

同一套回滚还覆盖第三次复读**跑不完**的情况，不只是它跑完之后发现的漂移：Ctrl-C
或一次瞬时数据库错误落在这次读取上，都会触发同样的反向 rename 回滚，`live` 全程
未变，已暂存的包留在盘上供检查——两条路径殊途同归。不同的只是命令随后怎么退出：
Ctrl-C 会在回滚跑完后重新抛出，所以**这一支会退出 `130`**（和上面那支检测到漂移
后固定退出 `1` 不同）；其它任何读取失败都会转成 `ScaleBuildCliFailure`，点名具体
错误并确认回滚已完成，退出 `1`。只有一次既跑完又对得上的复读，才会走到上面两段前
的那个不屏蔽 `.old` 清理。

暂存路径是 `{live}.tmp-<claim_token>`——每个 claim 一个目录，不再是固定共享的
名字。这堵上了旧的固定路径 `{live}.tmp` 留的一道腐化竞态：锁会话中途死掉不会让
进程停下手里的写，而随后合法拿到这个空出来的 claim 的第二个进程，过去会重置并
复用第一个进程还在写的**同一个**目录，两边的写在各自 swap 之前就可能交错。token
来自持有这个 claim 的跨进程锁会话；调用处根本没有这种锁时（直接调用的 builder、
测试替身），退而给一个随机的。`prepare` 每次只清理**自己这个 token** 的残留——
复用同一个 `claim_token` 重试（同一次构建尝试、瞬时失败后重来）会拿到干净目录，
而**另一个** claim 的 `.tmp-<其他 token>` 完全不碰；唯一例外是不带后缀的旧形
`.tmp`，那个名字早于这套方案，不可能还有活跃写入者在用它，因而作为一次性兼容清理
被丢弃。`swap` 也只 rename 调用方明确给出的那一个目录。

正因为每个 claim 的暂存目录各自独立，**除了那个 claim 自己，没有人分得清某个
`.tmp-<token>` 是还在写的构建、还是僵尸留下的残局——所以任何人的
`.tmp-<token>` 都不会被自动删除。** `inspect` 会把找到的每一个 `.tmp-<token>`
（以及不带后缀的旧形 `.tmp`）连同大小列进 `leftovers`；动手 `rm -rf` 之前先对照
`build_claim`（仍拿不准就查两台机器的进程列表）。

各命令在 Ctrl-C 上的行为不同，因为只有 `import` 全程持有 claim：`import` 全程
都知道自己的 token（它取的 claim 覆盖暂存**和**发布），所以拷贝阶段的中断能精确
删掉本次创建的目录。`build` / `build --fold` 是在普通门面路径内部取、还路径内部
就还的 claim——等这条命令能响应 Ctrl-C 时，token 早已看不见了，所以它什么都不删；
残留和其它任何一个一样，交给 `inspect` 报告、由人来判断。逐命令的确切行为见上面
的 Ctrl-C 一节。

另外 `inspect` 的 `build_claim` 有三个取值：`free`、`held_elsewhere`、`unknown`。
最后一个合并了两种成因——都不是关于该 notebook 的陈述，所以归成同一个值：本进程没有
空余的专用锁会话去探测，或者探测本身失败了（锁后端不可用）；两种都是关于**这次
CLI 运行**的陈述（见上面的连接预算）。

#### allow_pickle 来源约束（安全）

`node_ids.npy` / `ann_labels.npy` 是 object 数组，服务加载时用 `allow_pickle=True`
反序列化——那等价于**任意代码执行**。所以：**只 import 你自己在受控机器上构建的工件**。
不要接收、也不要转发来路不明的包。`import` 的校验只读 `.npy` 的**头部**（形状/计数，
不反序列化），所以校验本身不构成执行面，但**发布之后**服务真正加载时会 unpickle。

### 大库检索热路径

索引 KG 检索在 ANN 生成候选后仍必须保持有界。孤立节点排序降权只对每个候选执行带索引的 `EXISTS`，并且只返回已有连接的候选 id，绝不能拉取 hub 的完整邻边；canonical fold 只能通过 `cluster_fold_rows` 读取 scored id 的映射。并发推理子查询按 scale-index 实例和工件类型共享一次惰性 ANN 加载。这些优化不改变检索 id、score、阈值、PPR 行为或召回。

增量 KG fusion 在已有可用 object ANN 时也不再读取所有既有 concept payload；该全量读取只保留在
互斥的无 ANN brute-force/threshold 分支。Scale-index PPR 仍遍历算出同一全局 min/max 所需的每个
分数，但生产 hydration 只保留配置的 stable Top-K，不再排序/物化全部 chunk 排名。tie 保持输入
顺序，有限结果必须是无界诊断结果的精确前缀。

当前 scale-index 全量构建与 delta fold 还会写入 `chunk_ann_source_names.npy`、`chunk_ann_source_codes.npy` 和 `chunk_ann_source_counts.npy`。这些紧凑、逐行对齐的文件让收窄来源的 chunk ANN 在 HNSW 进入 Top-K 前拒绝未选行。历史已发布索引仍可加载，但在该 notebook 重建或 fold 之前，收窄的 chunk/元素检索会使用有界来源内 FTS；若部署后立刻需要跨语言的限定来源语义召回，应重建对应 scale 索引。当 manifest 声明 `has_chunk_ann_sources=true` 却缺文件、行数不一致或来源代码越界时，整份工件判不可用，不能静默削弱来源边界。

同一份 `viz.npz` 现在还会写入有界图视图使用的稳定度序与按 source 的边 order/indptr。历史 compact 与旧 JSON 工件继续可加载，只在首次使用时派生一次；重建后这笔成本移到工件发布阶段。有界核心图只枚举 kept 节点的出边段，再恢复原边流顺序。多参考库 PPR 仍按需构造，但有序 participant 图只装配、归一一次，不再每挂一个库就复制一遍累计 CSR；差分测试钉住历史 PPR 分数与排序。后台维护任务进入互相独立的固定重型/轻型 worker 队列，突发提交只增加队列项，不再增加同量阻塞 OS 线程；排队披露仍只含脱敏元数据。

默认 `SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED=true`，所以同一个离线 index 命令还会在主 scale 工件发布后重建 `<storage>/kg_index_partitions/<notebook-id>`。伴生产物通过临时目录原子换入，每个可见来源使用一个 SHA-256 直寻目录，校验每个 partition payload 的摘要，并绑定当前主 manifest version **以及那一次构建的 `build_id`**（见上文「代次配对」——即使 version 没变，来自另一次构建的伴生产物也读不出来）。伴生产物构建失败、越界或损坏不会影响既有 scale 索引，但 reader 会保持 unavailable；旧格式伴生产物必须重建。修复来源事实覆盖或按产品文档调整来源子图护栏后重新执行 index 命令；不要在不同 scale-index 代次间复制伴生产物根目录。可单独关闭 `SOURCE_PARTITIONED_PPR_ENABLED` 而保留文件。

生产回归时，先用 `python3 scripts/diag.py incident` 和 `python3 scripts/diag.py slow --since 6 --deep` 抓线程栈与慢阶段拆分。在 `_retrieve_scored` 事件里分别比较 `candidate_ms`（再看其 `scale_index_ms` / `kg_ann_open_ms` / `kg_ann_knn_ms` / `kg_delta_ms` / `kg_lexical_ms` 拆分）、`hydrate_ms` 与 `fold_ms`；候选数很小时，hydration 不得随全库关系行或 cluster 行数增长。前后版本验收使用下一节的 exact 回放对照。

### 检索回放对照(`scripts/replay_retrieval.py`)

性能优化改动前后,证明"检索效果不变"的验收工具:拿一份固定问题集跑 reasoning 检索原语(`federated_retrieve` + `ppr_retrieve`),**不调用任何答案 LLM**,把命中的 id/分数序列存成 JSON;两次运行的输出可逐问题 diff。

```bash
# 记录一次（需绑定 `chunk_embedding`，使用真实查询向量；仅读检索原语，不需要 chat 模型）
python scripts/replay_retrieval.py --notebook nb-xxxx --questions questions.txt --out before.json

# 报告路径 A/B 必须加 --report-run；否则不会触发只对报告生效的
# CHUNK_FTS_WITH_ANN_ENABLED 分支。
CHUNK_FTS_WITH_ANN_ENABLED=false python scripts/replay_retrieval.py \
    --notebook nb-xxxx --questions questions.txt --report-run --out ann-only.json
CHUNK_FTS_WITH_ANN_ENABLED=true python scripts/replay_retrieval.py \
    --notebook nb-xxxx --questions questions.txt --report-run --out ann-fts.json
python scripts/replay_retrieval.py --compare ann-only.json ann-fts.json \
    --mode topk --k 30 --summary-only

# --full:额外跑一遍完整 reasoning 编排层(plan/reflect 用固定子查询 + 立即 answer 的 stub 代替 LLM,
# 验证编排层改动的确定性部分等价),子查询从 plan.json 里取
python scripts/replay_retrieval.py --notebook nb-xxxx --questions questions.txt \
    --full --plan-file plan.json --out before.json

# 改动后重新记录一次,再对照两份输出
python scripts/replay_retrieval.py --notebook nb-xxxx --questions questions.txt --out after.json
python scripts/replay_retrieval.py --compare before.json after.json                  # --mode exact(默认):id + 分数序列须逐位相同
python scripts/replay_retrieval.py --compare before.json after.json --mode topk --k 30  # 只比较前 k 个 id 的集合重叠率与序(允许分数因 float32 化等改动而漂移)
```

`questions.txt` 每行一个问题;`plan.json` = `{"<问题>": ["子查询1", "子查询2", ...]}`。**必须从主 checkout 根目录运行**(`.env` 按当前工作目录加载,与 `batch_ingest.py` 相同)。`--owner` 复用与 `batch_ingest.py` 相同的属主解析(大小写不敏感,默认 = `"admin"`)。`--report-run` 给每个问题独立创建一次报告 retrieval run，避免第一个 FTS timeout 把后续所有问题的词法贡献都熔断掉；因此它测的是边际召回与单问耗时，不是完整报告共享熔断后的墙钟时间。`--summary-only` 只打印汇总 overlap/pass 数和前后耗时分位数，不打印问题或命中 id；两份原始记录 JSON 仍含敏感问题/检索 id，不要回帖。

退出码即验收结果,可直接接入 CI/脚本判定:`0` 成功(记录模式)或 `--compare` 全部一致;`1` `--compare` 发现不一致(两次运行结果有差异);`2` 对照发生前的前置条件失败（`retrieval_query_embedding` 未绑定、notebook 不存在、或属主用户不存在）——CLI **直接报错退出**,绝不用零向量静默跑出误导性的"零召回"对照结果。

### 一键准备所选来源 Shadow（`scripts/prepare_selected_source_graph.py`）

已有部署先停止 API 和全部后台 writer，再从仓库根目录运行：

```bash
# 先把 schema 迁到本构建——准备命令本身从不迁移
bash scripts/cli.sh database migrate \
  --env-file /path/to/deployment.env \
  --confirm-service-stopped
PYTHONPATH=backend python scripts/prepare_selected_source_graph.py \
  --env-file /path/to/deployment.env \
  --confirm-service-stopped
```

env 文件必须已经存在，避免生产路径拼错后静默操作本地默认数据库。对该命令而言，这个文件是权威 settings 来源，shell 已导出的变量不能把维护重定向到另一套数据库/存储目录。最终原子修改会保留既有 env 文件的 mode、owner、group 及系统支持的元数据；只有新建 receipt 被强制设为 0600。确认参数只是运维人员声明已经停服，脚本不会代替你停止服务。它固定覆盖当前数据库的全部 notebook，并在数据库阶段持有中央离线维护锁。执行态依次为：

1. 先运行 `database migrate --env-file <同一个文件> --confirm-service-stopped`（见上）：带 `--env-file` 时它与本命令一样只按该文件选库，不论 shell 导出了什么，两条命令作用于同一个库。命令随后以 [schema guest](#schema-归属只有服务和-database-migrate-迁移) 方式打开 repository——从不迁移、从不 seed；库不是本构建的 schema 时以 `schema_not_current` 失败、退出码 3，提示原因和解决办法，什么都不改——并枚举全部 notebook。
2. 按 notebook 持久页游标续跑来源反查索引；当前代次已完成则跳过，KG 代次漂移先失败关闭，下次按新代次重建。
3. 通过既有的来源/代次账本续跑 source-fact 投影；存在 busy、无代次、failed 或 incomplete 来源就阻断启用。
4. 按当前 KG 版本和可见来源数复验主 scale manifest 与来源 partition root；当前完整产物直接跳过，否则调用普通有界 builder 重新发布并再次复验。
5. 在维护锁仍持有时独立对账每个 notebook 的来源事实；receipt 只记录计数和稳定状态码。
6. 关闭 repository 并释放锁；只有此后才原子把 env 文件改成 `SOURCE_SUBGRAPH_PPR_ENABLED=true`、`SOURCE_PARTITIONED_GRAPH_ARTIFACTS_ENABLED=true`、`SOURCE_PARTITIONED_PPR_ENABLED=true` 和 `SELECTED_SOURCE_GRAPH_ROLLOUT_MODE=shadow`。

默认 0600 receipt 位于 `STORAGE_DIR/maintenance/selected-source-graph-deployment.json`。它只作无正文执行回执，权威状态仍是数据库账本与 artifact manifest。重复运行会重新验证全部状态、从已提交页面续跑、跳过当前有效工件；失败会写稳定 phase/code、保持四个 env 配置不变并非零退出。成功后重启部署，使其读取新 env。Shadow 不进入公开 API、轨迹、stream 或 UI，也不会改变检索结果。

### 所选来源图质量门（`scripts/eval_selected_source_graph.py`）

启用用户可见的所选来源图通道前，必须在同一份冻结 model/corpus/source contract 下，把强制 golden cases 分别以历史 baseline 和 graph-enrichment shadow 运行一次。将这份配对 observation JSON 放在部署自己控制的受信工件目录，然后运行：

```bash
PYTHONPATH=backend python scripts/eval_selected_source_graph.py \
  /trusted/eval/paired.json \
  --output /trusted/eval/selected-source-attestation.json
```

退出码 `0` 表示硬隔离/baseline 不变量、逐案例与汇总质量护栏及成本护栏全部通过；退出码 `2` 表示 rollout 被阻断，并逐项打印失败原因。输出 attestation 刻意不含问题、答案正文、evidence/citation/source id 或 excerpt。它的 SHA-256 摘要只检测意外修改，并不是签名或授权边界。输入和输出都应保存在受信位置、限制写权限，并在任何 active rollout 前钉住期望 corpus signature 与精确 model/sampling contract。`shadow` 不改变用户可见输出，因此不需要 attestation。

`--golden` 只是诊断覆盖项。它的输出可以本地检查，但 production 激活只接受随当前版本发布的 canonical suite 摘要；削弱或替换案例不能产生可激活工件。

发布默认值已经启用 `SOURCE_SUBGRAPH_PPR_ENABLED`、partition 发布/读取，并把 `SELECTED_SOURCE_GRAPH_ROLLOUT_MODE` 设为 `shadow`；该控制态只存在于运维内部 telemetry，用户可读日志与 UI 会过滤它。超大来源应先构建或刷新 partition 伴生产物，再判断 shadow 覆盖。canonical gate 通过后，配置受信 attestation 路径及精确 corpus/model pin，再依次走 `allowlist` 或稳定 hash `rollout`，最后才考虑 `on`。回滚只需把 `SELECTED_SOURCE_GRAPH_ROLLOUT_MODE=off`，会立即恢复历史 `B`，无需删除工件。不同 corpus signature 或 model contract 之间禁止复制 attestation。

### 合并两个共享 base 库的部署(`scripts/merge_dbs.py`)

全局问答会话和任务按用户归属保留，在既有用户身份并集之后独立合并，不受笔记本导入集合限制。同一记录标识且用户相同以主库为准；记录标识对应不同用户、任务与对话归属不一致，或同一请求标识对应不同任务时拒绝合并，不静默丢弃数据。导入的进行中任务转为已中断。被导入的会话保留它的公开分享 token 与读取水位，与笔记本会话那三列同一裁决：合并是把两个部署调和成一个，不撤销任一侧已经发出去的链接。原始引用保持不变；指向已舍弃公共库资料的引用可能无法再打开，需要重新提问。

离线、非破坏性工具,用于把两个各自独立部署、但**共享同一个公共知识库**(同一个 base notebook id)的 silicon-notebook 实例合并成一个。保留哪侧的 base 由 `--keep-base` 指定(通常选更全的那侧)——运行时会先打印两侧 base 的统计(`sources`/`chunks`/`knowledge_objects` 计数)供核对;两侧其余(个人)notebook 原样全部并入,包括各自持有的参考库挂载边(`notebook_bases`)。源库的 `.db`/storage 文件只读,工具始终写出全新的 `--out` / `--out-storage`。两侧输入允许是旧 schema 版本——合并前会先各自迁移到最新(在私有临时副本上进行,不改动源文件)。多领域部署下一侧可能不止一个公共知识库:本工具不支持这种形态、也不会替你猜——若任一侧存在不止一个 `tier='base'` 的 notebook,会立即中止并点名是哪一侧、列出全部候选,而不是自作主张选一个。

```bash
PYTHONPATH=backend python scripts/merge_dbs.py \
  --db-a A/silicon_notebook.db --storage-a A/storage \
  --db-b B/silicon_notebook.db --storage-b B/storage \
  --keep-base a \
  --out merged/silicon_notebook.db --out-storage merged/storage \
  --assume-same-users
```

- `--keep-base a|b` —— 保留哪侧的 base notebook(通常选更全的那侧)。
- `--assume-same-users` —— 两库存在相同 user id 时必须加此项,用于确认两侧确实是同一个人的账号,否则工具会中止以避免内容归属错乱。
- `--dry-run` —— 只迁移+校验+打印将会导入哪些 notebook,不产出任何文件;即使 `--out` 已存在也能预览。
- `--force` —— 覆盖已存在的 `--out` 文件。

前提条件:两侧各自必须恰好有一个 `tier='base'` 的公共知识库(见上);除共享的 base 外,两库的 notebook id 不得重叠——一旦撞车,工具会中止并列出冲突的 id。

**重要提醒:** `--db-a`/`--db-b` 要指向已静置(先停服务)的数据库文件。工具只拷贝 `.db` 文件本身,正在运行的部署若有未落盘的 `-wal` sidecar 不会被带上——直接对着运行中的实例合并可能静默丢失最近的写入。(工具自身做 schema 迁移时的写入会在使用前 checkpoint 回 `.db`,这部分是安全的;这条提醒针对的是你提供的源文件本身。)

**落败一侧 base 自己的参考库挂载边:** 合并后保留的 base notebook(`--keep-base` 那一侧)只保留它自己的参考库挂载边;如果**另一侧**的 base notebook 曾挂载过别的参考库,这些挂载边不会被带过来——这和该 base 名下其它 notebook-scoped 数据(它自己的 sources、chunks、knowledge objects……)的既定规则完全一致。两侧其它(个人)notebook 自己持有的挂载边则原样全部并入,不受影响。

**群组与授权边(群组知识共享):** `groups` 与 `group_members` 按**主库优先的全局并集**合并
——与 `users` / `agent_profiles` / `agent_access_tokens` 同一套处理,因为这两张表都不挂
notebook,不存在「被副库 notebook 筛选排除掉」这回事。去重按主键(`groups.id`,以及
`(group_id, user_id)`),所以副库里与主库撞 id 的行是**整行丢弃**而不是逐字段合并。组 id
一律是随机 uuid,正是为了让跨部署撞车不会偶然发生。

`notebook_grants` 则是**按 notebook 范围**导入,两条口径并不一致。这个错位是孤儿授权边的
**唯一**来源(平时删组走的是同一个写事务、先删边再删组),所以合并自己负责清扫:
`sweep_orphan_group_grants` 在全局并集合并**之后**(那一步才决定 `groups` 的最终并集)、
`PRAGMA foreign_key_check` **之前**运行,删掉 `principal_type` 为 `group` / `group_admins`
且 `principal_id` 不在 `groups` 里的行并打日志计数。这件事不能交给数据库:`principal_id`
是刻意无外键的多态列,`foreign_key_check` 永远看不见这类行。判据只认两个**群组**主体——
`user` / `everyone` 的 `principal_id` 根本不指向 `groups`,一起扫等于删掉两类完全正常的
授权。留着孤儿边不会立刻越权(谓词 join `group_members` 落空即判假),但库主的共享管理列表
会永久挂着一条指向不存在的组的记录;更糟的是将来某个部署里凑巧新建一个同 id 的组,这条边
就会**复活成真授权**。

指向**非存活 base** 的授权边随那本 notebook 名下的其它数据(挂载、来源、知识对象……)一起
丢弃,与上一段是同一条 caveat。合并完成后请逐库复核共享管理列表:凡是保留下来、但指向的
群组成员来自另一侧的边,都应重新确认一次。

**被导入 notebook 的图谱状态与「图谱分析」产物一律归零:** 从副库带过来的每个 notebook,其图谱构建状态与「图谱分析」报告的预计算产物都不保留(前者导入后清空,后者根本不导入)。两者都是派生数据,而且它们记录的版本戳只在原来那个库里有意义——留着会让分析报告拿源库的版本戳去比合并库的当前状态,得出「这份数字比当前内容还新」这种本不该出现的告警。归零之后这些报告如实显示为「从未计算过」,由下面那次「刷新图谱」连同主题板块一起重新算出来。只有一样随合并带过来:仍带着概念簇的 notebook 拿回一条状态行,只记源库已发布合并所用的概念合并规则(`concept_seed_version`,其余列取默认值,所以照样读作从未构建),这样在那次重建之前新上传的内容仍进它已有的合并后知识对象。

合并完成后,把 `merged/` 产出(db + storage)部署到要保留下来的那台主机,首次启动后在 app 内触发一次索引重建(「重建索引」/「刷新图谱」)以重新生成 `kg_index`/`kg_viz`/ANN 等未被拷贝的产物。

### 补齐存量待批晋升候选的目标公共知识库(`scripts/backfill_promotion_targets.py`)

升级到 `SCHEMA_VERSION>=20`(多领域参考库)会给 `promotion_candidates` 加一列
`target_base_id`,但迁移只加列、**不回填**存量行。任何在升级前就已创建、此时仍处
`proposed`/`under_review` 的晋升候选,`target_base_id` 都是空串,批准时会失败
(target_base_id 只在候选首次提交时可设,没有别的接口能事后补写)。如果部署库里可能有
这类存量候选,升级后先跑一次本工具处理;它按 propose 时同一条规则解析每一行的目标——
经该候选所属 notebook 已挂载的公共知识库(挂 0 个则阻塞、恰好 1 个自动解析、多个则需要
显式指定),复用同一个 `GovernanceStore.mounted_public_base_ids` 判定,不另写一份。

```bash
PYTHONPATH=backend python scripts/backfill_promotion_targets.py --db .local/silicon_notebook.db list
PYTHONPATH=backend python scripts/backfill_promotion_targets.py --db .local/silicon_notebook.db apply \
  [--set NOTEBOOK_ID=BASE_ID ...] [--dry-run]
```

- `list` —— 只读报告:列出每条 `target_base_id` 为空的 `proposed`/`under_review` 候选,
  按 notebook 分组,附带该 notebook 已挂载的公共知识库与每条候选的解析结果预览。
- `apply` —— 为每条能无歧义解析的候选(自动解析,或经 `--set` 指定)写入
  `target_base_id`;仍阻塞(该 notebook 未挂载任何公共知识库)或仍有歧义(挂了多个、
  又没给匹配的 `--set`)的候选原样不动并在报告里列出,挂载/补 `--set` 后再跑一次即可
  只处理剩下的部分。默认直接写库(与 `merge_dbs.py` 的约定一致);加 `--dry-run` 只
  预览、不写库。
- `--set NOTEBOOK_ID=BASE_ID` —— 给挂载了不止一个公共知识库的 notebook 显式指定目标,
  必需时才用,可重复用于多个 notebook。目标若不在该 notebook 的挂载集合内,整次运行
  会在任何写入之前直接中止(不会出现部分写入)。

和 `merge_dbs.py` 「总是写全新输出」的约定不同,本工具直接就地修改你给的 `--db` 路径;
它是 [schema guest](#schema-归属只有服务和-database-migrate-迁移)：从不迁移这个文件，库不是本构建的 schema
时以退出码 3 拒绝（提示原因和解决办法）。解决办法指向这个文件：对它设置 `DATABASE_URL=sqlite:///<该路径>` 后停服运行
`database migrate`，或以该库启动一次升级后的服务。

**重要提醒:** 运行 `apply` 前请先停止后端服务——本工具直接打开 `--db` 文件且不设
`busy_timeout`,若后端正持有该库的活跃事务,同时写入可能相互冲突。
### 回填存量 knowhow 格子的 Markdown 格式(`scripts/backfill_knowhow_md.py`)

Knowhow 表格已经对新导入/追加的数据、以及格子级「整理格式」操作自动做 Excel 习惯排版规整(Tab 缩进的 `•` 项目符号、`A.`/`a.` 分节/子项编号、软换行等清理成干净的 CommonMark),但这个规整不会回溯性地应用到规整功能上线之前就已存在的格子。这个一次性 CLI 用于给指定 notebook 的这些存量格子补做同样的规整。

**先 dry-run,再按评审过的 plan 文件写入。** dry-run 绝不写库,而是把完整计划写成一个 JSON plan 文件(并打印其路径),供你逐条评审;随后 `--apply --plan` 按【那个文件】逐条写入——落库的就是你评审过的,不会重新规划。

**默认 dry-run 是只读的,随时可安全执行。** 默认(纯规则)dry-run 以只读方式打开数据库,不会构造可写仓库,因此对着正在运行/繁忙的后端跑也安全。`--use-llm`(需要改写模型)和 `--apply`(写库)则以【可写】方式打开数据库——工具会在这么做时打印一行提示,建议在后端空闲时再执行这两种。这个仓库是 [schema guest](#schema-归属只有服务和-database-migrate-迁移):从不迁移、从不 seed;库不是本构建的 schema 时,打开之前就以退出码 3 拒绝(提示原因和解决办法)。

```bash
# dry-run(默认):打印每格 before/after/来源 + 汇总,并写出 plan 文件
#(默认 .local/backfill_plans/knowhow_md_<notebook>_<时间戳>.json)——不写库
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx

# 评审 plan 文件无误后,按它逐条写入(确定性规则,不涉及 LLM)——任何 --apply 都【必须】带 --plan
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx --apply --plan <plan.json>

# 改走 LLM 重排(每格「重排 -> 内容不变式校验 -> 规则兜底」):先 dry-run 评审,再按
# 评审过的 plan 写入(同样的 --apply --plan 握手)
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx --use-llm
PYTHONPATH=backend python scripts/backfill_knowhow_md.py --notebook nb-xxxx --use-llm --apply --plan <plan.json>
```

- `--notebook`(必填)—— 要回填的 notebook。
- `--apply` —— 真正写入;它【必须】带 `--plan PATH`,按该评审过的 plan 文件逐条写入。某个格子若在评审后被人改过(当前内容与 plan 记录的 `before` 不一致)会被【跳过并报告】,绝不覆盖已经改动过的目标。每个写入的行标记为 pending,交由投影重算其 KG/步骤(重投影在命令退出前同步完成)。不带 `--plan` 的 `--apply` 是【硬错误】:apply 时从【当前】库重新规划,会把评审后被改过的格子也带进来写入却从未被评审(`--use-llm` 更甚——改写模型随机,重新规划连候选都不同)——所以请先 dry-run、评审其 plan 文件,再按【那份】写入。
- `--use-llm` —— 改走系统为 `knowhow_reformat` 绑定的服务逐格重排（自带零 LLM 的内容不变式校验，校验不过会自动退回确定性规则），而不是默认那套随时可用的规则规整器。若该 workload 未绑定、或其结果未过校验已退回规则，工具会打印明确的 `WARNING`，不会悄悄假装 LLM 生效了。
- `--save-plan PATH` —— 覆盖 dry-run 写出 plan 文件的路径。
- `--plan PATH` —— 要写入的评审过的 plan 文件(见 `--apply`)。

**行标题(anchor)列绝不参与规整**——不论是导入、追加还是本回填等【批量】路径:它是分组键,必须字节稳定,规整它会让刚被改动的行与既有概念组的键失配、组被劈开。(只有编辑器里【显式】的单格「整理格式」——有人逐格评审建议、且同组兄弟行一起改写——才可以动它。)

这项并发契约只适用于编辑器交互式整行/整表规整批次的保存单元；普通共享格编辑和普通
API 不获得此保证。批次打开时会冻结完整表快照，但仅为由完整 anchor-group 保存单元覆盖的
每个非空 anchor 分组冻结精确成员集合（合并共享列扇写或单例完整组）。同一个 SQLite 写
事务会逐一重新校验全部写目标的 expected 内容基线、当前行标题列指定，以及这些被覆盖冻结
分组的精确成员。多行 anchor 分组里的非共享列是合法子集写：只校验其写目标基线，不做整组
成员集 guard。适用的任一内容、anchor 或成员漂移都会使整个保存单元以 HTTP 409 拒绝，且
绝不部分写入。UI 会保留刚生成的规整候选并标记为陈旧，要求用户重新运行规整，并在关闭
批量弹窗后刷新整表。

v21 为 `(column_id, JS-trim(content_md), row_id)` 建立索引；guarded 成员检查以同一归一化表达式做等值查询。因此完整 anchor 分组仍 fail-closed，但在写事务中按分组查找而不再扫描整列。

必须在主 checkout 根目录下运行(需要真实的 `.env`/数据库配置,与上面的 `batch_ingest.py`/`replay_retrieval.py` 一样)。可安全重复执行:再按同一个 plan 应用一次是 no-op(每个已应用的格子当前内容都已不再等于它记录的 `before`)。

## 笔记本删除作业

**先是一天窗口。** `DELETE /api/notebooks/{id}` 现在先开一天删除窗口（SQLite v100 / PostgreSQL 0081；
产品合同见[删除整本笔记本：一天窗口](./product-and-api_zh.md#删除整本笔记本一天窗口)）：
`notebooks.status='pending_delete'`，`delete_after` 为一天之后，`status_before_delete` 记下撤销要恢复
的状态。这本库已经处处不可见，但什么都还没删，也还没有删除作业。删除扫尾的驱动 C（与下面两个驱动同一个
线程、同一个节拍）把 `delete_after` 已过的窗口在一个事务里推进成 `status='deleting'` 并插入作业行；之后
下文一切照旧。推进得比预期晚，说明扫尾没在跑（服务停机，或扫尾线程不在了——启动扫尾会补上）。只读核查：

```sql
-- 正在窗口里的笔记本(通常一本都没有);两条查询都走部分索引 idx_notebooks_pending_delete_due。
SELECT id, created_by, delete_requested_by, delete_requested_at, delete_after
FROM notebooks WHERE status = 'pending_delete' ORDER BY delete_after;

-- 逾期未推进:截止已过两个扫尾间隔以上、仍是 pending_delete。PostgreSQL:
SELECT id, delete_after FROM notebooks
WHERE status = 'pending_delete' AND delete_after < now() - interval '10 minutes';
-- SQLite(delete_after 存的是带微秒的 UTC ISO 文本):
SELECT id, delete_after FROM notebooks
WHERE status = 'pending_delete'
  AND julianday(delete_after) < julianday('now', '-10 minutes');
```

截止前要把一本库还给主人，由主人自己点「撤销删除」（没有管理员撤销，裁决 B1）；运维非手工不可时，只写撤销
本身写的那些列：`UPDATE notebooks SET status = CASE WHEN status_before_delete = '' THEN 'draft' ELSE
status_before_delete END, status_before_delete = '', delete_after = NULL, delete_requested_at = NULL,
delete_requested_by = NULL WHERE id = '<id>' AND status = 'pending_delete'`。绝不要手工把一个窗口改成
`status='deleting'`：让驱动 C 推进，作业行才会在同一个事务里插入。

**然后才是 tombstone。** 推进后的窗口（或跳过窗口的同步路径上的立即删除：同步导入的传播删除、脚本）提交
一次单行 tombstone——`notebooks.status='deleting'`。从这一刻起该笔记本在
列表/详情/搜索/挂载等一切读侧视图里都不可见（与半拷贝笔记本沿用同一条
可见性谓词）。真正的清理由此后在独立后台工作池（`NOTEBOOK_DELETE_
CONCURRENCY`，默认 1，独立于维护池与轻活池——见「部署与配置」）里跑完，
共六个相位：物化该笔记本的来源文件路径（相位 1）；等待该笔记本上已在跑的
知识图谱构建/重建/关联自行停下，绝不在重建仍在写入时被强行推进（相位 2，
「quiesce」）；分批清理除五张归档输入表以外的每一张闭包表/闭包外补删表
（`ask_jobs`/`sources`/`reports`/`source_paper_meta`，再加
`answers`——design 文档正文原本漏掉了 `answers`，见 design 文档的
「实现期勘误」一节）（相位 3，「rows」，见下）；磁盘产物清扫——来源文件、
贴图资产目录、三根 scale 索引产物及各自的 `.old`/`.tmp`/`.tmp-<token>`
兄弟目录（相位 4，「files」）；最后一个原子事务：围栏、把被删内容归档进
`retained_user_activity`、给用到它的全局问答作业盖同一个到期时刻（`global_ask_jobs.retained_until`，
顺带物理清理已到期的留存轮次）、删掉五张归档输入表的行以及 `notebooks` 行本身
（相位 5，「finalize」——到这一步时其余每张表都已清空，`notebooks` 行自身
的级联对每张表只是一次零命中探查，不再是大库上曾经的多分钟级联）。

**部署契约：生产跑 `--workers 1`。** quiesce 的腿 B（等一个在跑的
`relinkkg-`/`unifiedkg-`/`deletekg-`/`conflictresolve-` pass 停下）读的是纯进程内
登记表（`KgMaintenanceJobs.jobs`，这几类作业从不写 `kg_build_jobs`
行）——它只看得见**同一个进程**里发生的事。这不是本特性新引入的依赖：
`services/kg/maintenance_jobs.py` 自己的模块 docstring 早就把「生产单
worker，进程内所有权即部署契约」登记为这几类作业单飞机制本身的前提
（checkup 的 H4/H5 租约抑制与缓存也建在同一前提上）。删除作业相位 2 的
quiesce 腿 B、以及相位 3-5 在 SQLite 上的进程内 claim 登记（见下），都只是
复用这个既有前提，不加强也不削弱。若这套部署将来上多 worker，两套机制会
同时悄悄失去跨 worker 互斥（一次删除可能在另一个 worker 上的
`relinkkg-`/`unifiedkg-`/`deletekg-` pass 仍在写入时就跑过去；两个 worker 也可能对
同一个 SQLite 笔记本的 scale 构建/删除产生竞态）——正解是把这几类作业的
claim 提升为持久化行（并入 `kg_build_jobs` 或新建表），而不是给删除单独
加锁；这已在 design 文档里登记为残余债，本特性不解这道题。

**相位 3（rows）的批大小。** 每一批（keyset 分页的「形一」与 ctid/rowid
的「形二」批删——design §1.5）统一用 500 行一批,与相位 1 路径物化分页
同一个起始值。没有单独的 `NOTEBOOK_DELETE_ROWS_BATCH_SIZE` 环境变量：
设计给出的 2000 是最大 A 类表的未来调优余量,不是必须的第二个旋钮；
真要调大,调 `app/services/notebook_delete.py` 里的 `_ROWS_PAGE_SIZE`
常量即可。

**相位 3/4 中断后如何续跑。** 相位 3 的「形一」（keyset 分页）表与每一条
B 类链都在每一批之后把进度写进作业行的 `cursor_table`/`cursor_key` 列
——与相位 1 同一套崩溃可续跑写法；一个在某张表（或某条 B 类链，比如一张
大 `knowhow_tables` 的行/列/单元格中途）崩溃的 worker，会在下一次扫尾时
从原地续跑，绝不从头重扫已经清空的表。相位 3 的「形二」（ctid/rowid）表
**不落任何游标**——ctid/rowid 批删本身就是自我续跑的（重跑一次「还剩多少
行」的同一条查询，剩下的自然更少），两批之间没有需要落盘的东西。相位 4
的每一步（来源文件/资产目录/产物根目录）本身都是幂等的（删一个已经不在的
文件或目录是 no-op），所以它中断后总是从头重跑那几步，而不是靠一个持久化
游标。

每一批之前，runner 还会复核所有权：作业行必须仍是 `'running'`，**并且**
带着这个 worker 认领作业时铸造的那个 lease token（`mark_running` 每次
成功认领——包括扫尾偷走一个「状态仍是 running 但已陈旧」的行——都会铸造
一个全新的 token，见下文）。一个只是变慢、并没有真的死掉的 worker，一旦
它的作业被第二次 resubmit 偷走所有权，此后即使它仍在继续跑，写操作也全部
落空——每一次写都匹配不到行。这堵住了单靠「作业行状态」堵不住的那个洞：
两次 `run()` 调用都看到同一行「running」，正是一个变慢但没死的 worker 撞上
过于急躁的扫尾重排时会出现的形状。

**相位 3-5 会给在跑的 scale 构建/import 让路（Busy 语义）。** 该笔记本的
独占锁（与 W-CLI/在线 scale 构建同一把，见上文「排查独占锁持有者」）在
相位 3（rows）开始前取**一次**，贯穿相位 3、4（files）、5（finalize）
——不逐相位重新获取，直到相位 5 提交后才释放（残渣收尾模式下则是那条
路径自己的收尾步骤完成后释放）。`verify_held()` 在相位 3/4 的每一批之前
都要复验一次，相位 5 事务开始前还要再复验一次。拿不到 claim——被别处
持有、本进程已无空余锁会话、或探测本身抛出异常——作业就落**`queued`**
（绝不是 `waiting`，两者为何要分开见下文的状态说明），交扫尾按常规节奏
重试；绝不在没拿到锁的情况下强行推进相位 3-5。`job.error_message` 会
点名具体是哪一种。SQLite 上（那里没有跨进程锁——`try_scale_build_lock`
是个无条件放行的哨兵）这把 claim 还会额外登记进在线 scale 构建/fold 已经
在查的**同一个**进程内 `building` 集合，让一次进程内构建与一次删除的
相位 3-5 像两次进程内 scale 构建那样互相排斥。

**查看作业状态。** 没有管理端 UI,直接查这两张新表：

```sql
-- 当前正在删除中的笔记本，附带其作业的相位/状态
SELECT n.id, n.status, j.phase, j.status AS job_status, j.error_message,
       j.updated_at
FROM notebooks n
JOIN notebook_delete_jobs j ON j.notebook_id = n.id
WHERE n.status = 'deleting';
```

作业的 `status` 取值为 `queued`（即将执行，或在等一个空闲池槽位，**或者**
因为相位 3-5 的独占 claim 拿不到而被暂停——见下）、`running`、`waiting`
（**只**因为相位 2 一个在跑的 KG 重建 quiesce 还没停下而被暂停——见下）、
`failed`（遇到意外错误后落终态；扫尾会按下文的退避/上限规则重排）。没有
`succeeded` 这个终态：一次成功的收尾会在删除 `notebooks` 行的同一个事务
里把作业自己那行也删掉，所以「这本笔记本哪儿都找不到了，作业行也没了」
就是成功的结果，不是异常。

**为什么 `queued` 和 `waiting` 要分开。** 两者都是「暂停,扫尾会重试」,
但它们点名的是运维需要分辨的两件不同事实：`waiting` 意味着「一个在跑的
KG 重建还没停」——没出问题,等就是了（或者去查那个重建为什么卡住了）；
`queued` 涵盖除 quiesce 之外所有能让作业暂停的情形,包括独占 claim 拿不到
这一种——一个只查 `kg_build_jobs`/`KgMaintenanceJobs` 找 `waiting` 行、
结果什么也没查到的运维,否则会对「删除为什么卡住了」完全没有线索。

**作业卡在 `waiting`。** 永远是相位 2（quiesce）超时。`job.error_message`
会点名 quiesce 闸的哪一条腿还在挡：`durable(kg_build_jobs)`（还有一个
`buildkg-`/`rebuildkg-` 作业在跑；用
`SELECT * FROM kg_build_jobs WHERE notebook_id='<id>' AND status='running'`
核实）或 `in-process(kg_maintenance)`（一个 `relinkkg-`/`unifiedkg-`/`deletekg-`
pass——只记在承载它的服务进程内存里，不落在任何表；如果它一直不自行
结束，重启那个进程是清掉一个卡死实例的办法之一；这条腿为什么只看得见
同一个进程内的工作，见上文「部署契约：生产跑 `--workers 1`」）。
`NOTEBOOK_DELETE_QUIESCE_TIMEOUT_SECONDS`（默认 1800）界定单次尝试最长
等多久后落到这一种 `waiting`。

**作业卡在 `queued`,超出了普通重排的范畴。** 是独占 claim 拿不到的情形
时,`job.error_message` 会点名原因：「被别处持有」（一次 scale 构建/fold/
import，或另一次删除——见上文「排查独占锁持有者」）或「锁后端不可用」
（本进程的专用锁会话预算已耗尽，或探测本身抛出异常）。两种都按常规扫尾
节奏重试，没有单独的超时。

不管是哪一种（`waiting` 还是 `queued`），扫尾
（`NOTEBOOK_DELETE_SWEEP_SECONDS`，默认 300）都会自动重新拾起它——除非
挡路的东西本身已经卡死，否则不需要运维介入。

**作业在崩溃后卡在 `running`。** 扫尾的另一条驱动会重排任何 `updated_at`
超过 `NOTEBOOK_DELETE_SWEEP_SECONDS` 未推进的活跃作业行；一个在某个相位
中途死掉的 worker 会在下一次扫尾时被重新拾起，从它 `phase`/游标停留的
地方继续（每个相位按设计都是崩溃安全且幂等的）。重新拾起一行「状态仍是
`running` 但已陈旧」的行时,会铸造一个**全新**的 lease token（见上文）——
如果原来的 worker 其实没死、只是慢，它在这一刻起就丢失了所有权，此后的
写操作全部落空。服务进程重启也会在既有崩溃恢复流程之后重新触发这条驱动。

**作业行在，但它的 `notebooks` 行不在——残渣收尾路径。** 一次带外的
`notebooks` 行删除（一次遗留的无界删除调用、一次 `sweep_stale_copies`
误判、或一次人工 DBA `DELETE`）可能抢在删除作业之前把行删掉。runner 在
每次 `run()` 调用时做一次性检测（一次纯粹的存在性查询），一旦命中就切进
一条精简流水线：相位 3/4 照常运行（大多数闭包表已经随那次带外删除级联
清空——因为这套 schema 闭包里的每一条 FK 都是 `ON DELETE CASCADE`——所以
这一步主要是清理那一小撮完全不带 `notebooks` 外键的闭包外补删表，加上
相位 4 的磁盘产物，这些从来没有任何数据库级级联会碰）；但相位 5 的围栏
与归档两步整段跳过——已经没有 `notebooks` 行可供围栏,而且归档投影自己
的源行也可能已经随级联消失,事后拼一份残缺或空的归档只会比完全不归档更
糟。最后只删掉这个作业自己的两张台账行
（`notebook_delete_jobs`/`notebook_delete_files`）。这条路径永远不会写
或改写任何 `retained_user_activity` 行，也不给全局问答作业盖留存戳（用到这个库的全局轮次因此照旧
对所有者 404）。

**一直删不掉的笔记本。** 每一次失败都会让作业行的 `attempts` 列加一，
并在扫尾重试前套一段指数退避（60 秒 × 2^(attempts−1)，封顶 3600 秒）。
连续失败满 `_MAX_DELETE_ATTEMPTS`（5）次之后，扫尾彻底停止重排，把最近
一条 `failed` 行留作终态诊断——用 `scripts/diag_pg_hotpaths.py` 的
`notebook_delete_jobs` 总览小节（PostgreSQL）或 SQLite 上等价的直接查询
（`SELECT * FROM notebook_delete_jobs WHERE status='failed' AND
notebook_id='<id>' ORDER BY finished_at DESC LIMIT 1`）找到它，从
`error_message` 诊断根因，然后二选一：修根因后手工重新
`DELETE /api/notebooks/{id}`（笔记本仍处于 `'deleting'` 时这个调用会
409——运维必须先把 `status` 改回去，例如 `'ready'`，才能重试，同时接受
之前失败尝试已经提交的相位 3/4 成果会保留）；或者手工清掉剩下的行。每一
次成功的重新尝试都会先清掉该笔记本更早的 `failed` 作业行（以及它们的
`notebook_delete_files` 残留——一个失败的作业从不会自己清理这些）再重新
开始——所以一本健康的笔记本不会堆积旧的 failed 行，只有真正卡死的才会。

**回滚本特性（两段式处置——在 revert 代码之前先读这一段）。** 只 revert
PR-3 的代码并不安全：revert 前代码的 40 处读侧可见性站点只认得
`'copying'` 这一个隐藏状态，revert 之后任何仍停在 `status='deleting'` 的行
会重新变得可见——一本删了一半的笔记本会重新出现在列表、搜索和挂载里。
在 revert 代码之前（或作为 revert 的一部分），运维必须逐行处置每一个
`deleting` 行：

```sql
SELECT n.id, j.phase, j.status AS job_status
FROM notebooks n
LEFT JOIN notebook_delete_jobs j ON j.notebook_id = n.id
WHERE n.status = 'deleting';
```

逐行判断：**`phase` 列本身从来不会真的写着字面值 `'finalize'`**——相位
5 会在完成收尾的同一个事务里把作业行本身也删掉，所以这一列能被读到的最
大值只会是 `'files'`（相位 4 已完成，即将进入相位 5），下一刻这一行就
干脆不存在了。所以：如果作业行已经彻底不在了（在 revert 之前就跑完了，
不论是正常收尾还是走的残渣收尾路径），这本笔记本在数据库侧已经彻底清理
完毕——不用管它。否则这次删除确实没跑完，而且代码一旦 revert 就没有办法
续跑（分批清理/磁盘清扫相位与收尾事务都随代码一起没了）。运维必须逐本
二选一：如果笔记本主人原本的删除请求应该兑现，就物理删掉它（跑
revert 前的无界 `delete_notebook` 代码路径，或者在核实每一张被部分清理过
的子表之后手工 `DELETE FROM notebooks WHERE id=...`）；或者把 `status`
改回删除前的值（正常情形下是 `'ready'`）来恢复它，同时接受一个事实——
如果分批清理相位在 revert 之前已经删掉了一部分子表行，这些行回不来了，
恢复出来的是一本不完整、不干净的库。没有第三种选项能既保持代码已经
revert、又续跑这次删除。

### 存量删除残渣清扫(`scripts/sweep_legacy_delete_leftovers.py`)

删除作业化只保证**今后**的删除不留残渣；作业化之前的同步删除路径半途
崩溃/被 kill 留下的存量垃圾没有任何在线路径会再清，需要一次性离线清扫：

- **孤儿行**：`community_members`、`conversations`、
  `knowledge_object_sources`、`kg_cluster_scratch`、`kg_canonical_scratch`
  五张对 `notebooks` 无外键的表里 `notebook_id` 已离册的行。两阶段删除：
  先每表一次 `NOT EXISTS(notebooks)` anti-join 物化孤儿 id（一次扫描），
  再逐 id 走该表的 `notebook_id` 前导索引分页删（SQLite `rowid`/PostgreSQL
  `ctid`），每批一个独立写事务，`--batch-size` 默认 2000；每张表收尾即打
  进度，单批超时中断也不失账。
- **孤儿目录**：`{storage}/notebooks`、`assets`、`kg_index`、`kg_viz`、
  `kg_index_partitions` 五棵根下、目录名（scale 三根先剥
  `.old`/`.tmp`/`.tmp-<token>` 得基 id）不在 `notebooks` 表里的子目录。
  **`notebooks`/`assets` 两根只在停服模式删**（`--confirm-service-stopped`，
  `batch_ingest` 同款契约；codex #666 R1/R3/R5 三轮收敛的结论——时间信号
  不是同步机制）：拷贝路径先 copytree 目的目录、后插 `notebooks` 行，这个
  窗口没有上界，顶层目录时间戳在文件流进子目录期间也不动——在线模式下这
  两根的孤儿只报告（`requires_service_stopped` 跳过、退出 1），删除留给停
  服窗口。停服模式下年龄闸（`--min-age-seconds`，默认
  `NOTEBOOK_COPY_STALE_SECONDS`，看 `max(mtime, ctime)`——mtime 会被
  copytree 从源继承、ctime 用户态无法回拨）降级为防「以为停了其实没停干净」
  的最后一道皮带，可显式调低到 0。
  scale 三根删前逐本取跨进程排它 claim（与 scale 构建/删除作业同一把
  advisory lock）——**在线清扫仅限 PostgreSQL**（真 advisory lock）；
  SQLite 没有跨进程锁（codex #666 R6 P1：带外行删除挡不住已准入的构建），
  scale 根同样只在停服模式删。被占或无法评估一律跳过留声，绝不硬删。
  symlink 不清。

```bash
# 只读盘点(默认):逐表孤儿行数 + 逐根孤儿目录 id
PYTHONPATH=backend python scripts/sweep_legacy_delete_leftovers.py
# 动手清扫;也可 --rows-only / --disk-only 分半跑
PYTHONPATH=backend python scripts/sweep_legacy_delete_leftovers.py --apply
```

与在役服务同一份生产 `.env` 运行（存储根必须一致）；数据库 URL 从环境
读取且绝不打印。inspect 与 apply 收尾的残余复核都是 5 张表的 anti-join
全表扫——按生产量级可能是分钟级 I/O 密集读，建议低峰执行（PostgreSQL
语句超时可用 `--statement-timeout-seconds` 覆写，默认 3600）。退出码：
`0` 完成；`1` apply 有跳过（在线模式的直删根/年龄闸/锁被占）、删不掉的
路径或残余孤儿行——重跑或换停服窗口即可收敛，仍剩则按输出的 id 逐本排
查；`2` 参数拒绝或连不上库；`3` 库不是本构建的 schema（本工具是
[schema guest](#schema-归属只有服务和-database-migrate-迁移)，不迁移、不 seed）。在线模式（不带停服确认）：孤儿行两后端都可清（有界写
事务）；scale 三根仅 PostgreSQL 可清（真 advisory claim 互斥），SQLite
的 scale 根与两棵直删根一样只报告；`notebooks`/`assets` 两根在两个后端
都必须停服窗口执行。

## 解析问题自动归档

Excel 专业编译失败、来源解析终态失败，以及全部结构化 chat workload 未通过统一 JSON
协议的模型响应，统一记录在
`<SILICON_NOTEBOOK_STORAGE_DIR>/analysis-artifacts/`。`spreadsheets/<notebook-id>/`
存放可替换的专业分析快照；`issues/<notebook-id>/<source-id>/<category>/issue.json`
是来源问题的安全元数据，来源为本地文件且复制成功时，同目录 `payload` 是私有隔离副本。
模型问题使用 `issues/<notebook-id-or-_unscoped>/<case-id>/model_output/issue.json` 保存
内容最小化元数据，并把完整请求消息、schema 提示和原始响应单独放在同目录
`artifact.json`。每次失败使用新的随机案例 id，不覆盖前一次样本。文件尽力设为
`0600`；这个目录应与上传来源采用相同的备份、静态加密、访问控制和磁盘容量策略。它不是
备份：到期和来源生命周期会有意删除其中内容。

运维通过**用户使用总览 → 解析问题**或管理员只读的
`GET /api/admin/analysis-issues` 查看；列表可按 `model_area` 的 `ask`/`report`/`source`/
`knowledge`/`memory`/`knowhow`/`retrieval` 分类筛选。只有管理员显式打开某条
`model_output` 记录时，`GET /api/admin/analysis-issues/{issue_id}/artifact` 才读取完整
提问、模型消息、schema 与原始回答；API 永不返回物理路径或哈希。不要给网页进程或管理员
再开一条修改用户笔记本的通道。设计上没有管理员重试、删除、关闭控件：恢复只能由用户侧
正常重新解析来源触发；成功后会重建快照、自动把对应记录标为已解决并删除隔离副本。删除
来源/笔记本会立即删除快照、隔离副本和对应模型正文，并脱敏剩余记录；读取问题清单或单个
模型案例时会物理删除已过期目录。模型问题不会自动重试或解决，保留期内维持 `open`。
留存窗口由 `ANALYSIS_FAILURE_RETENTION_DAYS` 控制（默认 30 天）。
由于模型提示可能含有多来源证据且归档边界没有逐来源账本，删除任一来源会保守删除该笔记本
全部 `model_output/artifact.json` 并脱敏其元数据；这是隐私清理，不是对案例相关性的判断。

排障先使用稳定的 `category`/`code`、`model_area`、`workload_id`、`failure_kind`、
`support_id`、时间、`artifact_available` 与存活来源跳转；只有确需分析协议失败时才按单个
案例读取正文。`failure_kind` 为 `invalid_json`、`schema_mismatch` 或 `repair_rejected`。
`artifact_available=false` 表示来源副本或模型正文未取得、已解决/删除或已清理，不代表可以
改走其它路径读取用户原文件或模型输入。存活记录一旦到期就已经越过受支持的读取合同，即使
独立磁盘盘点尚未观察到清理。

## 点名编辑者（分享编辑 P1）

owner 在分享弹窗「点名共享」里添加的编辑者是一条 `(user, editor)` 授权边。运维上要知道三件事：

- **账号合并被编辑者边拦住**：持有任何 `user` 主体授权边（含编辑者边）的账号在账号合并登记里属 `blocking`，
  「合并统一认证账号」会列出这一类并拒绝。处理顺序：请该笔记本的 owner 在「点名共享」里移除这个人，合并后
  再对保留账号重新添加。不提供自动迁移（会在 owner 不知情时改变谁能写他的库）。
- **跨环境同步不种个人授权**：导入器跳过源端的 `user` 主体授权边（报告里的 `skipped_user_grants`）。D16 之前
  已种入镜像的遗留 `(user,viewer)`/`(user,admin)` 授权边不做清理，镜像的库主可在「点名共享」区撤销。
- **回滚**：P1 没有改表结构，回滚到旧版本不需要迁移。旧版本的三条谓词把 `editor` 行当只读（不提权）；这些库
  在旧版本列表里看不到；边还在时，借入参考库的「未共享门」保持关闭。推荐回滚后执行清理（在线可做，PG 与
  SQLite 同一条语句）：

  ```sql
  DELETE FROM notebook_grants WHERE principal_type='user' AND role='editor';
  ```

  这条语句不清理编辑者的理解覆盖层与观测（此时不可读、无害，与「撤权后保留、不可见」一致）；需要同等清理就在
  回滚**之前**由 owner 在界面里逐个移除编辑者。遗留的 `(user, viewer)` 与 `(user, admin)` 行不受影响。

## 协作脉搏运维

本部署只运行一个 API worker、一个实例。epoch、revision、在场和 owner 近期改动环都属于本进程，
是提示而非分布式订阅。请求交替落到不同实例可能反复 reset；前端识别 epoch 回切后停止自动同步，
显示「协作同步暂不可用」。先核对并修正 worker／实例路由，再重新打开笔记本；不能把空在场名单
当作访问审计。

服务端从最近连接池统计得到放慢后的轮询间隔，不额外发 SQL 探针；在场过期时间跟随间隔调整。
调整阈值前核对连接池饱和与请求延迟，按 `scripts/bench_collab_pulse.py` 的显式临时库流程留存
压测证据。checkout 延迟包含建连、校验与等待，不是纯锁等待。精确控制项与默认值归
[脉搏契约](./product-and-api_zh.md#协作脉搏)维护。

非 owner 成功写入之后交给有界单 worker 写入器；队列满与失败诊断不带内容，表示历史可能缺项，
不代表用户写入失败。恢复流程按配置保留期清扫过期记录。owner 历史不持久、离线 CLI 写入不覆盖，
因此不是合规审计。删库会删除活动记录；账号移除／合并保留 actor 审计引用。历史只在本部署，
不随复制、搬迁或同步传出。

本功能没有部署开关。下线需发布经评审的代码，让详情不再允许启动脉搏；已有表仍属于升级后的 schema。
SQLite 迁移单向，PostgreSQL 拒绝较新的账本，旧二进制不能直接读已升级库。回退只能恢复升级前的
数据库备份（会丢失之后写入），或保留新结构并使用兼容代码；不能只删活动表来模拟回退。

## 统一认证的启用与回退

不存在认证阶段、迁移状态机或退役步骤。数据库升级不改动用户、密码材料和会话；统一认证开启，当且仅当配置并启用了 `auth.provider` 插件且回调配置合法（见[外部认证部署](./deployment-and-configuration_zh.md#外部认证部署)）。

从默认关闭的[W3示例](../examples/extensions/w3-auth/README_zh.md)开始；真实联调需确认token/userinfo成功与失败响应、主体ID稳定且不重分配、回调登记、PKCE、CA信任、会话失效和离职处置责任。fake测试通过不代表内网已经接通。

1. 安装插件，配置公开回调origin和 provider 的环境变量引用，并核对 provider 返回的用户名（工号）与应匹配的本站 `username` 写法一致：匹配是精确的、区分大小写。
2. 启用前确认至少一名**内置管理员以外**的在用管理员能经统一认证进入：其用户名与工号完全一致（直接登录），或他知道自己账号的密码、能在首次统一认证时凭密码关联。内置管理员 `admin` 只在插件停用时可用，统一认证下无法登录。`/admin/extensions` 的开关在启用提供 `auth.provider` 的插件前会预检，部署配置不合法（匿名访问开启、缺回调地址、前端与回调地址协议或主机不一致、生产环境未用 https）或没有这样的管理员时拒绝启用（409）并说明原因；启动时做同样的检查：部署配置启用了这类插件而没有这样的管理员时服务拒绝启动（`no_sso_admin`，原因同上），应先停用插件、设好管理员再启用。预检只能确认管理员存在，确认他真能进入仍是你的责任。另外，启用前提醒共享密码（或密码为他人所知）的账号改密码：未经统一认证登录过的账号可被知道其密码的人关联。
3. 启用插件。登录页随即只显示统一认证登录按钮；本地登录、注册和本人改密被拒绝，**包括你自己在内**的已有本地会话立即失效，需要重新经统一认证登录。
4. 依次验证：账号匹配的直接登录、关联老账号（用户名加密码）、新建账号，并各再登录一次。
5. 回退就是停用插件：站点回到本地登录，账号和密码保持原样。还能以管理员身份进入时，在 `/admin/extensions` 关掉它即可；**真被锁住时**（没有管理员能经统一认证进入），管理页开关已经够不着，回退办法是在部署配置（`EXTENSIONS_CONFIG` 指向的 extensions 配置）里把该插件条目设为 `enabled = false` 后重启，再用内置管理员登录。通过统一认证新建的账号没有密码，管理员重置密码之前无法本地登录。

纠正误选与换工号：误选「新账号」的用户，以及公司换工号后用新工号登录只能新建账号的用户（provider 的 subject 随工号变化，系统不自动识别同一人；老账号已经统一认证登录过，不能再被关联），都找管理员。在用户使用总览里老账号那一行的「管理」中点「合并统一认证账号」，输入新建账号的用户名（工号），「合并」→「确认合并」：新建账号被删除，老账号改用该工号（数据都保留），老账号的会话失效，下次统一认证直接登录进老账号。只有新建账号名下没有任何数据时才能合并；有数据时按钮旁列出数据类别与条数，此时改走手动顺序：先把新建账号**停用**并**改成别的用户名**（腾出工号），再把老账号的用户名**改成工号**。每项操作都会删除相关用户的会话并写审计。忘记老密码的用户也可以先由管理员重置密码，再完成关联步骤。一个账号一旦经统一认证登录过（直接登录、被关联或新建），就不能再被别人凭密码关联；管理员改名或重置密码都不清除这一点，纠正只能走合并或上面的改名顺序。待选择状态不是持久授权：`AUTH_TRANSACTION_TTL_SECONDS` 后过期，且只能使用一次。

保留兼容插件版本，并保证随时能改部署配置、重启服务；认证故障通过恢复已批准的provider/配置或停用插件处理。内置管理员只在插件停用时可用，不能当作统一认证开启期间的备用入口。没有可信离职通知时须明确人工停用流程（即上述管理员停用操作），不能用浏览器期限宣称即时感知离职。
