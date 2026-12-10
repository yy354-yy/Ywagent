#!/usr/bin/env bash
# 离线镜像导出（M0-ENV-03，x86_64 部分；ARM 麒麟在目标架构节点执行同一脚本）。
# 用法：
#   bash docker/save_images.sh                # 导出到 dist/images/ywops-images-$(uname -m).tar
#   IMAGES="redis:6-alpine ..." bash docker/save_images.sh
# 说明：镜像必须已在当前架构上 docker pull/load 就绪；导出后随 sha256 清单一起交付。
set -euo pipefail
cd "$(dirname "$0")/.."

ARCH="$(uname -m)"
OUT_DIR="${OUT_DIR:-dist/images}"
mkdir -p "${OUT_DIR}"
TAR="${OUT_DIR}/ywops-images-${ARCH}.tar"

if ! command -v docker >/dev/null 2>&1; then
    echo "未找到 docker 命令，无法导出镜像" >&2
    exit 1
fi

# 优先从 compose 读取镜像清单（compose v2）；否则用兜底列表
if [ -z "${IMAGES:-}" ] && docker compose -f docker/docker-compose.vm.yml config --images >/dev/null 2>&1; then
    IMAGES="$(docker compose -f docker/docker-compose.vm.yml config --images | sort -u)"
fi
IMAGES="${IMAGES:-redis:6-alpine minio/minio:latest neo4j:5-community dockerproxy.net/milvusdb/milvus:v3.0.7}"

echo "arch=${ARCH}"
echo "images:"; echo "${IMAGES}" | sed 's/^/  - /'
echo "${IMAGES}" | xargs docker image inspect >/dev/null

# shellcheck disable=SC2086
docker save -o "${TAR}" ${IMAGES}
( cd "${OUT_DIR}" && sha256sum "$(basename "${TAR}")" > "$(basename "${TAR}").sha256" )
echo "exported: ${TAR}"
cat "${TAR}.sha256"
