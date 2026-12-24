# 智能体受控 Python 文件生成（Item68）

## 1. 能力与边界

内置工具 `artifact.python_generate` 允许智能体生成可下载文件（`docx / pptx / xlsx / csv / pdf / png / jpg / jpeg / md / txt`），
产物保存到 MinIO 独立 bucket `agent-artifacts`，DB 表 `agent_artifact` 记录元数据与调用/消息关联。
执行器在**独立沙箱子进程**运行模型生成的 Python，绝不在 API 主进程 `exec/eval`；每任务独立临时目录并在执行后清理。

不新增容器/中间件，不改变现有 agent 循环协议：

1. 决策 LLM 只输出 `action=TOOL_QUERY, tool=artifact.python_generate, params={instruction, title?}`（不输出代码）；
   Item69：仅用户明确要求可下载文件载体（Word/PPT/Excel/CSV/PDF/文件/文档/表格/幻灯片，或明确导出/下载/保存为文件）才路由 artifact；
   普通问答、分析报告、模拟数据、“用图表表示出来”“给我个报告”等走 `GENERATION` 正文回答（`decision.py` 另有窄守卫
   `is_explicit_artifact_request`，模型误判时也会降级为 `GENERATION`），不进入文件生成；
2. `capability_for_decision` 路由到能力 `ARTIFACT`，图节点 `ArtifactGenerateNode` 负责写码循环；
3. 节点写码前先发 `text.delta` 引导文字（写入 `ctx.state["artifact_intro"]`，并作为最终正文/历史正文前缀），
   再调用代码编写模型（输出上限 `OPS_AGENT_CODE_MAX_TOKENS`，默认 8192、钳制 1024–32768；可经路由 `ARTIFACT`/`CHAT` 选择模型）输出 Python；
   `extract_python_code` 支持 ```python/任意围栏、裸代码（赋值/调用/流程语句/import 等）与带解释文字的代码提取；
   写码提示要求代码精简（循环/函数复用、避免大段重复样式与超长内联数据）、完整闭合 ```python 围栏并在末尾调用生成入口函数；
   若原始输出缺少闭合 ``` 围栏（`is_artifact_output_truncated`）视为截断：**截断代码不送沙箱**，记入 attempts（`truncated=true`）并进入下一轮，
   下一轮明确提示“上一轮输出被截断，请精简代码、确保完整闭合 ```python 围栏并调用生成函数”，与执行失败/未产出/无代码提示区分；
   Item70：写码带入会话上文（经 `make_node` 注入 `MemoryManager`，取短期窗口中最近消息；最新 assistant 回答优先完整带入，
   总预算 10000 字符，超长保留首尾关键段并带“中间部分已截断”标记；清洗系统/内部上下文块、密钥/令牌/连接串与原始路径），
   提示要求“把这个报告/这份报告/这些图表/上面的内容”必须沿用上文的主题、数据、分析结论、图表数据/代码，不得编造；
   上文含图表或要求把报告/图表转文件时必须用 matplotlib 渲染 PNG（中文字体回退）并用 python-docx `add_picture` 内嵌到 Word
   （pptx 用 `add_picture`、xlsx 用 `openpyxl.drawing.image.Image`），不能只写文字/数据罗列，不能声称图表在对话里或建议再出一版；
   即使上文只有文字/Markdown 表格且含多个指标，也必须从表格/正文数值提取数据自行绘制 2-3 张图并内嵌 docx；
   仅用于内嵌的中间图表 PNG 保存到临时目录 `tempfile.gettempdir()`（collector 忽略），不写工作目录顶层；
   只有用户明确要求单独图片/同时导出 PNG 时才把图片作为顶层交付物；只要求 Word 时顶层仅保留 docx，最终回答不列单独 PNG 下载；
   无上文时明确不编造，按通用结构生成并说明缺少上文数据/提示补充；
4. 代码经 `ToolExecutor` 调用 `artifact.python_generate`，由 `ArtifactContract` → `AgentArtifactService` 执行、收集产物、写 MinIO/DB；
5. 失败（非 0 退出/超时/无白名单产物/收集校验失败）将 `exit_code`、`timed_out`、`error`、`stderr` 尾部回传写码模型要求修正代码重试；
   无代码/空回复按轮次给出不同修正提示（只输出代码块/禁止解释/连续无代码的最简脚本提示），不重复同一句；
   最多 `OPS_AGENT_CODE_MAX_ROUNDS` 轮（默认 3，硬顶 5）；
6. 成功后 `files.ready` 事件（每个文件 `status=READY`）在引导 `text.delta` 之后发出，`ctx.state["artifacts"]`、最终消息正文（引导文字+模型说明+固定 Markdown 下载链接，文字先于卡片）与顶层 `artifacts`；
   Item70：成功代码若检测到 `add_picture/add_image`/`savefig`，将事实提示与该次生成依据的上文摘要注入 `ComposeNode`，
   最终回答必须如实说明文件包含的图表/数据并明确已内嵌图表，不得出现“Word 文档侧重文字叙述/数据罗列/如需内嵌静态图片版图表可以再出一版”等偷懒话术；
   用户只要求 Word/PPT/Excel 时，不得列出未交付的单独图表 PNG 下载链接或在“无需再单独要图片”后逐张列 PNG；
   最终失败**不发 `file.failed`/失败卡片**；`ComposeNode` 优先用模型输出可用文字回答（模型不可用时输出安全中文降级说明），
   `artifact_result={ok:false,rounds,error}` 仅用于诊断，不向用户展示“文件生成失败”死文案/内部错误；
   模型文字也不可用时确定性兜底输出包含“需求要点/文字版说明/下一步”的可用文字整理（不输出“无法生成/生成失败”死文案）；
7. 最终消息落库后调用 `ArtifactContract.bind_message(run_id, message_public_id)` 回填 `message_id/conversation_id`；
   工具成功时 `ToolExecutor` 调用 `link_invocation(run_id, invocation_id)` 回填 `tool_invocation_id`。
8. Item71：写码模型输出提取加固（剥离 think 块、解包 JSON/HTML 包装、兼容 ```/````/~~~ 与 python/python3 围栏、带说明文字与裸代码）；知识库上文 `[1]` 引用角标/参考资料仅作文字依据，禁止进入 Python 标识符/文件名，保留核心数值；无代码/截断/上游失败提示均明确要求只返回闭合 ```python 代码块且不夹带解释/引用/JSON/HTML；
   模型多轮仍无产物（含上游空响应/超时/HTTP 500）时，若目标为 Word/docx，按清洗后的上文确定性生成 docx 脚本（标题/正文/表格/数值/参考资料，matplotlib 图表写临时目录并 add_picture 内嵌），仍经同一 `ToolExecutor`/沙箱/产物契约落地，并标记 `ctx.state["artifact_fallback"]=true`；Compose 如实说明按上文生成、未编造，不出现“模型未返回可执行代码/生成失败”死文案或失败卡片。
9. Item71 决策快路径与兜底：明确文件载体请求（Item69 语义）且 `artifact.python_generate` 未关闭时，在调用决策模型前直接产出 `action=TOOL_QUERY/tool=artifact.python_generate`（`decision_type=RULE_FASTPATH`、`fallback_reason=explicit_artifact_fastpath`、`params={instruction,title}`），不等待决策模型；普通“报告/图表/模拟数据”不命中。决策超时（`decision=None`）、模型不可用/无效 JSON 等失败兜底时，明确文件请求改走 ARTIFACT 并保留原因后缀 `+explicit_artifact_fallback`（如 `decision_timeout+explicit_artifact_fallback`）；助手显式关闭工具时不走 ARTIFACT。决策相位硬超时依据本地只读日志/用量证据（决策 CHAT 单次 17.8~20.5s，偶发重试总耗时更长）由 15s 适度放宽至 25s；Compose 与文字降级在输出前校验并拦截否认平台文件生成/导出能力的话术，替换为如实下载链接或可行动下一步。
10. Item72 产物默认文件名语义化（`backend/shared/common/artifact_naming.py` + `ArtifactGenerateNode` + `AgentArtifactService`）：默认文件名主体按“显式业务 title → 本次用户请求主题 → 会话上文最新报告标题（H1/加粗/标题：/引号标题，过滤章节小标题）→ 带日期兜底 `智能整理_YYYYMMDD`”提炼；禁止裸 `报告/分析报告/新建文档` 等通用占位名与口误 `生策划给你`。写入文件名前执行 NFKC、去扩展名、去除 Windows 非法字符/控制字符/路径分隔符、去首尾点号空格、主体限长 60 字符、Windows 保留名规避；保留产物真实扩展名（docx/pdf/pptx/xlsx/csv/png/jpg/md/txt 等），同批/同会话重名大小写不敏感追加 `_2/_3`。已是语义化业务名（如 `数据库连接压力事件根因分析报告_模拟数据.docx`）保留原名；通用/口误/空名替换为语义主题。`ArtifactGenerateNode` 通过工具参数 `filename/title` 传递语义主题，`AgentArtifactService` 落库前统一改名，产物视图 `name/filename`、对象键、下载 `Content-Disposition` 使用同一文件名。
11. Item72 产物安全预览（`backend/core/modules/agent_artifact/preview.py` + `GET /api/v1/agent-artifacts/{artifact_id}/preview`）：仅归属用户可读（越权/不存在统一 404 `COMMON-0404`），不返回公开链接；`blocks` 与前端 `WordReader.vue` 对齐（`heading/paragraph:{type,text}`、`table:{type,rows}`、`image:{type,src:"data:image/...;base64,...",alt}`）。docx 按文档顺序解析正文/标题/表格/内嵌栅格图；图片转 data URL；md/txt/csv 文本预览；pdf/xlsx/pptx 返回 `previewable=false` 提示下载。仅读取 OOXML 文档 XML/rels/本地 `word/media` 栅格图，拒绝 DOCTYPE/ENTITY、外链/非栅格/宏，限制 XML 8MB、图片 24 张/单张 8MB/总 24MB、正文元素 10000，避免 zip bomb 与超大响应。

工具权限沿用 `agent:chat`；`tool_enabled["artifact.python_generate"]` 显式 `false` 可关闭（旧发布快照无需重发即可默认启用）。

## 2. 安全限制（执行器）

- 独立子进程：`[sys.executable, "-I", sandbox_worker.py, script]`，`shell=False`，只经参数传路径；
- 环境变量重建白名单：仅 `PATH/HOME/TEMP/TMP/MPLBACKEND/MPLCONFIGDIR/LANG/PYTHONDONTWRITEBYTECODE/...` 与精确的
  `AGENT_OUTPUT_DIR`、`AGENT_INPUT_DIR`（`.runner/input/data.json`，本轮空对象）、`AGENT_CJK_FONT`；不透传 `OPS_*`/DB/JWT/MinIO/云凭据/代理变量；
- 进程参数：`stdin=DEVNULL`、`close_fds=True`、stdout/stderr 写文件各自截断 8KB，父进程 `wait` 无管道死锁；子进程间无共享临时目录；
- 每任务独立目录：`OPS_AGENT_PY_WORKSPACE_ROOT`（默认系统临时目录下 `yw-agent-artifacts`）下 `task-*`，结束 `shutil.rmtree` 清理；
- 超时：默认 `120s`，上限 `300s`，参数 `timeout_s` 可调但被钳制；超时**强杀整个进程树**：
  Windows 优先 Job Object（`KILL_ON_JOB_CLOSE` + 内存/作业时间限制）并兜底 `psutil`/`taskkill /F /T`；
  Linux `start_new_session` + `killpg(SIGKILL)` + `resource.setrlimit`（内存/CPU），无 Job Object 依赖；
- 并发：信号量限制 `OPS_AGENT_PY_MAX_CONCURRENCY`（默认 1，最大 2）；
- 产物白名单：`docx/pptx/xlsx/csv/pdf/png/jpg/jpeg/md/txt`；拒绝工作目录/out 本身为 symlink/reparse point、文件 hardlink（nlink>1）、设备/管道等特殊文件；忽略 `.runner/.tmp/__pycache__`/隐藏文件/符号链接/越界路径；
  默认单文件 `20MB`、文件数 `20`、总大小 `50MB`（可环境变量调小，硬顶 200MB/100 个/500MB）；
- 父进程内容验收（`collector.py`）：文件名 NFC、长度 ≤255、拒绝 Windows 保留名（CON/PRN/NUL/COM1 等）/尾点空格/非法字符；
  OOXML（docx/pptx/xlsx）预检合法 Zip、成员数 ≤500、单成员解压 ≤20MB、总解压 ≤200MB、压缩比 >100 拒绝、成员路径穿越/符号链接成员拒绝、`vbaProject.bin`/`oleObject*`/`embeddings`/`activeX` 宏或嵌入 OLE 拒绝、`TargetMode="External"` 外部关系拒绝；
  PDF 必须以 `%PDF-` 开头；PNG/JPG 用 Pillow 校验格式与 `verify()` 且像素 ≤2500 万；csv/md/txt 必须 UTF-8 且无 NUL；
- 错误/stderr 清洗：截断 1500 字符、去控制字符、对 `sk-*`/Bearer/JWT/`password/token/api_key`/DSN 连接串脱敏，原始代码/完整 stdout 不入库/事件/审计；
- 只落库哈希与元数据，不存代码与原始 stderr 到消息内容/事件；对象键 `agent-artifacts/{user_id}/{run_id|adhoc}/{public_id}/{filename}`。
- **部署隔离前置风险（P1）**：Windows 开发/E2E 与业务同账号属弱隔离，Job Object 只限制内存/杀进程树，不隔离文件系统/网络；
  生产启用前必须使用独立低权限本地账号 + NTFS ACL 拒绝仓库/config/密钥文件 + 防火墙禁出站，或 Linux 专用低权限用户/独立容器（只读根、`--network=none`、非 root、cgroup v2 限内存/CPU/pids）；当前未引入 Docker/K8s/Celery 独立队列，父进程为执行智能体 run 的进程（API/worker），模型代码始终只在独立子进程运行。

可配置环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `OPS_AGENT_ARTIFACT_BUCKET` | `agent-artifacts` | 产物 MinIO bucket（自动创建） |
| `OPS_AGENT_ARTIFACT_SIGN_TTL_S` | `300` | 临时签名默认有效期秒（30–3600） |
| `OPS_AGENT_ARTIFACT_RETENTION_DAYS` | `90` | 产物保留天数（1–3650）；beat 每 90 天执行一次清理任务 |
| `OPS_AGENT_ARTIFACT_PURGE_BATCH` | `200` | 清理任务每批处理行数（1–1000） |
| `OPS_AGENT_ARTIFACT_MAX_FILES` | `20` | 单次产物文件数上限（硬顶 100） |
| `OPS_AGENT_ARTIFACT_MAX_FILE_BYTES` | `20971520` | 单文件上限（硬顶 200MB） |
| `OPS_AGENT_ARTIFACT_MAX_TOTAL_BYTES` | `52428800` | 总大小上限（硬顶 500MB） |
| `OPS_AGENT_PY_TIMEOUT_S` | `120` | 默认执行超时秒 |
| `OPS_AGENT_PY_MAX_TIMEOUT_S` | `300` | 申请超时的上限秒（硬顶 300） |
| `OPS_AGENT_PY_MEMORY_MB` | `512` | 沙箱内存限制 MB（硬顶 4096） |
| `OPS_AGENT_PY_MAX_CONCURRENCY` | `1` | 沙箱并发上限（最大 2） |
| `OPS_AGENT_PY_WORKSPACE_ROOT` | 系统临时目录/`yw-agent-artifacts` | 任务临时目录根 |
| `OPS_AGENT_CODE_MAX_ROUNDS` | `3` | 写码-执行-修正最大轮次（1–5） |
| `OPS_AGENT_CODE_MAX_TOKENS` | `8192` | 写码模型单次输出上限（硬顶 32768；按当前模型输出上限调整） |

## 3. API（权限 `agent:chat`，仅当前用户本人产物可读；未命中统一 404 `COMMON-0404`）

- `GET /api/v1/agent-artifacts/{artifact_id}` → `{data: {artifact_id, name, filename, extension, content_type, size, size_bytes, sha256, status, download_url}}`
- `GET /api/v1/agent-artifacts/{artifact_id}/download` → 文件字节；响应头 `Cache-Control: private, no-store`、`X-Content-Type-Options: nosniff`、RFC 5987 `Content-Disposition`
- `GET /api/v1/agent-artifacts/{artifact_id}/preview` → `{data: {artifact_id, name, filename, extension, content_type, size, preview_type, previewable, blocks, truncated, message, download_url, preview_url}}`；仅归属用户可读，响应头 `Cache-Control: private, no-store`、`X-Content-Type-Options: nosniff`；docx/图片/文本返回 `blocks`，pdf/xlsx/pptx 返回 `previewable=false` + 下载提示
- `POST /api/v1/agent-artifacts/{artifact_id}/signed-url`，请求体 `{"expiresS": 300}`（兼容 `expires_s`，缺省取配置 TTL，30–3600 钳制）
  → `{data: {artifact_id, filename, url, expires_in, expires_at}}`
- 会话历史 `GET /api/v1/conversations/{id}/messages`：assistant 消息顶层带 `artifacts` 数组（同产物视图，`status=READY`）与 `artifact_result`（`{ok, rounds, error?}`，仅存在时返回；失败历史可读 `ok:false/error`，不返回失败 artifact 行），供刷新后文件卡片/下载。
- SSE 事件（Item69）：`text.delta`（引导文字/生成过程/最终正文/链接）先于 `files.ready`（`{files:[...artifact, status:"READY"]}`）；
  失败/无代码/工具降级不再发射 `file.failed`，不产生失败卡片，由正文文字承载说明；历史 assistant 消息 `content` 以引导文字开头、`artifacts` 顶层仅成功文件，回放顺序文字在前、卡片在后。

## 4. 数据库与迁移

- 新表 `agent_artifact`（`backend/core/modules/agent_artifact/models.py`）：`artifact_id` Identity 主键、`public_id` 唯一、`run_id`、`tool_invocation_id`、`conversation_id`、`message_id`、`user_id`、`filename`、`extension`、`content_type`、`size_bytes`、`sha256`、`bucket`、`object_key`、`status`、`revision`、审计列；索引 `run_id/tool_invocation_id/conversation_id/message_id/user_id`。
- 迁移 `backend/core/migrations/versions/m4_0034_agent_artifacts.py`：`revision=m4_0034_agent_artifacts`，`down_revision=m4_0033_knowledge_pipeline`；仅新建/删除 `agent_artifact` 表，不修改既有表；`alembic heads` 唯一 head 为 `m4_0034_agent_artifacts`。
- 业务库升级须按负责人/技术经理批准的窗口执行（先备份、迁移、只读核验、重启加载新代码）。本次已按批准窗口于 2026-12-24 完成：`alembic_version` 由 `m4_0033_knowledge_pipeline` 升级为 `m4_0034_agent_artifacts`，`agent_artifact` 表+5 索引已创建（additive，既有表行数/Max/哈希不变），API/worker/beat 已重启加载新代码；迁移后备份 `D:\Backup\yw_agent\m4_0034_post_20261224_041708.dump`（3,588,872 字节，SHA-256 `359f75e8845bd787103a27065bd69eeb399a401d1549deb65b03d58b291e67c1`；本机无 `pg_dump`/`sys_dump`，沿用 psycopg2 等价完整逻辑备份并校验结构/行数/identity 序列通过；生产环境优先使用原生 `pg_dump`/`sys_dump`）。迁移前基线快照 `manager_baseline_pre.json` 与迁移后快照 `manager_baseline_post.json` 留证；单轮真实 E2E 4/4 PASS，清理两遍 `ok=true`/`residual=0`，DB/MinIO 恢复迁移前基线（`audit_log` 未删；E2E 窗口 `usage_log` 13 条、临时 `sys_session`、测试产物与空桶已清理）。

## 5. Python 依赖与中文字体部署

`pyproject.toml` 依赖新增/明确：`python-docx`、`python-pptx`、`openpyxl`、`pandas`、`matplotlib`、`pillow`、`psutil`（Windows Job Object 兜底；内网安装可用 wheel 离线包）。
部署环境安装：`python -m pip install -e .`（或使用离线 wheel 源），并确认 `python -c "import docx, pptx, openpyxl, pandas, matplotlib, PIL"` 均成功。

图表/图片内中文必须依赖系统字体，**部署机器需预装中文字体**：

- **Windows**：系统自带微软雅黑（`C:\Windows\Fonts\msyh.ttc`）与黑体（`simhei.ttf`），无需额外安装；验证 `dir C:\Windows\Fonts\msyh*`。
- **Linux（Ubuntu/Debian 系）**：`apt-get install -y fonts-noto-cjk fonts-wqy-microhei`；
  **RHEL/CentOS/openEuler/麒麟系**：`yum install -y google-noto-sans-cjk-ttc-fonts wqy-microhei-fonts`（或 `dnf` 等价包）；
  安装后执行 `fc-cache -fv` 并确认 `fc-list :lang=zh` 有输出；容器/最小化系统同样需要在运行镜像中安装字体包。
- **matplotlib 配置**：沙箱已强制 `MPLBACKEND=Agg`，并为每个任务隔离 `MPLCONFIGDIR` 到临时目录；代码生成提示要求设置字体回退列表
  `['Microsoft YaHei', 'Noto Sans CJK SC', 'WenQuanYi Micro Hei', 'SimHei', 'DejaVu Sans']` 及 `axes.unicode_minus=False`。
  首次安装字体后清理旧字体缓存（`rm -rf ~/.cache/matplotlib`）或依赖逐任务临时缓存。
- **Pillow 绘制中文**：需显式加载字体文件（如 Windows `msyh.ttc`/`simhei.ttf`，Linux `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc` 或 `fc-match -f '%{file}' 'Noto Sans CJK SC'` 查询路径）。
- 未安装中文字体时生成不会失败，但中文可能显示为方框；验收前按上文命令确认环境字体。

### Linux/Windows 生产部署检查单（发布前逐项确认）

1. **依赖与中文字体**：`python -m pip install -e .`（内网用离线 wheel）；验证 `python -c "import docx, pptx, openpyxl, pandas, matplotlib, PIL, psutil"`；Windows 验证 `msyh.ttc`/`simhei.ttf` 存在；Linux 安装 `fonts-noto-cjk`/`fonts-wqy-microhei` 后执行 `fc-cache -fv` 并确认 `fc-list :lang=zh` 有输出，容器镜像同样预装字体；首次装字体后清理旧 matplotlib 缓存。
2. **数据库迁移**：停写并做整库备份（生产优先 `pg_dump`/`sys_dump`；本机无客户端时使用等价逻辑备份并校验）→ `python -m alembic -c alembic.ini upgrade head`，确认唯一 head 为 `m4_0034_agent_artifacts`（`down_revision=m4_0033_knowledge_pipeline`，仅新增 `agent_artifact` 表+5 索引）→ 只读核验 `alembic_version`/新表为空/既有表行数不变 → 重启 **API**（加载新路由与工具代码；现有 worker/beat 无新队列/任务，重启可选）→ 检查 `/healthz` 与下载鉴权；失败仅可 `alembic downgrade m4_0033_knowledge_pipeline`（只删新表），不得直接改 `alembic_version`。当前窗口备份：`D:\Backup\yw_agent\m4_0034_post_20261224_041708.dump`（3,588,872 字节，SHA-256 `359f75e8845bd787103a27065bd69eeb399a401d1549deb65b03d58b291e67c1`）。
3. **隔离门禁（P1 发布阻断，不可跳过）**：当前父进程（API/worker 内执行 run 的进程）与沙箱子进程同 OS 账号、持有 DB/MinIO/JWT/Redis 配置，开发 Windows 同账号属弱隔离；生产必须：Windows 使用独立低权限本地账号运行沙箱/父进程 + NTFS ACL 拒绝读取仓库、`config`、`.env`、密钥与备份目录 + 防火墙禁出站；或 Linux 使用专用低权限用户/独立容器（非 root、只读根文件系统、`--network=none` 或出站拒绝、cgroup v2 限内存/CPU/pids）+ 禁出站；禁止与 API 同账号/同权限运行。后续迭代迁独立执行 worker/队列。
4. **权限与开关**：工具默认使用 `agent:chat`，旧助手（含已发布快照）未显式 `tool_enabled["artifact.python_generate"]=false` 时自动启用；生产仅向可信运维用户授予 `agent:chat`，不需要时显式关闭该工具；`signed-url` 返回短时 MinIO 预签名地址，MinIO 端点不得公网暴露/不得记录到日志或缓存，前端优先使用 Bearer 下载。
5. **并发/超时/资源**：按容量设置 `OPS_AGENT_PY_TIMEOUT_S`（默认 120，上限 300）、`OPS_AGENT_PY_MAX_TIMEOUT_S=300`、`OPS_AGENT_PY_MAX_CONCURRENCY`（默认 1，最大 2）、`OPS_AGENT_CODE_MAX_ROUNDS`（默认 3，硬顶 5）、`OPS_AGENT_PY_MEMORY_MB`（默认 512，硬顶 4096）、`OPS_AGENT_PY_WORKSPACE_ROOT` 与 `OPS_AGENT_ARTIFACT_*` 限额；注意并发信号量仅进程内（多 API 实例不保证全局 1–2）、取消 run 不会立即杀子进程、Linux 正常退出不 killpg 后台子进程、Windows Job 缺 ActiveProcessLimit/JobMemory 且 Popen 后才 Assign、Linux rlimit 仅 AS/CPU（P1-2 遗留，上线前收口或书面接受）。
6. **产物清理与生命周期**：默认保留 90 天（`OPS_AGENT_ARTIFACT_RETENTION_DAYS` 可调，1–3650）；`agent_artifact.purge` 每 90 天由 beat 执行一次，仅扫描 `agent-artifact` 专用 bucket 且对象键以 `agent-artifacts/` 开头的过期记录，先严格删除 MinIO 对象、再删除 `agent_artifact` 行；明确排除知识库原件桶 `ops-originals`（键前缀 `knowledge/`），不会删除知识库源文件。对象删除失败时保留 DB 行由下一轮重试。清理不删除 `audit_log`，会话删除不会自动删除已生成产物；下载为整文件读入内存（单文件 ≤20MB），高并发场景需评估内存与限流。
7. **验收与留证**：执行单轮真实 CHAT 冒烟（生成 docx/pptx/xlsx/中文图表、检查 SSE `files.ready`、历史 `artifacts`、鉴权下载与未认证 401/不存在 404），记录迁移/备份/清理/基线前后证据；本机已验证项与覆盖缺口（`signed-url`、失败重试/错误回传、非本人 token 404 仅单测覆盖，未做真实 E2E）见交付报告。

## 6. 测试与验证命令

```powershell
C:\Python314\python.exe -m pytest tests/test_item72_artifact_naming.py tests/test_item72_artifact_preview.py -q
C:\Python314\python.exe -m pytest tests/test_item68_agent_artifact.py tests/test_item69_artifact_fixes.py -q
C:\Python314\python.exe -m pytest tests/test_agent_decision.py tests/test_free_query.py tests/test_item66_phase2.py tests/test_conversation_delete.py tests/test_message_attachments.py tests/test_migrations.py -q
C:\Python314\python.exe -m alembic -c alembic.ini heads
C:\Python314\python.exe tests/check_contracts.py
python -m ruff check --select E4,E7,E9,F backend tests/test_item68_agent_artifact.py
lint-imports
```

单测覆盖：执行器成功/超时/强杀/进程树分支（Windows Job/psutil/taskkill 与 POSIX killpg）/环境隔离/临时目录清理/超时与并发钳制；
收集白名单/数量大小上限/重复文件名；Service 落库/MinIO/失败与超时 stderr 回传/回滚清理/归属鉴权下载/临时签名/Content-Disposition；
节点 stderr 回传重试/最大轮次/硬顶/缺失代码/files.ready/最终 Markdown 链接；决策路由与提示词开关；ToolExecutor `run_id` 传递与调用关联；API 下载与签名参数（`expiresS`）；会话历史 artifacts 透传；迁移链唯一 head。
Item69 单测：原句（生成模拟数据用图表表示/给我个报告）误触发守卫降级 GENERATION、明确文件载体保留 artifact；决策提示词含明确载体规则与反例；fence/裸代码/带解释文字/空内容解析；空代码多轮提示与错误信息互异；先 `text.delta` 后 `files.ready`、历史正文前缀先于卡片；失败不发 `file.failed`、Compose 文字降级（模型文字/确定性安全说明均无“文件生成失败”死文案）。
真实端到端已于 2026-12-24 负责人协调窗口、服务重启及迁移后执行：单轮真实 CHAT（现有模型路由，非 mock）4/4 PASS——生成 docx（35,683B）/pptx（29,645B）/xlsx（5,219B）/中文图表 docx（68,186B，内嵌 1080×675 PNG；同轮另产 1 张图表 PNG，共 5 产物/4 主卡片），验证卡片/SSE `files.ready`/历史 `artifacts`/鉴权下载 200 与响应头/sha256/size/未认证 401/不存在 404/`tool_invocation` 成功；清理两遍 `ok=true`、`residual=0`，DB/MinIO 恢复基线（`audit_log` 未删）。未做真实 E2E 的覆盖缺口：`signed-url` 签名链接、失败重试/错误回传（真实模型多轮）、非本人 token 越权 404（由 Item68 单测覆盖）；证据与完整交付报告见 E2E 证据目录（`ITEM68_FINAL_REPORT.md`、`*_report.json`、`*_cleanup_report.json`、`samples/`）。

## 7. Item73：确定性 docx→PDF 与写码输出上限提升

- **确定性转换**：用户说“把这个文件/这个报告/这份报告 生成 pdf / 转换成 pdf”且当前会话存在 ACTIVE docx 时，`ArtifactGenerateNode` 先调用 `artifact` 契约的 `convert_docx_to_pdf(args, run_token, run_id)`（不进入写码模型/沙箱）；`AgentArtifactService.convert_docx_to_pdf` 按当前 run 所属会话查最近 ACTIVE docx（校验 `user_id` 归属，显式 `source_artifact_id` 同样校验），经现有 MinIO/store 读取，`backend/core/modules/agent_artifact/pdf_convert.py` 用 python-docx 解析标题/正文/表格/内嵌图片，reportlab 5.2.0 在内存重建 A4 PDF（CJK 字体优先 `msyh.ttc`/`simhei.ttf`，Linux Noto/WQY，缺失回退 `STSong-Light`），再复用 `_persist` 落 MinIO/DB 与现有 `artifact_view`、`files.ready` 卡片/`bind_message` 绑定。
- **文件名/鉴权**：沿用源 docx 语义 stem + `.pdf`（源名是通用占位时用请求语义主题，显式“命名/另存为/文件名”优先请求名），继续复用 Item72 的非法字符清洗/限长/同会话 `_2` 防重名；下载与预览仍走现有归属鉴权接口。普通“生成新 PDF/Word+PDF”请求不触发转换。
- **失败兜底**：无可用源 docx、越权/非 docx、读取/解析/转换失败或超过 30s 保护时返回结构化失败并继续原写码 PDF 路径，不卡住请求。
- **写码上限**：`decision.ARTIFACT_CODE_MAX_TOKENS_DEFAULT` 由 8192 提高到 16384（`OPS_AGENT_CODE_MAX_TOKENS` 可覆盖，钳制 1024~32768）；`AsyncModelGateway.chat_stream_trace` 保留 `finish_reason`，`_write_code` 检测 `finish_reason=length` 或未闭合围栏截断后，下一轮自动调用 `next_artifact_code_max_tokens` 升限（至少翻倍/加 4096，封顶 32768），重试提示明确要求精简/复用/完整闭合并标注本轮 `max_tokens`；PDF/长报告系统提示增加精简约束。
- **孤儿恢复**：确认 5904448 已有启动 `recover_orphan_runs()`（RUNNING/PENDING run 及残留 RUNNING node → FAILED `AGENT-1420`，清理 `lease_owner/lease_until`，含 `tests/test_item71_orphan_recovery.py`）已覆盖单 API 进程重启场景，未重复实现；启动测试回归通过。
- **依赖**：`pyproject.toml` dependencies 增补 `reportlab>=5.0,<6`（本地 5.2.0 已验证 `msyh.ttc` 中文字体注册）；当前仓库无 `requirements*.txt`，部署依赖以 `pyproject.toml` 为准。
- **测试命令**：
  ```powershell
  C:\Python314\python.exe -m pytest tests/test_item73_pdf_conversion.py tests/test_item73_max_tokens.py tests/test_item71_orphan_recovery.py -q
  C:\Python314\python.exe -m pytest tests/test_item72_artifact_naming.py tests/test_item72_artifact_preview.py tests/test_item69_artifact_fixes.py -q
  C:\Python314\python.exe tests/check_contracts.py
  ```

