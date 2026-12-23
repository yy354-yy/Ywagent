#!/usr/bin/env bash
# =============================================================================
# Ywagent 2.0 一键部署脚本（Linux 源码部署）
#
#   sudo bash deploy/install.sh --with-deps --with-db
#   sudo bash deploy/install.sh --dir /opt/ywops --db-dsn 'kingbase+psycopg2://...'
#
# 做的事：检查环境 → 建运行用户/目录 → 拷贝源码 → 生成 .env（随机密钥）
#        → venv + pip → 可选起依赖组件 → init_db（迁移/建桶/管理员）
#        → 安装 systemd 与 nginx → 构建前端 → 健康检查
#
# 幂等：重复执行安全；已存在的 .env 默认保留（--force-env 才重写）。
# 回滚：见脚本结尾输出。
# 本脚本不开启 TLS；内网 HTTP 直接用，公网请在 nginx 上另配证书。
# =============================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

# ---- 默认参数 ---------------------------------------------------------------
APP_DIR="/opt/ywops"
RUN_USER="ywops"
HTTP_PORT="80"
SERVER_NAME="_"
PYTHON_BIN=""
ADMIN_USER="admin"
ADMIN_PASSWORD=""
WITH_DEPS=0
WITH_DB=0
WITH_GRAPH=0
CREATE_DB=0
SKIP_FRONTEND=0
SKIP_NGINX=0
SKIP_SYSTEMD=0
FORCE_ENV=0
DRY_RUN=0
NON_INTERACTIVE=0
PIP_INDEX=""

DB_DSN=""
REDIS_URL=""
MINIO_ENDPOINT=""
MINIO_ACCESS_KEY=""
MINIO_SECRET_KEY=""
NEO4J_URI=""
NEO4J_PASSWORD=""
MILVUS_URI=""
EGRESS_ALLOW='{"DATASOURCE":["192.168.0.0/16","10.0.0.0/8","127.0.0.1/32","::1/128"],"model":["192.168.0.0/16","10.0.0.0/8"],"NOTIFY":["192.168.0.0/16","10.0.0.0/8"]}'
# 平台内部组件主机【拒绝清单】（不是放行清单）：命中即拒绝所有出站连接。
# 默认留空——现场常见「系统库与业务库同实例、不同库」，且平台可能与本机数据库同机；
# 拦住平台主库本体靠后端 DSN 实例级校验（同一实例+同一库才拒，不同库放行）。
EGRESS_INTERNAL_HOSTS=""

PG_PASSWORD=""

# ---- 输出 -------------------------------------------------------------------
log()  { printf '\033[36m[ywops]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[WARN ]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31m[FAIL ]\033[0m %s\n' "$*" >&2; exit 1; }

trap 'rc=$?; printf "\033[31m[FAIL ]\033[0m 部署中止：第 %s 行，退出码 %s\n" "${LINENO}" "${rc}" >&2' ERR

run() {
  if [ "${DRY_RUN}" = "1" ]; then
    printf '[dry-run] %s\n' "$*"
    return 0
  fi
  "$@"
}

usage() {
  cat <<'EOF'
用法：sudo bash deploy/install.sh [选项]

目录与身份
  --dir PATH              部署目录（默认 /opt/ywops）
  --user NAME             systemd 运行用户（默认 ywops）
  --port N                nginx 监听端口（默认 80）
  --server-name NAME      nginx server_name（默认 _）
  --python PATH           指定 python3.11+ 解释器（默认自动探测）

组件
  --with-deps             用 docker compose 起 Redis/MinIO/Milvus（Neo4j 默认不启动）
  --with-graph            同时起 Neo4j（可选组件；不启动也可用，稍后可在页面配置连接）
  --with-db               额外起 PostgreSQL 16（compose profile=db，端口 15432）
  --create-db             目标库不存在时自动 CREATE DATABASE（PG/金仓，需建库权限；--with-db 默认开启）
  --db-dsn DSN            业务库 DSN（不填则交互询问）
  --redis-url URL         Redis（默认 redis://127.0.0.1:16379/0）
  --minio-endpoint URL    MinIO（默认 http://127.0.0.1:19000）
  --minio-access-key K    MinIO Access Key（默认 ywops）
  --minio-secret-key K    MinIO Secret Key（默认 ywops-minio-2026）
  --neo4j-uri URI         可选，如 bolt://127.0.0.1:17687（不填则留空，页面里再配）
  --neo4j-password P      可选，与 --neo4j-uri 配套
  --milvus-uri URI        默认 http://127.0.0.1:19530
  --egress-allow JSON     出站白名单（默认放行 10/8、192.168/16 与回环）
  --egress-internal-hosts H
                          平台内部组件主机【拒绝清单】，逗号分隔（默认空）

管理员与安装范围
  --admin-username NAME   默认 admin
  --admin-password PW     不填则随机生成并打印一次
  --skip-frontend         不构建前端（只部署后端）
  --skip-nginx            不安装 nginx 配置
  --skip-systemd          不安装 systemd 单元（手工启动 API/Worker）
  --pip-index URL         pip 镜像源（内网离线时可不填）
  --force-env             覆盖已有 .env（旧文件自动备份）
  --non-interactive       不交互，缺必填项直接失败
  --dry-run               只打印将执行的步骤，不落盘
  -h, --help              显示本帮助
EOF
}

# ---- 参数解析 ---------------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --dir)                  APP_DIR="${2:?}"; shift 2 ;;
    --user)                 RUN_USER="${2:?}"; shift 2 ;;
    --port)                 HTTP_PORT="${2:?}"; shift 2 ;;
    --server-name)          SERVER_NAME="${2:?}"; shift 2 ;;
    --python)               PYTHON_BIN="${2:?}"; shift 2 ;;
    --with-deps)            WITH_DEPS=1; shift ;;
    --with-graph)           WITH_GRAPH=1; WITH_DEPS=1; shift ;;
    --with-db)              WITH_DB=1; WITH_DEPS=1; CREATE_DB=1; shift ;;
    --create-db)            CREATE_DB=1; shift ;;
    --db-dsn)               DB_DSN="${2:?}"; shift 2 ;;
    --redis-url)            REDIS_URL="${2:?}"; shift 2 ;;
    --minio-endpoint)       MINIO_ENDPOINT="${2:?}"; shift 2 ;;
    --minio-access-key)     MINIO_ACCESS_KEY="${2:?}"; shift 2 ;;
    --minio-secret-key)     MINIO_SECRET_KEY="${2:?}"; shift 2 ;;
    --neo4j-uri)            NEO4J_URI="${2:?}"; shift 2 ;;
    --neo4j-password)       NEO4J_PASSWORD="${2:?}"; shift 2 ;;
    --milvus-uri)           MILVUS_URI="${2:?}"; shift 2 ;;
    --egress-allow)         EGRESS_ALLOW="${2:?}"; shift 2 ;;
    --egress-internal-hosts) EGRESS_INTERNAL_HOSTS="${2:?}"; shift 2 ;;
    --admin-username)       ADMIN_USER="${2:?}"; shift 2 ;;
    --admin-password)       ADMIN_PASSWORD="${2:?}"; shift 2 ;;
    --pip-index)            PIP_INDEX="${2:?}"; shift 2 ;;
    --skip-frontend)        SKIP_FRONTEND=1; shift ;;
    --skip-nginx)           SKIP_NGINX=1; shift ;;
    --skip-systemd)         SKIP_SYSTEMD=1; shift ;;
    --force-env)            FORCE_ENV=1; shift ;;
    --non-interactive)      NON_INTERACTIVE=1; shift ;;
    --dry-run)              DRY_RUN=1; shift ;;
    -h|--help)              usage; exit 0 ;;
    *)                      die "未知参数：$1（-h 查看帮助）" ;;
  esac
done

# ---- 基础工具 ---------------------------------------------------------------
under_home() {
  case "$1" in
    /home/*|/root/*) return 0 ;;
    *) return 1 ;;
  esac
}

resolve_python() {
  local candidate
  for candidate in "${PYTHON_BIN:-}" python3.13 python3.12 python3.11 python3; do
    [ -n "${candidate}" ] || continue
    if command -v "${candidate}" >/dev/null 2>&1 \
       && "${candidate}" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 11) else 1)' 2>/dev/null; then
      PYTHON_BIN="$(command -v "${candidate}")"
      return 0
    fi
  done
  return 1
}

gen_secret() {
  "${PYTHON_BIN}" -c 'import secrets; print(secrets.token_urlsafe(48))'
}

ask() { # ask <变量名> <提示> <默认值>
  local __var="$1" __prompt="$2" __default="${3:-}" __answer=""
  if [ "${NON_INTERACTIVE}" = "1" ] || [ ! -t 0 ]; then
    printf -v "${__var}" '%s' "${__default}"
    return 0
  fi
  if [ -n "${__default}" ]; then
    read -r -p "${__prompt} [${__default}]: " __answer || true
  else
    read -r -p "${__prompt}: " __answer || true
  fi
  [ -n "${__answer}" ] || __answer="${__default}"
  printf -v "${__var}" '%s' "${__answer}"
}

# ---- 1. 前置检查 ------------------------------------------------------------
preflight() {
  log "1/9 前置检查"
  if [ "$(id -u)" -ne 0 ] && [ "${DRY_RUN}" != "1" ]; then
    die "请用 root 执行（sudo bash deploy/install.sh ...）"
  fi
  command -v tar >/dev/null 2>&1 || die "缺少 tar"
  if ! resolve_python; then
    die "未找到 Python 3.11+；安装后重试（Debian/Ubuntu: apt install python3 python3-venv）"
  fi
  log "python: ${PYTHON_BIN}"
  "${PYTHON_BIN}" -c 'import venv' 2>/dev/null || die "缺少 venv 模块（apt install python3-venv）"
  if [ "${SKIP_FRONTEND}" != "1" ]; then
    command -v node >/dev/null 2>&1 || die "未安装 Node.js 18+；或用 --skip-frontend 只部署后端"
    command -v npm  >/dev/null 2>&1 || die "未安装 npm；或用 --skip-frontend"
    local major
    major="$(node -p 'process.versions.node.split(".")[0]')"
    [ "${major}" -ge 18 ] || die "Node.js 版本过低（当前 ${major}），需要 >= 18"
  fi
}

# ---- 2. 目录与用户 ----------------------------------------------------------
ensure_layout() {
  log "2/9 目录与运行用户：${APP_DIR} / ${RUN_USER}"
  run mkdir -p "${APP_DIR}" "${APP_DIR}/logs"
  if ! id -u "${RUN_USER}" >/dev/null 2>&1; then
    if command -v useradd >/dev/null 2>&1; then
      run useradd --system --home-dir "${APP_DIR}" --shell /sbin/nologin "${RUN_USER}"
    else
      warn "没有 useradd，跳过创建用户 ${RUN_USER}"
    fi
  fi
}

# ---- 3. 源码 ----------------------------------------------------------------
copy_source() {
  log "3/9 同步源码到 ${APP_DIR}"
  if [ -d "${APP_DIR}" ] && [ "$(cd "${SRC_DIR}" && pwd -P)" = "$(cd "${APP_DIR}" && pwd -P)" ]; then
    log "部署目录即源码目录，跳过拷贝"
    return 0
  fi
  if [ "${DRY_RUN}" = "1" ]; then
    printf '[dry-run] tar 拷贝 %s -> %s（排除 .git/node_modules/dist/logs）\n' "${SRC_DIR}" "${APP_DIR}"
    return 0
  fi
  tar -C "${SRC_DIR}" -cf - \
    --exclude='./.git' \
    --exclude='./.github-docs-publish' \
    --exclude='./.venv' \
    --exclude='./.env' \
    --exclude='./.env.bak.*' \
    --exclude='./node_modules' \
    --exclude='./frontend/node_modules' \
    --exclude='./frontend/dist' \
    --exclude='./_backup_v13' \
    --exclude='./_v14' \
    --exclude='./.pytest_cache' \
    --exclude='./.ruff_cache' \
    --exclude='__pycache__' \
    --exclude='*.log' \
    . | tar -C "${APP_DIR}" -xf -
}

# ---- 4. 依赖组件 ------------------------------------------------------------
start_deps() {
  if [ "${WITH_DEPS}" != "1" ]; then
    log "4/9 跳过依赖组件启动（--with-deps 可自动拉起 Redis/MinIO/Milvus；图库可选，加 --with-graph）"
    return 0
  fi
  log "4/9 启动依赖组件（docker compose）"
  command -v docker >/dev/null 2>&1 || die "未安装 docker；去掉 --with-deps 或先安装 Docker + compose v2"
  docker compose version >/dev/null 2>&1 || die "缺少 docker compose v2 插件"

  local compose_file="${APP_DIR}/docker/docker-compose.vm.yml"
  [ -f "${compose_file}" ] || die "找不到 ${compose_file}"

  local profile_args=""
  if [ "${WITH_DB}" = "1" ]; then
    profile_args="${profile_args} --profile db"
  fi
  if [ "${WITH_GRAPH}" = "1" ]; then
    profile_args="${profile_args} --profile graph"
    if [ -n "${NEO4J_PASSWORD}" ]; then
      export YWOPS_NEO4J_PASSWORD="${NEO4J_PASSWORD}"
    fi
  fi

  if [ "${WITH_DB}" = "1" ]; then
    local pwfile="${APP_DIR}/.pg-password"
    if [ -f "${pwfile}" ]; then
      PG_PASSWORD="$(cat "${pwfile}")"
    else
      PG_PASSWORD="$(gen_secret)"
      if [ "${DRY_RUN}" != "1" ]; then
        local old_umask
        old_umask="$(umask)"
        umask 077
        printf '%s' "${PG_PASSWORD}" > "${pwfile}"
        umask "${old_umask}"
        chmod 600 "${pwfile}"
      fi
    fi
    # shellcheck disable=SC2086 —— profile_args 只含固定的 --profile 参数
    YWOPS_PG_PASSWORD="${PG_PASSWORD}" run docker compose -f "${compose_file}" ${profile_args} up -d
    [ -n "${DB_DSN}" ] || DB_DSN="postgresql+psycopg2://ywops:${PG_PASSWORD}@127.0.0.1:15432/yw_agent"
    log "PostgreSQL 已请求启动；业务库连接串使用 127.0.0.1:15432"
  else
    # shellcheck disable=SC2086 —— profile_args 只含固定的 --profile 参数
    run docker compose -f "${compose_file}" ${profile_args} up -d
  fi
  if [ "${WITH_GRAPH}" != "1" ]; then
    log "Neo4j 未启动（可选组件）；需要时加 --with-graph，或部署后在页面「数据源管理 → 图数据库」配置"
  fi
}

# ---- 5. .env ----------------------------------------------------------------
write_env() {
  log "5/9 生成 ${APP_DIR}/.env"
  if [ -f "${APP_DIR}/.env" ] && [ "${FORCE_ENV}" != "1" ]; then
    log "已存在 .env，保留原文件（--force-env 可覆盖）"
    return 0
  fi

  [ -n "${DB_DSN}" ] || die "缺少业务库 DSN：用 --db-dsn 传入，或 --with-db 自动起 PostgreSQL"
  [ -n "${REDIS_URL}" ]        || REDIS_URL="redis://127.0.0.1:16379/0"
  [ -n "${MINIO_ENDPOINT}" ]   || MINIO_ENDPOINT="http://127.0.0.1:19000"
  [ -n "${MINIO_ACCESS_KEY}" ] || MINIO_ACCESS_KEY="ywops"
  [ -n "${MINIO_SECRET_KEY}" ] || MINIO_SECRET_KEY="ywops-minio-2026"
  # 图数据库可选：不填就写注释行，避免把「未部署」误当成启动依赖。
  # 只有显式 --with-graph 时，才默认指向本机 compose 起的 Neo4j。
  if [ "${WITH_GRAPH}" = "1" ] && [ -z "${NEO4J_URI}" ]; then
    NEO4J_URI="bolt://127.0.0.1:17687"
    [ -n "${NEO4J_PASSWORD}" ] || NEO4J_PASSWORD="ywops-neo4j-2026"
  fi
  [ -n "${MILVUS_URI}" ]       || MILVUS_URI="http://127.0.0.1:19530"

  local neo4j_env=""
  if [ -n "${NEO4J_URI}" ]; then
    neo4j_env="OPS_NEO4J_URI=${NEO4J_URI}
OPS_NEO4J_USER=neo4j
OPS_NEO4J_PASSWORD=${NEO4J_PASSWORD}"
  else
    neo4j_env="# 图数据库可选：未配置。部署后在页面「数据源管理 → 图数据库」新增连接即可启用图谱能力。
# OPS_NEO4J_URI=bolt://127.0.0.1:17687
# OPS_NEO4J_USER=neo4j
# OPS_NEO4J_PASSWORD=change-me"
  fi

  local jwt_secret master_key
  jwt_secret="$(gen_secret)"
  master_key="$(gen_secret)"

  if [ "${DRY_RUN}" = "1" ]; then
    printf '[dry-run] 写入 .env（OPS_ENV=prod；OPS_JWT_SECRET/OPS_MASTER_KEY 随机生成）\n'
    return 0
  fi

  if [ -f "${APP_DIR}/.env" ]; then
    cp -a "${APP_DIR}/.env" "${APP_DIR}/.env.bak.$(date +%Y%m%d%H%M%S)"
    warn "已备份旧 .env"
  fi

  local old_umask
  old_umask="$(umask)"
  umask 077
  cat > "${APP_DIR}/.env" <<EOF
# 由 deploy/install.sh 生成于 $(date '+%Y-%m-%d %H:%M:%S')
# 修改后需重启 ywops-api / ywops-worker；OPS_MASTER_KEY 变更会使已存密文无法解密。
# 部署模式：生产安装默认非 dev（禁止开发默认密钥）；本地开发不设或设 dev。
OPS_ENV=prod
OPS_DB_DSN=${DB_DSN}
OPS_REDIS_URL=${REDIS_URL}
OPS_MINIO_ENDPOINT=${MINIO_ENDPOINT}
OPS_MINIO_ACCESS_KEY=${MINIO_ACCESS_KEY}
OPS_MINIO_SECRET_KEY=${MINIO_SECRET_KEY}
OPS_MINIO_BUCKET=ops-artifacts
${neo4j_env}
OPS_MILVUS_URI=${MILVUS_URI}
OPS_JWT_SECRET=${jwt_secret}
OPS_MASTER_KEY=${master_key}
OPS_EGRESS_PRIVATE_ALLOW=${EGRESS_ALLOW}
OPS_EGRESS_INTERNAL_HOSTS=${EGRESS_INTERNAL_HOSTS}
OPS_LOG_LEVEL=INFO
EOF
  umask "${old_umask}"
  chmod 600 "${APP_DIR}/.env"
  log "已写入 .env（OPS_ENV=prod；JWT/MASTER_KEY 为随机值；未打印）"
}

# ---- 6. 后端依赖 ------------------------------------------------------------
install_backend() {
  log "6/9 安装后端依赖"
  local venv="${APP_DIR}/.venv"
  if [ ! -x "${venv}/bin/python" ]; then
    run "${PYTHON_BIN}" -m venv "${venv}"
  fi
  if [ -n "${PIP_INDEX}" ]; then
    run "${venv}/bin/python" -m pip install --index-url "${PIP_INDEX}" --upgrade pip setuptools wheel
    run "${venv}/bin/python" -m pip install --index-url "${PIP_INDEX}" -e "${APP_DIR}"
  else
    run "${venv}/bin/python" -m pip install --upgrade pip setuptools wheel
    run "${venv}/bin/python" -m pip install -e "${APP_DIR}"
  fi
}

# ---- 7. 数据库初始化 --------------------------------------------------------
init_database() {
  log "7/9 数据库初始化（迁移 / 建桶 / 管理员）"
  local args=(
    "${APP_DIR}/scripts/init_db.py"
    --env-file "${APP_DIR}/.env"
    --wait-db 120
    --admin-username "${ADMIN_USER}"
  )
  if [ "${CREATE_DB}" = "1" ]; then
    args+=(--create-db)
  fi
  if [ -n "${ADMIN_PASSWORD}" ]; then
    args+=(--admin-password "${ADMIN_PASSWORD}")
  fi
  if [ "${DRY_RUN}" = "1" ]; then
    local printable=() part
    for part in "${args[@]}"; do
      if [ -n "${ADMIN_PASSWORD}" ] && [ "${part}" = "${ADMIN_PASSWORD}" ]; then
        printable+=("******")
      else
        printable+=("${part}")
      fi
    done
    printf '[dry-run] %s/.venv/bin/python %s\n' "${APP_DIR}" "${printable[*]}"
    return 0
  fi
  "${APP_DIR}/.venv/bin/python" "${args[@]}"
}

# ---- 8. systemd -------------------------------------------------------------
install_services() {
  if [ "${SKIP_SYSTEMD}" = "1" ]; then
    log "8/9 跳过 systemd（--skip-systemd）"
    return 0
  fi
  log "8/9 安装 systemd 单元"
  command -v systemctl >/dev/null 2>&1 || { warn "没有 systemctl，跳过"; return 0; }

  local unit_src unit_dest
  for unit_src in ywops-api.service ywops-worker.service ywops-beat.service; do
    unit_dest="/etc/systemd/system/${unit_src}"
    if [ "${DRY_RUN}" = "1" ]; then
      printf '[dry-run] render %s -> %s\n' "${APP_DIR}/deploy/${unit_src}" "${unit_dest}"
      continue
    fi
    sed -e "s#/opt/ywops#${APP_DIR}#g" \
        -e "s#^User=.*#User=${RUN_USER}#" \
        -e "s#^Group=.*#Group=${RUN_USER}#" \
        "${APP_DIR}/deploy/${unit_src}" > "${unit_dest}"
    if under_home "${APP_DIR}"; then
      sed -i -e 's#^ProtectHome=.*#ProtectHome=false#' "${unit_dest}"
    fi
  done

  if [ "${DRY_RUN}" != "1" ]; then
    chown -R "${RUN_USER}:${RUN_USER}" "${APP_DIR}/logs" 2>/dev/null || true
    chmod -R a+rX "${APP_DIR}"
    # 上面的 a+rX 会放开所有文件；密钥类文件重新收紧
    if [ -f "${APP_DIR}/.env" ]; then chmod 600 "${APP_DIR}/.env"; fi
    if [ -f "${APP_DIR}/.pg-password" ]; then chmod 600 "${APP_DIR}/.pg-password"; fi
    systemctl daemon-reload
    systemctl enable ywops-api ywops-worker ywops-beat >/dev/null
    systemctl restart ywops-api ywops-worker ywops-beat
  fi
}

# ---- 9. 前端 + nginx --------------------------------------------------------
build_frontend() {
  if [ "${SKIP_FRONTEND}" = "1" ]; then
    log "9/9 跳过前端构建（--skip-frontend）"
    return 0
  fi
  log "9/9 构建前端 dist"
  if [ -f "${APP_DIR}/frontend/package-lock.json" ]; then
    run npm --prefix "${APP_DIR}/frontend" ci
  else
    run npm --prefix "${APP_DIR}/frontend" install
  fi
  run npm --prefix "${APP_DIR}/frontend" run build
}

install_nginx() {
  if [ "${SKIP_NGINX}" = "1" ]; then
    log "跳过 nginx（--skip-nginx）"
    return 0
  fi
  log "安装 nginx 配置"
  if ! command -v nginx >/dev/null 2>&1; then
    warn "未安装 nginx，跳过；安装后把 deploy/nginx-ywops.conf 放到 /etc/nginx/conf.d/ 即可"
    return 0
  fi
  local conf="/etc/nginx/conf.d/ywops.conf"
  if [ "${DRY_RUN}" = "1" ]; then
    printf '[dry-run] render nginx -> %s（listen %s, root %s/frontend/dist）\n' \
      "${conf}" "${HTTP_PORT}" "${APP_DIR}"
    return 0
  fi
  sed -e "s#/opt/ywops#${APP_DIR}#g" \
      -e "s#listen 80;#listen ${HTTP_PORT};#" \
      -e "s#server_name _;#server_name ${SERVER_NAME};#" \
      "${APP_DIR}/deploy/nginx-ywops.conf" > "${conf}"
  if nginx -t; then
    systemctl reload nginx 2>/dev/null || nginx -s reload
  else
    die "nginx 配置校验失败：${conf}"
  fi
}

health_check() {
  log "健康检查 http://127.0.0.1:8000/healthz"
  if [ "${DRY_RUN}" = "1" ]; then
    printf '[dry-run] 轮询 /healthz 最多 60s\n'
    return 0
  fi
  local i
  for i in {1..30}; do
    if "${APP_DIR}/.venv/bin/python" - <<'PY' >/dev/null 2>&1
import urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=3) as resp:
    raise SystemExit(0 if resp.status == 200 else 1)
PY
    then
      log "/healthz 200，API 已就绪"
      return 0
    fi
    sleep 2
  done
  warn "/healthz 60s 内未返回 200；查看 ${APP_DIR}/logs/api.log"
  warn "常见原因：OPS_DB_DSN 不可达、数据库未迁移、8000 端口被占用"
}

print_summary() {
  cat <<EOF

================ Ywagent 部署完成 ================
访问：      http://<本机IP>:${HTTP_PORT}/        （内网 HTTP；公网请自行加 TLS）
管理员：    ${ADMIN_USER}（口令见上方输出；未打印则为传入值）
配置：      ${APP_DIR}/.env
日志：      ${APP_DIR}/logs/{api,worker,beat}.log
服务：      systemctl status ywops-api ywops-worker ywops-beat
自检：      ${APP_DIR}/.venv/bin/python -m alembic current
重启：      systemctl restart ywops-api ywops-worker ywops-beat

回滚：
  1) 数据库与 MinIO 先备份；
  2) git -C ${APP_DIR} checkout <上一个 tag> && ${APP_DIR}/.venv/bin/python -m pip install -e ${APP_DIR}；
  3) systemctl restart ywops-api ywops-worker ywops-beat；
  4) 仅在新迁移明确不兼容时才 alembic downgrade <revision>（必须先备份）。
卸载：systemctl disable --now ywops-api ywops-worker ywops-beat &&
      rm -f /etc/systemd/system/ywops-{api,worker,beat}.service /etc/nginx/conf.d/ywops.conf &&
      systemctl daemon-reload && systemctl reload nginx（${APP_DIR} 与数据库按需保留）
==================================================
EOF
}

# ---- 主流程 -----------------------------------------------------------------
main() {
  case "${APP_DIR}" in
    /) die "拒绝把 / 作为部署目录" ;;
    /usr|/usr/local|/etc|/home|/root|/var|/opt) die "拒绝把系统目录 ${APP_DIR} 直接作为部署目录" ;;
    /*) ;;
    *) die "--dir 需要绝对路径（当前：${APP_DIR}）" ;;
  esac

  preflight
  ensure_layout
  copy_source
  start_deps

  local env_exists=0
  if [ -f "${APP_DIR}/.env" ] && [ "${FORCE_ENV}" != "1" ]; then
    env_exists=1
    log "检测到已有 .env，沿用现有配置（不重新询问连接参数）"
  fi

  if [ "${env_exists}" = "0" ]; then
    # 交互补全（非交互时缺项直接失败）
    if [ -z "${DB_DSN}" ] && [ "${WITH_DB}" != "1" ]; then
      if [ "${DRY_RUN}" = "1" ]; then
        DB_DSN="<dry-run>"
      else
        ask DB_DSN "业务库 DSN（kingbase+psycopg2:// 或 postgresql+psycopg2://）" ""
      fi
    fi
    [ -n "${DB_DSN}" ] || die "缺少 --db-dsn（或加 --with-db 自动起 PostgreSQL）"
    if [ "${NON_INTERACTIVE}" != "1" ] && [ -t 0 ] && [ "${WITH_DEPS}" != "1" ]; then
      ask REDIS_URL "Redis 地址" "redis://127.0.0.1:16379/0"
      ask MINIO_ENDPOINT "MinIO 地址" "http://127.0.0.1:19000"
      ask MINIO_ACCESS_KEY "MinIO Access Key" "ywops"
      ask MINIO_SECRET_KEY "MinIO Secret Key" "ywops-minio-2026"
      # 图数据库是可选组件，不在这里强制询问；需要时用 --neo4j-uri/--neo4j-password，
      # 或部署后在页面「数据源管理 → 图数据库」登记连接。
      ask MILVUS_URI "Milvus 地址" "http://127.0.0.1:19530"
    fi
  fi

  write_env
  install_backend
  init_database
  install_services
  build_frontend
  install_nginx
  health_check
  print_summary
}

main "$@"
