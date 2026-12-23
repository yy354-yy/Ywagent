# Item68 最终契约同步（锁定 WIP；2026-12-24 03:46）

依据：技术经理最终裁决（锁定 WIP/前端 `99a41ef`/`18f53a1` 契约，不再改名/重写；迁移 `revision=m4_0034_agent_artifacts`、`down_revision=m4_0033_knowledge_pipeline`；对外 `artifact_id=public_id`、仅 READY 进 artifacts）。后端本地提交 `e98acc5` + `7cb2585`（加固/脱敏）+ 本次迁移 revision 回归 WIP 复数名提交（均本地，不 push）。

## 1. 最终锁定清单（前端/测试/架构/审计以此为准）

- **工具名**：`artifact.python_generate`（不改 `file.generate`）
- **工具输入**：`{"code": "<必填，完整 Python 源码>", "title"?: "<可选标题，≤120>", "timeout_s"?: <可选，秒，clamp 1..300，默认 120>}`
- **权限**：`agent:chat`（未新增 `tool:file:generate` 权限码/种子）；`tool_enabled.artifact.python_generate=false` 显式关闭；`authorized_assistant` 对未显式关闭的助手（含旧发布快照）自动加入该工具；不需重发/迁移权限种子。禁用由 `ToolExecutor` 返回 `TOOL-1403`。
- **决策/循环**：`action=TOOL_QUERY`，单工具 `tool=artifact.python_generate`，`params={instruction, title?}`（模型不在决策 JSON 写代码）；`capability_for_decision` → 能力 `ARTIFACT`（单步 plan 归一化为单工具；含 artifact 的多步 plan 也兜底路由）；`ArtifactGenerateNode` 调代码编写模型（`max_tokens=4096`，路由 `ARTIFACT`/`CHAT`）输出 fenced Python → `ToolExecutor` 执行；失败把 exit_code/timed_out/error/stderr 尾部回传模型修正，最多 `OPS_AGENT_CODE_MAX_ROUNDS`（默认 3，硬顶 5）轮。
- **工具/循环错误**：工具 handler 不抛异常击穿 run；最终失败结构 `artifact_result={ok:false,rounds,error}`，`ComposeNode` 输出确定性中文失败说明、`run.completed` 成功结束（工具降级）；`files.ready`/`file.failed` 见下。权限/禁用错误走 `AUTH-1403`/`TOOL-1403`，工具超时走 `TOOL-1504`；未新引入 `ARTIFACT-15xx` 错误码，遇到内部失败统一映射安全中文文案。
- **执行器**：独立子进程 `[sys.executable,"-I",sandbox_worker.py,script]`、`shell=False`、`stdin=DEVNULL`、`cwd=任务独立目录`；环境白名单重建（`PATH,HOME,USERPROFILE,TEMP,TMP,TMPDIR,TZ,LANG,LC_ALL,PYTHONIOENCODING,PYTHONUTF8,PYTHONNOUSERSITE,MPLBACKEND=Agg,MPLCONFIGDIR`，Windows 另加 `SYSTEMROOT/WINDIR/COMSPEC/PATHEXT/NUMBER_OF_PROCESSORS/PROCESSOR_ARCHITECTURE/OS`；不透传 `OPS_*`/DB/MinIO/JWT/Redis/代理）；每任务 `task-*` 目录并在 finally 清理；超时默认 120s/上限 300s，超时/取消强杀进程树（Windows Job Object `KILL_ON_JOB_CLOSE`+内存/时间限制，psutil/taskkill 兜底；Linux `start_new_session`+`killpg`+`rlimit`）；并发信号量默认 1、上限 2；stdout/stderr 各截断 8KB；代码不落库/审计仅摘要。
- **产物验收**：仅收集工作目录内普通文件，忽略 `.runner/.tmp/__pycache__`/隐藏/符号链接/越界；扩展名白名单 `docx/pptx/xlsx/csv/pdf/png/jpg/jpeg/md/txt`（`.jpeg` 已按审计/冻结白名单加入，`.jpg` 继续支持）；默认 1..20 个、单文件 ≤20MB、合计 ≤50MB（可调有硬顶）；SHA-256；父进程已加：工作目录/out symlink/reparse 拒绝、hardlink/特殊文件拒绝、文件名 NFC/Windows 保留名/尾点空格/长度 255 清洗、OOXML zip 成员/解压大小/压缩比/路径穿越/宏/OLE/外部关系预检、PDF 头校验、Pillow 格式+verify+像素≤2500万、csv/md/txt UTF-8 无 NUL。
- **存储/DB**：MinIO bucket `OPS_AGENT_ARTIFACT_BUCKET`（默认 `agent-artifacts`，自动建桶）；对象键 `agent-artifacts/{user_id}/{run_id|adhoc}/{public_id}/{filename}`；仅成功产物落库；DB 失败回滚已上传对象。表 `agent_artifact` 字段：`artifact_id` Identity PK、`public_id`(26,unique)、`run_id`、`tool_invocation_id`、`conversation_id`、`message_id`、`user_id`、`filename`、`extension`、`content_type`、`size_bytes`、`sha256`、`bucket`、`object_key`、`status`('ACTIVE')、`revision`、审计四列（`created_at/created_by/updated_at/updated_by`）；索引 `run_id/tool_invocation_id/conversation_id/message_id/user_id`。无物理 FK（逻辑关联 run/tool_invocation/message）。
- **迁移**：`backend/core/migrations/versions/m4_0034_agent_artifacts.py`，`revision=m4_0034_agent_artifacts`（按经理最终裁决保持 WIP 复数名）、`down_revision=m4_0033_knowledge_pipeline`；仅新建/删除 `agent_artifact` 表+5 索引，不改既有表/旧迁移/seed；升级/降级带 `SET LOCAL lock_timeout='5s'`；单一 head。**未对业务库执行**，业务库仍 `m4_0033_knowledge_pipeline`，真实迁移由经理窗口执行。
- **下载/签名 API**（权限 `agent:chat`；Bearer；仅产物归属用户；未命中/非本人统一 404 `COMMON-0404`；无过期 410/清理任务）：
  - `GET /api/v1/agent-artifacts/{artifact_id}` → `{"data": ArtifactView}`
  - `GET /api/v1/agent-artifacts/{artifact_id}/download` → 文件字节；响应头 `Content-Type`、`Content-Disposition: attachment; filename="..."; filename*=UTF-8''...`、`Cache-Control: private, no-store`、`X-Content-Type-Options: nosniff`
  - `POST /api/v1/agent-artifacts/{artifact_id}/signed-url`，请求 `{"expiresS":300}`（兼容 `expires_s`，缺省配置 TTL=300，clamp 30..3600）→ `{"data":{"artifact_id","filename","url","expires_in","expires_at"}}`（MinIO 预签名 URL，仅归属用户可申请；短时有效，过期重新申请）
  - 元数据视图 `ArtifactView`：`artifact_id`(=public_id 字符串)、`name`、`filename`、`extension`、`content_type`、`size`、`size_bytes`、`sha256`、`status:"READY"`、`download_url:"/api/v1/agent-artifacts/{artifact_id}/download"`；不含 `bucket/object_key`。
- **SSE**：沿用 WIP 新事件，前端 `99a41ef` 已消费：
  - `event: files.ready` → `{"files":[ArtifactView,...]}`（每个 `status:"READY"`）
  - `event: file.failed` → `{"files":[{"file_id":"artifact-failed-<run_pk>","name":"<title 或 文件生成>","status":"FAILED","error":"安全中文文案"}]}`
  - 不发 `file.created`/`file.updated`；`tool.completed` 仍发（`tool_name:"artifact.python_generate"`, `status:"OK"|"FAILED"`, 可选 `duration_ms/summary/error_code`），payload 当前不带 `artifacts`；最终失败/取消不持久化失败 artifact 行，取消/终止时无 `files.ready`/`file.failed`（前端清理本地生成中占位卡片）。
- **最终消息/历史 DTO**：runtime `_finish_success` 在 assistant 消息 content 增 `artifacts`（同 ArtifactView 列表数组）及 `artifact_result:{ok,rounds,error?}`（不存代码/原始 stderr）；落库后 `bind_message` 回填 `message_id/conversation_id`；`GET /api/v1/conversations/{id}/messages` 的 assistant 行顶层 `artifacts`（仅非空时出现，旧消息无该键）与 `artifact_result`（仅存在时出现；失败历史可读 `ok:false/error`）；无 `files/generated_files/attachments` 新字段；用户消息/既有上传附件不变。
- **失败卡片（`artifact_result`）**：最终失败时最终消息 `artifact_result={"ok":false,"rounds":N,"error":"..."}`；无成功 artifacts 数组/卡片；SSE `file.failed` 给失败卡片；成功时 `artifact_result={"ok":true,"rounds":N}`（artifacts 在顶层）。
- **默认助手 `tool_enabled` 现状**：默认活动助手 `tool_enabled` 无 `artifact.python_generate=false` 时即自动启用（`authorized_assistant` 代码逻辑，无需重发发布快照/新权限）；只读探查：后端读取活动发布快照或调用 `authorized_assistant(user_id, "artifact.python_generate")["tool_enabled"]`，或调既有助手查询 API 看 `tool_enabled`；显式关闭通过常规草稿保存 `tool_enabled={"artifact.python_generate": false}` 并发布（可回滚）；未改默认模板/默认路由/权限种子。
- **真实 CHAT 触发提示词模板**（E2E 用；决策模型按现有系统提示词应输出 `TOOL_QUERY/artifact.python_generate/params={instruction,title}`）：
  - Word 报告：`帮我生成一份本周数据库巡检报告的 Word 文档，包含巡检概述、关键指标表格、风险与建议`
  - PPT：`帮我生成一份数据库巡检汇报 PPT，包含标题页和 3 页要点`
  - Excel：`帮我生成一份数据库巡检指标 Excel 表格，包含指标、数值、状态三列`
  - 中文图表报告：`帮我生成一份包含中文图表的本周数据库巡检 Word 报告，图表标题为 CPU 使用率趋势`
  - 说明：无规则硬编码快路径，真实 CHAT 依赖决策 LLM 输出上述 JSON；若决策模型输出偏离，续步/重试规则会引导回到 artifact 工具；如 E2E 发现模型不触发，请把实际 decision 返回发我定位提示词。
- **清理/主键/FK**：`agent_artifact.artifact_id` 为 Identity PK；无物理 FK/级联；E2E 清理顺序：按 `run_id` 查 `agent_artifact` → 删除对应 MinIO 对象（`bucket/object_key`）→ `DELETE FROM agent_artifact WHERE run_id=...` → 再按既有流程清理 run/session/message（如需）；`audit_log` 只追加不删；临时目录由执行器 finally 清理；代码不落库。暂无过期 artifact 自动清理任务/表字段 `expires_at`、`PENDING/FAILED/CANCELED` 状态机（仅成功 `ACTIVE` 行，`status` 视图恒 `READY`）——列为遗留项。
- **前端契约**（已交付 99a41ef/18f53a1，不改名）：`ArtifactView` 字段如上；实时 `files.ready`/`file.failed`；历史 `row.artifacts`；下载走 `download_url` Bearer fetch/blob 或 `POST signed-url` 临时链接；图片/文件卡不内联预览任意内容。

## 2. 与冻结 v1 的差异（经理 03:40 更正后按 WIP 锁定；如实披露）

1. 工具名 `artifact.python_generate`（非 `file.generate`）；权限 `agent:chat`（非 `tool:file:generate`）；输入 `code/title/timeout_s`（非 `filename/description/data`）；脚本直接写 cwd；沙箱另提供精确键 `AGENT_OUTPUT_DIR`（=cwd）、`AGENT_INPUT_DIR`（`.runner/input/data.json` 空对象）、`AGENT_CJK_FONT`（自动探测字体路径）作为可选约定，模型代码仍用 cwd 与字体回退列表。
2. 循环为 `ArtifactGenerateNode` 直接写码-执行-重试（默认 3/硬顶 5 轮），非 `GENERATION` 可选 plan / `PLAN_GENERATION` / 每 run 2 次；无 `ARTIFACT-1501/1502/1503/1504` 错误码。
3. 未新增 Celery `agent.file_generate` 任务与 `q.agent` 独立 worker：由执行智能体 run 的父进程启动独立 `python -I` 子进程并验收上传。**开发/Windows 同账号为弱隔离，生产需独立低权限账号/NTFS ACL 或 Linux 专用用户/容器+禁出站（P1 前置风险，不阻断本轮功能验收）**；API 进程不 exec/eval 模型代码，但父进程仍可能位于 API 进程，尚未实现入队隔离。
4. 下载/签名：保留 WIP 的 `/api/v1/agent-artifacts/...` 与 `POST .../signed-url`（前端已实现）；未加 `GET /api/v1/agent/artifacts/...` 新路由；无过期 410；临时签名会向已鉴权归属用户返回 MinIO 预签名 URL（短时 30-3600s），不公开 bucket/凭证；如安全评审认为不可接受，可后续切换纯后端流式下载（前端 download_url 不变）。
5. 表字段按 WIP 模型（`filename/extension/content_type/status=ACTIVE/revision` 等），非冻结 v1 的 `name/ext/mime/session_id/description/error_code/error_detail/expires_at` 状态机；迁移 revision 按经理最终裁决保持 `m4_0034_agent_artifacts`（表 `agent_artifact` 单数、bucket `agent-artifacts` 复数）。
6. SSE 采用新事件 `files.ready`/`file.failed`（非仅 `tool.completed.artifacts`）；前端 99a41ef 已消费；`tool.completed` 保持原 payload。

## 3. 审计高价值加固项落实状态（04:00 更新）

已做：独立子进程 `python -I`/`shell=False`/环境白名单/每任务临时目录清理/超时强杀进程树/Job Object 与 psutil 兜底/POSIX killpg+rlimit/并发与大小数量限制/白名单/符号链接忽略/路径越界校验/SHA-256/代码不落库/stderr 截断/归属鉴权 404/下载 `no-store`+`nosniff`+RFC5987/DB 失败补偿删除已上传对象/`close_fds=True`。
已补（本次提交）：产物验收工作目录 symlink/reparse 拒绝、hardlink(nlink>1)/设备/管道拒绝、`O_NOFOLLOW` 打开+`fstat` 复核、OOXML zip 预检（成员数/单成员与总解压大小/压缩比/路径穿越/符号链接成员/`vbaProject.bin`/`oleObject*`/`embeddings`/`activeX`/External 关系）、PDF `%PDF-`、Pillow 格式+verify+像素≤2500万、csv/md/txt UTF-8 无 NUL、文件名 NFC/Windows 保留名/尾点空格/非法字符/长度≤255；环境精确键 `AGENT_OUTPUT_DIR`/`AGENT_INPUT_DIR`/`AGENT_CJK_FONT`（不宽泛透传 `AGENT_*`），`PYTHONDONTWRITEBYTECODE=1`，`AGENT_INPUT_DIR/data.json={}`，字体路径自动探测（`OPS_AGENT_CJK_FONT` 仅父进程读取后以 `AGENT_CJK_FONT` 传入）；stderr/stdout 清洗（1500 字符、去控制字符、`sk-`/Bearer/JWT/password/token/api_key/DSN 脱敏）；`list_messages` 新增 `artifact_result`。
仍遗留（P2，报告披露）：Windows `CREATE_SUSPENDED` 再 Assign/Resume 未做（当前先启动再 Assign + psutil/taskkill 兜底）；Redis 并发租约/过期清理未做（进程内信号量 1-2）；Celery `q.agent` 独立队列未做（WIP 父进程直接拉子进程）；过期 artifact/孤儿对象清理任务未做；`expires_at/status` 状态机未做；无每用户速率/全局队列/磁盘配额；PDF JS 深度检查未做（仅头校验）；签名 URL 会向归属用户返回短时 MinIO 预签名 URL（WIP 前端已用；生产可改纯流式）。

## 4. E2E 依赖/解释器（已解决，无阻塞）

- 解释器：`C:\Python314\python.exe`（Python 3.14.6）；已安装并实测：`python-pptx 1.0.2`、`matplotlib 3.11.2`（含 contourpy/fonttools/kiwisolver/pyparsing/XlsxWriter 依赖）、`pandas`、`openpyxl`、`python-docx`、`pillow`、`psutil`；`pypdf` 未安装但本轮不需要（PDF 可选由 matplotlib PdfPages 生成）。
- 只读导入实测：`C:\Python314\python.exe -c "import docx,pptx,openpyxl,pandas,matplotlib,PIL,psutil; print('ok')"` → `ok`。
- 沙箱冒烟：一次脚本真实生成 docx/pptx/xlsx/csv/pdf/png/jpg/md/txt 全部 9 类产物，`ok=true, exit_code=0, cleaned=true, ~1.2s`，含 matplotlib 中文标题（Windows 自带微软雅黑/黑体/宋体）；中文字体部署文档在 `docs/item68-agent-artifacts.md`（Linux 装 `fonts-noto-cjk`/`wqy-microhei` + `fc-cache`，Windows 自带字体兜底）。
- 运行期不联网安装依赖；如生产离线部署需把上述 wheel 随离线包同步（已记部署文档）。

## 5. 当前提交与待办

- 本地提交 `e98acc5`（26 文件，+2869/-33）+ `7cb2585`（产物验收加固、stderr 脱敏、`artifact_result` 历史透传、迁移临时改名）+ 本次迁移 revision 回归 `m4_0034_agent_artifacts` 提交（均本地，不 push）。
- 已通过：`tests/test_item68_agent_artifact.py` 24 passed；全量 `pytest`：772 passed, 522 skipped, 5 warnings in 32.45s；ruff 0 问题；`tests/check_contracts.py` 通过；`lint-imports` 5 kept；`alembic heads` 复验为 `m4_0034_agent_artifacts (head)`。
- 待经理窗口：真实迁移 `m4_0033→m4_0034_agent_artifacts` + 重启加载 + 真实 CHAT E2E（docx/pptx/xlsx/中文图表报告）+ 清理台账。
