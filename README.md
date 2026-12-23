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
- **数据库**：金仓 KingbaseES（兼容 PostgreSQL 协议；迁移位于 `backend/core/migrations/versions/`，当前迁移链 head 为 `m4_0032_free_query_global_policy`）。主库与 Redis 为生产必需组件：未配置 `OPS_DB_DSN` / `OPS_REDIS_URL` 时按 `degraded` 启动；已配置但连接失败时启动抛 `FatalBootstrapError` 并非零退出。
- **自主查询全局开关**：智能体自主查询默认开启（全局策略 `assistant_global_config.config_key='free_query'`，默认 `max_rows=200`、`timeout_s=10`，上限 500/30）；旧数据源 `params_json.free_query.enabled` 运行期忽略，旧 `blocked_tables` 与全局取并集、旧行数/超时仅取较小值；编辑数据源时省略 `free_query` 保留旧值，显式传 `free_query: null` 可清除旧键（其他 params 键不变）。当前业务库已于 2026-12-23 按负责人批准并完成备份后执行 `m4_0032`（`alembic_version=m4_0032_free_query_global_policy`），后续升级仍须先备份+审批。
- **外部组件**：Redis、MinIO、Neo4j、Milvus、LLM/Embedding/Rerank 模型路由按 `.env` 与页面配置接入；MinIO/Milvus/Neo4j/LLM 不可用时平台可启动并在 `/healthz` 标记 `degraded`，相关能力降级（如向量通道 `vector:milvus_unavailable`、关键词通道回落 `chunk_term`，精确通道不受影响）。

## 配置说明

1. 复制 `.env.example` 为根目录 `.env`（`.env` 已被 `.gitignore` 忽略，禁止提交）。
2. 主要配置键（只列键名，值按现场环境填写；不要在文档/仓库中写入真实密钥或口令）：
   - 数据库与中间件：`OPS_DB_DSN`、`OPS_REDIS_URL`、`OPS_MINIO_ENDPOINT` / `OPS_MINIO_ACCESS_KEY` / `OPS_MINIO_SECRET_KEY` / `OPS_MINIO_BUCKET`、`OPS_NEO4J_URI` / `OPS_NEO4J_USER` / `OPS_NEO4J_PASSWORD`、`OPS_MILVUS_URI`。
   - 安全与出站：`OPS_JWT_SECRET`、`OPS_MASTER_KEY`、`OPS_EGRESS_PRIVATE_ALLOW`、`OPS_EGRESS_INTERNAL_HOSTS`。
   - 运行模式：`OPS_ENV`（默认 `dev`；`dev/development/local/test` 为本地开发模式，`prod/staging` 等为非 dev）。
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
- **数据库初始化/迁移**：`python scripts/init_db.py --help`；迁移链查看 `python -m alembic -c alembic.ini heads`（当前应为 `m4_0032_free_query_global_policy (head)`；当前业务库已于 2026-12-23 按批准流程备份后升级至 `m4_0032_free_query_global_policy`，后续升级仍需备份+审批）。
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
- 当前库 `alembic_version` 已为 `m4_0032_free_query_global_policy`（2026-12-23 经负责人批准并完成备份后升级）；`m4_0031_builtin_roles` 不再重放/upgrade/stamp；后续任何升级须先备份+审批。
- `m4_0032_free_query_global_policy` 已于 2026-12-23 执行并核验：备份文件 `D:\Backup\yw_agent\m4_0031_pre_m4_0032_20261223_213656.dump`（3,462,923 字节，SHA-256 `1c919971c1e8341f4f738ef116d55d6cc3b4f6fa1ec1975e402d896d4035ceb5`；Python psycopg2 等价 public 业务 schema 逻辑备份，已做结构解析、对象计数、逐表行数与 SHA-256 校验），随后 `alembic upgrade head` + 只读核验新表/种子行/既有表数据不变，并完成重启与全局开关 E2E；未做隔离恢复演练（本机无 Kingbase 客户端工具且未批准临时恢复库）。
- 发布范围、密钥治理与外部依赖降级记录见 [docs/5.0-release-notes.md](docs/5.0-release-notes.md)。
