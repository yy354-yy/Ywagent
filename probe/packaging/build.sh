#!/usr/bin/env bash
# PyInstaller --onefile 构建（03 §10.2）：x86_64 与 aarch64 各自在对应架构上执行本脚本。
# 说明：aarch64（麒麟）必须在 ARM 实机构建；x86_64 上仅在 binfmt/qemu 就绪时尝试交叉构建。
set -euo pipefail
cd "$(dirname "$0")/.."

ARCH="$(uname -m)"
OUT="dist"
mkdir -p "${OUT}"

build_onefile() {
    local target_arch="$1"
    # 入口用 launcher：直接打包 ywprobe/__main__.py 会丢失包上下文（相对导入失败）
    cat > run_probe_build.py <<'PY'
from ywprobe.__main__ import main

raise SystemExit(main())
PY
    python -m PyInstaller --onefile --name "ywprobe-${target_arch}" \
        --paths . --clean --noconfirm run_probe_build.py
    rm -f run_probe_build.py
    rm -rf build "ywprobe-${target_arch}.spec"
    mv "dist/ywprobe-${target_arch}" "${OUT}/ywprobe-${target_arch}" 2>/dev/null \
        || mv "dist/ywprobe-${target_arch}.exe" "${OUT}/ywprobe-${target_arch}.exe"
}

summarize() {
    ( cd "${OUT}" && sha256sum ywprobe* > SHA256SUMS )
    echo "== SHA256SUMS =="
    cat "${OUT}/SHA256SUMS"
}

case "${ARCH}" in
    x86_64)
        build_onefile "x86_64"
        if [ -f /proc/sys/fs/binfmt_misc/status ] \
           && command -v qemu-aarch64-static >/dev/null 2>&1 \
           && grep -q aarch64 /proc/sys/fs/binfmt_misc/status 2>/dev/null; then
            echo "binfmt/qemu-aarch64 可用，尝试 aarch64 构建"
            build_onefile "aarch64" || echo "WARN: aarch64 构建失败，请在 ARM 实机构建"
        else
            echo "SKIP: aarch64 构建需要 ARM 实机，或在 x86_64 启用 binfmt_misc + qemu-aarch64-static。"
            echo "待办（M0-PB-04）：在麒麟 aarch64 实机执行本脚本，产出 ywprobe-aarch64。"
        fi
        summarize
        ;;
    aarch64)
        build_onefile "aarch64"
        summarize
        ;;
    *)
        echo "SKIP: 当前架构 ${ARCH} 无构建分支，仅支持 x86_64 / aarch64。" >&2
        exit 1
        ;;
esac
echo "built: ${OUT}/ywprobe-*"
