#!/usr/bin/env bash
# 探针卸载（M0-PB-04）。默认保留配置与缓冲；--purge 同时删除 /etc/ywprobe 与 /var/lib/ywprobe。
set -euo pipefail

PREFIX="${PREFIX:-/usr/local/bin}"
CONF_DIR="${CONF_DIR:-/etc/ywprobe}"
STATE_DIR="${STATE_DIR:-/var/lib/ywprobe}"
RUNTIME_DIR="${RUNTIME_DIR:-/opt/ywprobe}"
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1

if [ "$(id -u)" -ne 0 ]; then
    echo "uninstall.sh 需要 root" >&2
    exit 1
fi

systemctl disable --now ywprobe 2>/dev/null || true
rm -f /etc/systemd/system/ywprobe.service
systemctl daemon-reload
rm -f "${PREFIX}/ywprobe"

if [ "${PURGE}" -eq 1 ]; then
    rm -rf "${CONF_DIR}" "${STATE_DIR}" "${RUNTIME_DIR}"   # 仅在显式 --purge 时删除数据目录
    id -u ywprobe >/dev/null 2>&1 && userdel ywprobe || true
    echo "已卸载并清除配置/缓冲/运行时"
else
    echo "已卸载，保留 ${CONF_DIR}、${STATE_DIR} 与 ${RUNTIME_DIR}（--purge 可清除）"
fi
