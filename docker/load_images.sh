#!/usr/bin/env bash
# 离线镜像导入（M0-ENV-03，x86_64 部分；ARM 麒麟用同一脚本导入对应架构 tar）。
# 用法：
#   bash docker/load_images.sh dist/images/ywops-images-x86_64.tar
# 校验：同目录存在 .sha256 时先校验；导入后用 compose config --images 逐项 inspect。
set -euo pipefail
cd "$(dirname "$0")/.."

TAR="${1:-dist/images/ywops-images-$(uname -m).tar}"
[ -f "${TAR}" ] || { echo "镜像包不存在: ${TAR}" >&2; exit 1; }

if ! command -v docker >/dev/null 2>&1; then
    echo "未找到 docker 命令，无法导入镜像" >&2
    exit 1
fi

if [ -f "${TAR}.sha256" ]; then
    ( cd "$(dirname "${TAR}")" && sha256sum -c "$(basename "${TAR}").sha256" )
else
    echo "WARN: 未找到 ${TAR}.sha256，跳过校验"
fi

docker load -i "${TAR}"

if docker compose -f docker/docker-compose.vm.yml config --images >/dev/null 2>&1; then
    while read -r image; do
        docker image inspect "${image}" >/dev/null || { echo "缺少镜像: ${image}" >&2; exit 1; }
    done < <(docker compose -f docker/docker-compose.vm.yml config --images | sort -u)
fi
echo "load ok: ${TAR}"
echo "下一步：docker compose -f docker/docker-compose.vm.yml up -d"
