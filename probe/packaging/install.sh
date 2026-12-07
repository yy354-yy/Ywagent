#!/usr/bin/env bash
# 探针安装（M0-PB-04 / M4-23）：非 root 运行 + systemd 托管 + ProtectSystem=strict。
# 用法（root）：
#   bash packaging/install.sh [--binary /path/to/ywprobe-x86_64] [--config /path/probe.yaml]
#   bash packaging/install.sh --runtime /path/ywprobe-runtime-x86_64.tar.gz [--config ...]
# --runtime 是「便携 CPython + 离线 wheels + 探针源码」包，目标机无需预装 Python；
# 安装后 /usr/local/bin/ywprobe 是调用该运行时的包装脚本。
# ARM 麒麟：用同一脚本 + 对应架构的二进制/运行时包；实机验收待办。
set -euo pipefail
cd "$(dirname "$0")"

BINARY="${BINARY:-../dist/ywprobe-$(uname -m)}"
RUNTIME_TAR="${RUNTIME_TAR:-}"
CONFIG_SRC="${CONFIG_SRC:-probe.example.yaml}"
PREFIX="${PREFIX:-/usr/local/bin}"
CONF_DIR="${CONF_DIR:-/etc/ywprobe}"
STATE_DIR="${STATE_DIR:-/var/lib/ywprobe}"
SERVICE="${SERVICE:-ywprobe.service}"
RUNTIME_DIR="${RUNTIME_DIR:-/opt/ywprobe}"

while [ $# -gt 0 ]; do
    case "$1" in
        --binary) BINARY="$2"; shift 2 ;;
        --runtime) RUNTIME_TAR="$2"; shift 2 ;;
        --config) CONFIG_SRC="$2"; shift 2 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "install.sh 需要 root" >&2
    exit 1
fi
if [ -z "${RUNTIME_TAR}" ] && [ ! -f "${BINARY}" ]; then
    echo "探针二进制不存在: ${BINARY}（先执行 scripts/build_probe.sh 或 scripts/build_probe_runtime.py）" >&2
    exit 1
fi
if [ -n "${RUNTIME_TAR}" ] && [ ! -f "${RUNTIME_TAR}" ]; then
    echo "探针运行时包不存在: ${RUNTIME_TAR}" >&2
    exit 1
fi

# 专用系统用户（非 root，无登录 shell）
if ! id -u ywprobe >/dev/null 2>&1; then
    useradd --system --home "${STATE_DIR}" --shell /usr/sbin/nologin ywprobe
fi

install -d -m 0755 "${CONF_DIR}"
install -d -o ywprobe -g ywprobe -m 0750 "${STATE_DIR}"
if [ ! -f "${CONF_DIR}/probe.yaml" ]; then
    install -m 0640 -o ywprobe -g ywprobe "${CONFIG_SRC}" "${CONF_DIR}/probe.yaml"
    echo "已写入样例配置 ${CONF_DIR}/probe.yaml，请替换平台地址/CA 后再启动"
else
    echo "保留既有配置 ${CONF_DIR}/probe.yaml"
    # 兼容历史安装：配置曾被 root 创建，探针用户读不到
    chown ywprobe:ywprobe "${CONF_DIR}/probe.yaml" 2>/dev/null || true
    chmod 0640 "${CONF_DIR}/probe.yaml" 2>/dev/null || true
fi

BINARY_INSTALLED=0
if [ -n "${RUNTIME_TAR}" ]; then
    echo "安装便携 Python 运行时到 ${RUNTIME_DIR} ..."
    rm -rf "${RUNTIME_DIR}/runtime" "${RUNTIME_DIR}/src" \
           "${RUNTIME_DIR}/wheels" "${RUNTIME_DIR}/site-packages"
    install -d -m 0755 "${RUNTIME_DIR}"
    tar -xzf "${RUNTIME_TAR}" -C "${RUNTIME_DIR}"
    if [ ! -x "${RUNTIME_DIR}/runtime/bin/python3" ]; then
        echo "运行时包结构不正确：缺少 runtime/bin/python3" >&2
        exit 1
    fi
    # 离线安装依赖（wheels 随包交付，不访问外网）
    "${RUNTIME_DIR}/runtime/bin/python3" -m pip install --no-cache-dir --no-index \
        --find-links "${RUNTIME_DIR}/wheels" --target "${RUNTIME_DIR}/site-packages" \
        -r "${RUNTIME_DIR}/src/requirements.txt"
    cat > "${PREFIX}/ywprobe" <<WRAPPER
#!/bin/sh
# 平台生成的包装脚本：调用 /opt/ywprobe 下的便携 CPython（M4-23）
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="${RUNTIME_DIR}/site-packages\${PYTHONPATH:+:\$PYTHONPATH}"
exec "${RUNTIME_DIR}/runtime/bin/python3" "${RUNTIME_DIR}/src/run_probe.py" "\$@"
WRAPPER
    chmod 0755 "${PREFIX}/ywprobe"
    chmod -R a+rX "${RUNTIME_DIR}/runtime" "${RUNTIME_DIR}/site-packages" "${RUNTIME_DIR}/src"
    BINARY_INSTALLED=1
fi
if [ "${BINARY_INSTALLED}" -eq 0 ]; then
    install -m 0755 "${BINARY}" "${PREFIX}/ywprobe"
fi
install -m 0644 "${SERVICE}" "/etc/systemd/system/${SERVICE}"
systemctl daemon-reload
systemctl enable "${SERVICE}"
# 关键：`enable --now` 对已在运行的旧进程不会重启，升级后仍跑旧代码
# （表现为：页面显示在线、版本是新版，但心跳不带采集快照、看不到指标）。
# 这里显式 restart，保证新装的运行时/二进制立即生效。
systemctl restart "${SERVICE}"
systemctl --no-pager --lines=0 status "${SERVICE}" >/dev/null 2>&1 || true

echo "安装完成（服务已重启，新版本立即生效）：systemctl status ywprobe"
echo "首次注册执行 ywprobe --register；验收：ywprobe --check（0=OK 1=DEGRADED 2=配置错误）"
