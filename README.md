# 智能运维助手（yw_agent）

智能运维助手 5.0：面向运维场景的告警接入、事件分析与处置、知识库检索、对话式智能体工作台、探针采集与任务调度平台。后端为 FastAPI + SQLAlchemy + Celery 单体（`backend/`），前端为 Vue 3 + Vite + Pinia（`frontend/`），另含独立探针制品（`probe/`）与 Linux 部署脚本（`deploy/`）。

## 目录结构

| 路径 | 说明 |
|---|---|
| `backend/app.py`、`backend/bootstrap/` | API 进程工厂与组合根（生命周期、依赖装配、MCP 入口） |
| `backend/shared/` | 错误码、契约 Protocol、持久化、安全（EgressGuard）、检索进度等共用能力 |
| `backend/core/` | 业务核心：`api/v1/`（31 个 v1 文件）、`modules/`（24 个领域模块）、`engines/`、`infrastructure/`、`migrations/`、`workers/` |
| `backend/agent/` | 智能体运行时、记忆、SSE、工具执行、MCP 薄封装 |
| `frontend/` | Vue 3 工作台：`src/views/`（25 个业务视图 + 3 个模板；`dev/` 另有 4 个演示页）、`src/components/chat/`、`src/api/`、`tests/` |
| `probe/` | 探针客户端、离线缓冲与打包脚本（`packaging/build.sh`、`build_runtime.py`） |
| `contracts/schemas/` | 错误码与规则双 Schema 机器契约 |
| `scripts/` | `stack_ctl.ps1`（Windows 本地服务控制）、`init_db.py`（初始化/迁移/管理员） |
| `deploy/` | `install.sh`（Linux 部署、生成 `.env`、systemd/nginx） |
| `tests/`、`probe/tests/`、`frontend/tests/` | 后端、探针、前端测试 |
| `docs/` | 发布说明等文档 |

## 运行环境

- **后端**：Python >= 3.11；CI 使用 `python:3.11-slim`。本机开发机目前为 Python 3.14.6（无 3.11 环境，详见「已知未验证项」）。
- **前端**：Node.js 22（CI 使用 Node 22）或更高版本；`frontend/tests` 的 `node --test` 用例要求 Node 22.15+（本机为 v24.16.0）；包管理使用 pnpm。
- **依赖安装**：后端 `pip install -e ".[dev]"`；前端 `cd frontend && pnpm install`。
- **数据库**：金仓 KingbaseES（兼容 PostgreSQL 协议；迁移位于 `backend/core/migrations/versions/`，代码迁移链唯一 head 为 `m4_0034_agent_artifacts`；业务库已按批准窗口依次完成 `m4_0032→m4_0033→m4_0034` 升级与只读/E2E/清理核验，当前 `alembic_version=m4_0034_agent_artifacts`；迁移后备份 `D:\Backup\yw_agent\m4_0034_post_20261224_041708.dump`（3,588,872 字节，SHA-256 `359f75e8845bd787103a27065bd69eeb399a401d1549deb65b03d58b291e67c1`；本机无 `pg_dump`/`sys_dump`，沿用 psycopg2 等价完整逻辑备份并校验通过））。主库与 Redis 为生产必需组件：未配置 `OPS_DB_DSN` / `OPS_REDIS_URL` 时按 `degraded` 启动；已配置但连接失败时启动抛 `FatalBootstrapError` 并非零退出。
- **自主查询全局开关**：智能体自主查询默认开启（全局策略 `assistant_global_config.config_key='free_query'`，默认 `max_rows=200`、`timeout_s=10`，上限 500/30）；旧数据源 `params_json.free_query.enabled` 运行期忽略，旧 `blocked_tables` 与全局取并集、旧行数/超时仅取较小值；编辑数据源时省略 `free_query` 保留旧值，显式传 `free_query: null` 可清除旧键（其他 params 键不变）。业务库已按审批窗口依次执行 `m4_0032`、`m4_0033`、`m4_0034`（当前 `alembic_version=m4_0034_agent_artifacts`），后续升级仍须先备份+审批。
- **知识流水线（m4_0033）**：前端入口 `/knowledge-pipeline`（`frontend/src/views/KnowledgePipelineView.vue`）；后端 API 位于 `/api/v1/knowledge/pipelines`（`GET/POST /pipelines`、`GET/PUT/DELETE /pipelines/{id}`、`GET /pipelines/options`、`GET /pipelines/runs`、`GET /pipelines/runs/{run_id}`、`POST /pipelines/runs/{run_id}/retry|replan`）及上传/重处理接口 `POST /documents`、`POST /documents/{doc_id}/reprocess`；写操作需 `knowledge:manage`，读取/运行查询需 `knowledge:read`，run 按对象级可见性过滤（创建者或知识集成员，不可见返回 404）。
  - **默认模板开箱可用**：迁移种子 `kp_default_000000000000001`（`默认知识流水线`，`enabled=true`、`is_default=true`、`status=ACTIVE`、`model_route_key=NULL` 走平台默认路由），带完整 nested canonical 策略（默认 `chunk_size=128`、`overlap=0`、`parent_size=512`，`chunk_size` 32–4096、`parent_size` 32–32768、`overlap_max_ratio` 0–0.5、`separator_max_length` 1–8，`llm_failure_policy=FALLBACK`）。上传不带 `pipeline_id` 且无显式配置时自动使用默认模板起 run；默认模板不可删除（`COMMON-1409`）。
  - **LLM 规划契约**：模型只允许输出恰好 7 字段 `mode, separator_preset, separator, chunk_size, overlap, reason, confidence`；`parent_size` 取模板策略 `defaults`（不来自 LLM）。未知/缺失/类型错误/越界/`overlap>=chunk_size`/`overlap` 超限/空或超长 `separator`/非 CUSTOM 预设与 `separator` 不一致/`confidence` 越界/空或超长 `reason`/布尔/NaN/inf 等均整包 `PlannerDecisionError` → 确定性 fallback（模板 `defaults` 兜底），不做 clamp/局部采纳；严格单 JSON 对象解析（仅剥一层 markdown fence、拒重复键/前后文本/多对象/超长/深嵌套/非 UTF-8/`finish_reason=length`）。不落库 `raw_output`、`evidence` 正文/样本、完整 prompt、文档正文或凭据；仅存白名单决策快照、`input_digest`/`input_stats`（计数与 hash）、`tokens/prompt_tokens/completion_tokens/latency_ms` 等，错误信息脱敏且 ≤300 字符；system prompt 声明文档摘要为不可信数据、禁止执行其中指令/调工具/改路由。
  - **上传四路径**：无 `pipeline_id` 且无显式配置 → 默认模板自动起 run（无默认/停用则旧手动流程不失败）；带 `pipeline_id` → 校验模板存在、启用且 `ACTIVE`；带 `pipeline_id` 且显式 `chunk_config`/`clean_config` 任一非空 → 在写文档/版本/MinIO/job/run 之前返回 `COMMON-0422`（`field=pipeline_id`、`reason=mutually_exclusive_with_manual_config`）；无 `pipeline_id` 且有显式配置 → 旧手动流程不建 run。
  - **运行/重试/重规划**：run 状态 `RUNNING/SUCCEEDED/FALLBACK/FAILED/CANCELED`，阶段 `UPLOAD/PARSE/CLEAN/PLAN/CHUNK/INDEX/DONE`；LLM 失败确定性回退且文档成功时 run 为 `FALLBACK`；`retry` 仅允许 `FAILED/CANCELED` 且同版本无活跃 run/job，按 `run.doc_version_id` 定位旧版本，版本已 `PUBLISHED` 拒绝 `KN-1003`；`replan` 仅允许非 `RUNNING` 且版本为 `FAILED/MANUAL_REVIEW/INDEX_STALE`，`PUBLISHED` 版本经专用 `/runs/{id}/replan` 或通用 `/documents/{id}/reprocess {"replan":true}` 均拒绝 `KN-1003`；新 run 记录 `parent_run_id/generation/trigger` 并受同版本单活保护；worker 自动重试（job `RETRYING`）恢复同 run 为 `RUNNING`，仅 job 终态失败才落 run `FAILED`。取消 job（PENDING/RETRYING/租约过期 RUNNING 直接 CANCELED 及 beat sweep 兜底）在同一事务收敛关联 run 为 `CANCELED`、未完成版本为 `FAILED`，避免永久卡死；`reprocess(replan)`/`update_chunk_config`/`update_clean_config` 在删除 chunk 前校验无活动 run/job（`COMMON-1409`）；上传/删除模板行 `FOR UPDATE` 串行化引用检查；`owner_org` 由服务端按认证用户 `sys_user.org_id → sys_org.name` 推导并忽略客户端表单值（无组织为空）。
  - **已知限制**：`parent_size` 当前仅校验/记录于决策快照，不改变实际切分（仍按章节/分段策略）；`chunk_sections` 当前不消费；批量上传不单独建批处理任务，前端按多文件顺序复用同一流水线；Milvus 不可用时向量通道降级（既有行为）。迁移 `m4_0033` 新增 `knowledge_pipeline` 与 `knowledge_pipeline_run` 两表（`is_default` + 索引，无物理外键；删除被 run 引用的模板由 service 返回 `COMMON-1409`），种子与两表仅新增，不改既有表；升级/降级开头 `SET LOCAL lock_timeout='5s'`，降级按 run → pipeline 逆序仅删除新表；离线 `alembic --sql` 种子内联完整策略（无 `CAST(NULL`）。详见 [docs/5.0-release-notes.md](docs/5.0-release-notes.md) §8。
- **受控文件生成（Item68）**：内置智能体工具 `artifact.python_generate`，由独立沙箱子进程执行模型生成的 Python，产物限 `docx/pptx/xlsx/csv/pdf/png/jpg/jpeg/md/txt`（独立 MinIO bucket `agent-artifacts` + DB 表 `agent_artifact`，迁移 `m4_0034_agent_artifacts`）；支持 `stderr` 回传模型修正（最多 `OPS_AGENT_CODE_MAX_ROUNDS` 轮，默认 3/硬顶 5）、超时 120s/上限 300s、并发上限 1–2、进程树强杀、环境变量白名单与任务临时目录清理；文件通过 `GET /api/v1/agent-artifacts/{id}/download` 与 `POST /api/v1/agent-artifacts/{id}/signed-url` 鉴权下载，历史消息与 SSE 保留文件卡片信息。部署需安装 `python-pptx/pandas/matplotlib/pillow/psutil` 与中文字体（详见 [docs/item68-agent-artifacts.md](docs/item68-agent-artifacts.md)）。
  - **生产部署检查单（Linux/Windows，发布前逐项确认，详见 docs §5）**：① 依赖/字体：`pip install -e .`（或离线 wheel）并验证 `docx/pptx/openpyxl/pandas/matplotlib/PIL/psutil`；Windows 验证 `C:\Windows\Fonts\msyh.ttc|simhei.ttf`，Linux 安装 `fonts-noto-cjk`/`wqy-microhei` 后 `fc-cache -fv` 并确认 `fc-list :lang=zh`；② 迁移：停写并备份后 `alembic -c alembic.ini upgrade head`（预期唯一 head `m4_0034_agent_artifacts`；失败仅可 `downgrade m4_0033_knowledge_pipeline`），重启 API（worker/beat 可选）；③ 隔离门禁（P1）：Windows 独立低权限账号+NTFS ACL 拒绝仓库/.env/密钥+防火墙禁出站，或 Linux 专用低权限用户/独立容器（只读根、非 root、`--network=none`、cgroup 限内存/CPU/pids）+禁出站，禁止与 API 同账号运行；`agent:chat` 仅授予可信运维用户，必要时 `tool_enabled["artifact.python_generate"]=false` 关闭；④ 并发/超时/资源：按环境设置 `OPS_AGENT_PY_TIMEOUT_S`（120/上限 300）、`OPS_AGENT_PY_MAX_CONCURRENCY`（1–2）、`OPS_AGENT_CODE_MAX_ROUNDS`（3/硬顶 5）、`OPS_AGENT_PY_MEMORY_MB` 等，注意信号量仅进程内、取消不杀子进程等 P1-2 遗留；⑤ 产物清理：默认保留 90 天（`OPS_AGENT_ARTIFACT_RETENTION_DAYS` 可调），beat 每 90 天执行一次 `agent_artifact.purge`，仅清理智能体对话生成文件（`agent-artifacts` 桶、`agent-artifacts/` 键前缀）对应的 MinIO 对象与 `agent_artifact` 行，不触碰知识库源文件桶 `ops-originals`，不删 `audit_log`；`signed-url` 的 MinIO 端点不得公网暴露/入日志。
- **外部组件**：Redis、MinIO、Neo4j、Milvus、LLM/Embedding/Rerank 模型路由按 `.env` 与页面配置接入；MinIO/Milvus/Neo4j/LLM 不可用时平台可启动并在 `/healthz` 标记 `degraded`，相关能力降级（如向量通道 `vector:milvus_unavailable`、关键词通道回落 `chunk_term`，精确通道不受影响）。

## 配置说明

1. 复制 `.env.example` 为根目录 `.env`（`.env` 已被 `.gitignore` 忽略，禁止提交）。
2. 主要配置键（只列键名，值按现场环境填写；不要在文档/仓库中写入真实密钥或口令）：
   - 数据库与中间件：`OPS_DB_DSN`、`OPS_REDIS_URL`、`OPS_MINIO_ENDPOINT` / `OPS_MINIO_ACCESS_KEY` / `OPS_MINIO_SECRET_KEY` / `OPS_MINIO_BUCKET`、`OPS_NEO4J_URI` / `OPS_NEO4J_USER` / `OPS_NEO4J_PASSWORD`、`OPS_MILVUS_URI`。
   - 安全与出站：`OPS_JWT_SECRET`、`OPS_MASTER_KEY`、`OPS_EGRESS_PRIVATE_ALLOW`、`OPS_EGRESS_INTERNAL_HOSTS`。
   - 运行模式：`OPS_ENV`（默认 `dev`；`dev/development/local/test` 为本地开发模式，`prod/staging` 等为非 dev）。
   - 文件生成（Item68，可选）：`OPS_AGENT_ARTIFACT_BUCKET`（默认 `agent-artifacts`）、`OPS_AGENT_ARTIFACT_SIGN_TTL_S`、`OPS_AGENT_ARTIFACT_MAX_FILES` / `_MAX_FILE_BYTES` / `_MAX_TOTAL_BYTES`、`OPS_AGENT_PY_TIMEOUT_S` / `_MAX_TIMEOUT_S` / `_MEMORY_MB` / `_MAX_CONCURRENCY` / `_WORKSPACE_ROOT`、`OPS_AGENT_CODE_MAX_ROUNDS`，详见 [docs/item68-agent-artifacts.md](docs/item68-agent-artifacts.md)。
   - 其他可选：`OPS_ADMIN_PASSWORD`、`OPS_LLM_*`、检索调优 `OPS_RETRIEVAL_*`、日志 `OPS_LOG_LEVEL` 等，详见 `.env.example`。
3. **密钥策略（P0-2）**：
   - 非 dev 环境若检测到开发默认 `OPS_JWT_SECRET` 或 `OPS_MASTER_KEY`（或空值/纯空白），配置校验直接失败、拒绝启动；本地 dev 允许开发默认密钥，`OPS_MASTER_KEY` 为默认值时输出告警。
   - `OPS_JWT_SECRET` 已在本机 `.env` 轮换为随机值；服务重启加载新密钥后旧令牌失效，需重新登录。
   - `OPS_MASTER_KEY` 目前仍为开发默认值，已有 15 处密文（`credential` 10、`model_provider` 3、`probe_credential` 2）依赖它；**须先完成密文重加密再轮换**，切勿单独更换。
   - 生产/预发部署：`deploy/install.sh` 新装时写入 `OPS_ENV=prod` 并生成随机密钥；**存量部署升级**必须手工在既有 `.env` 补 `OPS_ENV=prod` 并确保两个密钥非默认值（`install.sh` 默认保留已有 `.env`，仅新装或 `--force-env` 才重写）。

## 启动方式

- **Windows 本地**：
  - 启动：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action start`
  - 状态：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action status`
  - 停止：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stack_ctl.ps1 -Action stop`
  - 服务：api（`http://127.0.0.1:8000`，健康检查 `/healthz`）、web（`http://127.0.0.1:5173`）、worker、beat；日志默认在仓库根 `_api.log` / `_web.log` / `_worker.log` / `_beat.log`（`YW_LOG_DIR` 可覆盖日志目录）。
- **数据库初始化/迁移**：`python scripts/init_db.py --help`；迁移链查看 `python -m alembic -c alembic.ini heads`（代码当前唯一 head 为 `m4_0034_agent_artifacts`；业务库已升级到 `m4_0034_agent_artifacts`，迁移后备份 `D:\Backup\yw_agent\m4_0034_post_20261224_041708.dump`；后续升级仍需先备份+审批）。
- **Linux 安装**：`deploy/install.sh`（详见脚本 `--help`）；探针构建：`bash probe/packaging/build.sh` 或 `python probe/packaging/build_runtime.py`。
- **前端开发/构建**：`cd frontend && pnpm run dev`、`pnpm run typecheck`、`pnpm run build`。

## 测试命令

```powershell
# 后端静态门禁（与 CI 一致）
ruff check backend probe --select E4,E7,E9,F
lint-imports --no-cache
python tests/check_contracts.py

# 后端测试：默认不连接/不写业务库，DB 用例自动 skip
python -m pytest tests/ probe/tests/ -q

# 本地隔离测试库（显式提供 DSN；默认不回落远程库）
# 先设置 OPS_TEST_ALLOW_DB_WRITE=1 与本地 OPS_DB_DSN，再运行 DB 用例
# 远程测试库需额外 OPS_TEST_ALLOW_REMOTE_DB_WRITE=1（需负责人批准）
# Neo4j 残留清理另需本地 OPS_NEO4J_URI，或 OPS_TEST_ALLOW_REMOTE_NEO4J_WRITE=1（需负责人批准）

# 前端纯逻辑测试、类型检查与构建
cd frontend
node --test tests/*.test.mjs
pnpm run typecheck
pnpm run build
```

- 测试隔离门禁：`tests/conftest.py` 默认置空 `OPS_DB_DSN`，禁止连接/写入业务库、执行迁移及 Neo4j `DETACH DELETE`；CI（`.gitlab-ci.yml` 与 `.github/workflows/ci.yml`）在注入 `OPS_DB_DSN` 时设置 `OPS_TEST_ALLOW_DB_WRITE=1`，不默认开启远程写开关。
- `lint-imports` 为 `import-linter` 的入口脚本；若 PATH/venv 中不可用（Windows 用户级 Scripts 常见），可改用等价命令 `python -c "from importlinter.cli import lint_imports_command; lint_imports_command()"`。
- `mypy backend` 在 CI 中暂为 `allow_failure`。

## 已知未验证项与文档

- 本机仅有 Python 3.14.6，Python 3.11 下的测试未在本地实测（CI 使用 3.11-slim）；本机无可用本地金仓测试库，DB 集成用例需在隔离测试库上验证。
- 本机无 bash/WSL 发行版，`deploy/install.sh` 的 `bash -n` 未在本地执行。
- 当前库 `alembic_version` 已为 `m4_0034_agent_artifacts`（2026-12-24 按批准窗口完成 `m4_0033_knowledge_pipeline→m4_0034_agent_artifacts` 升级；迁移前基线快照与迁移后备份见下）；`m4_0031_builtin_roles` 不再重放/upgrade/stamp；后续任何升级须先备份+审批。
- `m4_0033_knowledge_pipeline` 经架构师只读确认可执行；审计指出迁移本体唯一阻塞（种子离线 SQL `:policy` 渲染 `CAST(NULL AS json)`；此前实现层 P0/P1 已由审计提出并在 `2f4e5cd` 修复后复评通过）已按原方案改为内联转义 SQL 字面量并离线 SQL 验证通过后，于 2026-12-23 23:53 执行（23:39:35 为停写备份/基线生成时间；审计复评 `2f4e5cd` 通过，残留 P2 非阻塞，迁移文件未改）：停写备份 `D:\Backup\yw_agent\m4_0032_pre_m4_0033_20261223_233935.dump`（3,476,408 字节，SHA-256 `d5c2ece5d3f6fd76356212b6af5e8a689de4f622553884431ddcf25864ff89e1`）；只读核验 `alembic_version=m4_0033_knowledge_pipeline`、既有 92 表行数 37,097 不变、91 表行/哈希一致、含 bytea 三表逐行逐列一致、新增 2 表/8 索引/2 唯一约束（无物理 FK）、种子 `is_default=true`/完整 canonical 策略/`parent_size=512`/run 表 0 行。2026-12-24 00:09 服务已重启加载最新应用代码（HEAD `8e167ac`），`/healthz` 200（db/llm/milvus/minio/neo4j/redis 均 ok）、Web 5173=200；真实 E2E（`TESTKPE2E-ea42e0e3`）通过：默认模板上传 + LLM 规划成功、`replan` generation=2、强制非法输出走 `FALLBACK`（`invalid_output:invalid_value:parent_size_lt_chunk_size`，文档仍 PUBLISHED）、手动上传回归、按文档查 run、对象级可见性（他人 get=404/list total=0）、PUBLISHED replan `KN-1003`；定向清理后向量 3 版本各 4→0、MinIO 3 原件移除、DB 清理前后基线计数一致（doc 6/version 6/chunk 370/chunk_term 29911/pipeline 1/run 0/job 0/audit 1879 为清理时点值）、业务数据/用户/任务/运行 `TESTKPE2E-*` 残留 0（审计日志 append-only，按设计保留 4 条 E2E 模板操作审计，不删审计）。
- `m4_0034_agent_artifacts`（Item68）已于 2026-12-24 按批准窗口执行：`alembic heads` 唯一 `m4_0034_agent_artifacts`，`down_revision=m4_0033_knowledge_pipeline`，仅新增 `agent_artifact` 表+5 索引（additive，既有表行数/Max/哈希不变）；迁移后备份 `D:\Backup\yw_agent\m4_0034_post_20261224_041708.dump`（3,588,872 字节，SHA-256 `359f75e8845bd787103a27065bd69eeb399a401d1549deb65b03d58b291e67c1`；本机无 `pg_dump`/`sys_dump`，沿用 psycopg2 等价完整逻辑备份，结构/行数/`identity` 序列恢复定义校验通过）。单轮真实 CHAT E2E 4/4 PASS（docx/pptx/xlsx/中文图表 docx，真实模型路由、非 mock），清理两遍 `ok=true`、`residual=0`，DB/MinIO 恢复迁移前基线（`audit_log` 未删；E2E 窗口 `usage_log` 13 条、临时 `sys_session`、测试产物/空桶已清理）。生产部署检查单见上方 Item68 段与 [docs/item68-agent-artifacts.md](docs/item68-agent-artifacts.md) §5；P1/P2 遗留（生产同账号弱隔离门禁、进程树/资源/取消、无过期清理等）按交付报告披露。`ITEM68_CONTRACT_SYNC_0338.md` 临时同步文件已移出仓库，其内容归入文档/交付报告。
- `m4_0032_free_query_global_policy` 已于 2026-12-23 执行并核验：备份文件 `D:\Backup\yw_agent\m4_0031_pre_m4_0032_20261223_213656.dump`（3,462,923 字节，SHA-256 `1c919971c1e8341f4f738ef116d55d6cc3b4f6fa1ec1975e402d896d4035ceb5`；Python psycopg2 等价 public 业务 schema 逻辑备份，已做结构解析、对象计数、逐表行数与 SHA-256 校验），随后 `alembic upgrade head` + 只读核验新表/种子行/既有表数据不变，并完成重启与全局开关 E2E；未做隔离恢复演练（本机无 Kingbase 客户端工具且未批准临时恢复库）。
- 发布范围、密钥治理与外部依赖降级记录见 [docs/5.0-release-notes.md](docs/5.0-release-notes.md)。
