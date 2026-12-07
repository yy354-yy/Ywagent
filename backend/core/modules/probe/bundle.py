"""探针部署包与 Ansible 模板（M4-22）。

- `build_bundle`：把 `probe/dist/ywprobe-{arch}`、安装脚本、systemd unit 与
  已填好平台地址的 `probe.yaml` 打成 tar.gz，供页面下载或 SSH 直装复用。
- `ansible_playbook` / `ansible_inventory_example`：给跳板机批量部署用的模板。
  平台不保存令牌明文，inventory 里的 `probe_token` 由批量登记结果一次性生成。

二进制缺失时明确报 `COMMON-0422 probe_binary_missing`，不生成“看起来能装、
实际没有可执行文件”的空包。
"""

from __future__ import annotations

import io
import tarfile
from dataclasses import dataclass
from pathlib import Path

from backend.shared.common.errors import ApiError

REPO_ROOT = Path(__file__).resolve().parents[4]
PROBE_DIR = REPO_ROOT / "probe"
DIST_DIR = PROBE_DIR / "dist"
PACKAGING_DIR = PROBE_DIR / "packaging"

SUPPORTED_ARCHES = ("x86_64", "aarch64")
DEFAULT_METRICS = """metrics:
  cpu_percent: { warn_pct: 85 }
  mem_percent: { warn_pct: 90 }
  disk_percent: { warn_pct: 90 }
  disk_inode_percent: { warn_pct: 85 }
  process: {}
"""


@dataclass(frozen=True)
class BundleSpec:
    arch: str
    platform_base_url: str
    environment: str = "prod"


def _normalize_arch(arch: str | None) -> str:
    value = (arch or "x86_64").strip().lower()
    if value not in SUPPORTED_ARCHES:
        raise ApiError("COMMON-0422", details={
            "field": "arch", "allowed": list(SUPPORTED_ARCHES)})
    return value


def _normalize_base_url(value: str | None) -> str:
    url = (value or "").strip().rstrip("/")
    if not url:
        raise ApiError("COMMON-0422", details={
            "field": "platform_base_url", "reason": "required"})
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ApiError("COMMON-0422", details={
            "field": "platform_base_url", "reason": "must_start_with_http"})
    return url


def binary_path(arch: str) -> Path:
    return DIST_DIR / f"ywprobe-{arch}"


def runtime_path(arch: str) -> Path:
    """便携运行时包（CPython + 离线 wheels + 源码），Windows 也能构建。"""
    return DIST_DIR / f"ywprobe-runtime-{arch}.tar.gz"


def resolve_artifact(arch: str) -> tuple[str, Path]:
    """优先原生二进制（体积小、启动快），否则用便携运行时包。"""
    arch = _normalize_arch(arch)
    native = binary_path(arch)
    if native.is_file():
        return "native", native
    runtime = runtime_path(arch)
    if runtime.is_file():
        return "runtime", runtime
    raise ApiError("COMMON-0422", details={
        "reason": "probe_binary_missing", "arch": arch,
        "expected": f"{native} 或 {runtime}",
        "hint": "Linux 构建机：bash scripts/build_probe.sh；"
                "任意机器（含 Windows）：python scripts/build_probe_runtime.py "
                f"--arch {arch}",
    })


def require_binary(arch: str) -> Path:
    """仅要求原生二进制（构建原生包时用；普通打包请用 resolve_artifact）。"""
    path = binary_path(arch)
    if not path.is_file():
        raise ApiError("COMMON-0422", details={
            "reason": "probe_binary_missing", "arch": arch,
            "expected": str(path),
            "hint": "在 Linux 构建机执行 bash scripts/build_probe.sh，"
                    "或改用 python scripts/build_probe_runtime.py 生成便携运行时包",
        })
    return path


def _probe_yaml(spec: BundleSpec) -> str:
    scheme = "http" if spec.platform_base_url.startswith("http://") else "https"
    allow_insecure = "true" if scheme == "http" else "false"
    return (
        "# 由平台部署包生成；修改后 systemctl restart ywprobe\n"
        f"platform_base_url: {spec.platform_base_url}\n"
        f"allow_insecure_http: {allow_insecure}\n"
        "collect_interval_s: 30\n"
        "heartbeat_interval_s: 30\n"
        "buffer_max_rows: 10000\n"
        "buffer_max_bytes: 524288000\n"
        "log_keywords: []\n"
        f"environment: {spec.environment or 'prod'}\n"
        f"{DEFAULT_METRICS}"
        "disk_path: /\n"
    )


def _install_script(spec: BundleSpec, mode: str) -> str:
    if mode == "runtime":
        label = "便携运行时"
        install_cmd = (
            'bash packaging/install.sh --runtime '
            f'"./ywprobe-runtime-{spec.arch}.tar.gz" --config "./probe.yaml"'
        )
    else:
        label = "原生二进制"
        install_cmd = (
            f'bash packaging/install.sh --binary "./ywprobe-{spec.arch}" '
            '--config "./probe.yaml"'
        )
    return f"""#!/usr/bin/env bash
# 平台生成的单机安装脚本（{label}）：sudo bash install-probe.sh '<一次性注册令牌>'
# 也支持 TOKEN=xxx bash install-probe.sh（Ansible 用，避免令牌出现在参数里）
set -euo pipefail
TOKEN="${{TOKEN:-${{1:-}}}}"
cd "$(dirname "$0")"

as_root() {{
    if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo "$@"; fi
}}
as_probe() {{
    if [ "$(id -u)" -eq 0 ]; then
        if command -v sudo >/dev/null 2>&1; then
            sudo -u ywprobe "$@"
        else
            runuser -u ywprobe -- "$@"
        fi
    else
        sudo -u ywprobe "$@"
    fi
}}

as_root {install_cmd}
if [ -n "$TOKEN" ]; then
    printf '%s\\n' "$TOKEN" | as_probe /usr/local/bin/ywprobe --register
else
    echo "未提供注册令牌：已完成安装，请执行 ywprobe --register 完成注册"
fi
as_root systemctl restart ywprobe
as_probe /usr/local/bin/ywprobe --check || true
"""


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    tar.addfile(info, io.BytesIO(data))


def build_bundle(spec: BundleSpec) -> bytes:
    """生成 tar.gz 部署包（内存中构建，不落临时文件）。

    自动选择制品：`probe/dist/ywprobe-{arch}` 存在则用原生二进制；
    否则用 `probe/dist/ywprobe-runtime-{arch}.tar.gz`（便携运行时）。
    """
    arch = _normalize_arch(spec.arch)
    base_url = _normalize_base_url(spec.platform_base_url)
    spec = BundleSpec(arch=arch, platform_base_url=base_url,
                      environment=(spec.environment or "prod").strip() or "prod")
    mode, artifact = resolve_artifact(arch)
    if mode == "runtime":
        artifact_note = (
            "包含便携 CPython 运行时与离线 wheels，目标机无需预装 Python；\n"
            "首次安装会在 /opt/ywprobe 下解压并离线安装依赖。\n"
        )
    else:
        artifact_note = "包含 Linux 原生可执行文件 ywprobe。\n"
    readme = (
        "YW Agent 探针部署包\n"
        "====================\n"
        f"{artifact_note}"
        "1. 解压：tar -xzf ywprobe-bundle-{arch}.tar.gz\n"
        "2. 安装并注册：sudo bash install-probe.sh '<平台一次性注册令牌>'\n"
        "3. 验收：sudo -u ywprobe /usr/local/bin/ywprobe --check\n"
        "4. 配置：/etc/ywprobe/probe.yaml；服务：systemctl status ywprobe\n"
        "\n"
        "没有令牌时只安装不注册：sudo bash install-probe.sh\n"
        "卸载：sudo bash packaging/uninstall.sh（--purge 连配置/缓冲一起删）\n"
    ).format(arch=arch)

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        _add_bytes(tar, "README.txt", readme.encode("utf-8"))
        _add_bytes(tar, "probe.yaml", _probe_yaml(spec).encode("utf-8"))
        _add_bytes(tar, "install-probe.sh",
                   _install_script(spec, mode).encode("utf-8"), 0o755)
        for rel in ("install.sh", "uninstall.sh", "ywprobe.service"):
            src = PACKAGING_DIR / rel
            if not src.is_file():
                raise ApiError("COMMON-0422", details={
                    "reason": "probe_packaging_missing", "file": str(src)})
            data = src.read_bytes()
            file_mode = 0o755 if rel.endswith(".sh") else 0o644
            _add_bytes(tar, f"packaging/{rel}", data, file_mode)
        if mode == "native":
            _add_bytes(tar, f"ywprobe-{arch}", artifact.read_bytes(), 0o755)
        else:
            tar.add(str(artifact), arcname=f"ywprobe-runtime-{arch}.tar.gz")
    return buffer.getvalue()


def bundle_filename(arch: str) -> str:
    return f"ywprobe-bundle-{_normalize_arch(arch)}.tar.gz"


def ansible_playbook(arch: str = "x86_64") -> str:
    """跳板机批量安装 playbook：inventory 里每台主机带 probe_token。"""
    arch = _normalize_arch(arch)
    return f"""---
# 平台生成：Ansible 批量安装探针
# 用法：
#   1) 先把 ywprobe-bundle-{arch}.tar.gz 放到本 playbook 同目录；
#   2) inventory.ini 每台主机写 ansible_host / probe_token；
#   3) ansible-playbook -i inventory.ini install-probe.yml
# 部署包可能是原生二进制，也可能是便携运行时（目标机无需预装 Python）；
# 统一由包内 install-probe.sh 处理，令牌通过环境变量传入、no_log 隐藏。
- name: Install YW Agent probe
  hosts: ywprobes
  become: true
  gather_facts: false
  vars:
    probe_bundle: "./ywprobe-bundle-{arch}.tar.gz"
    probe_remote_dir: "/tmp/ywprobe-bundle"
  tasks:
    - name: Copy bundle to target
      copy:
        src: "{{{{ probe_bundle }}}}"
        dest: "/tmp/ywprobe-bundle.tar.gz"
        mode: "0600"

    - name: Recreate remote dir
      file:
        path: "{{{{ probe_remote_dir }}}}"
        state: absent

    - name: Create remote dir
      file:
        path: "{{{{ probe_remote_dir }}}}"
        state: directory
        mode: "0700"

    - name: Extract bundle
      unarchive:
        src: "/tmp/ywprobe-bundle.tar.gz"
        dest: "{{{{ probe_remote_dir }}}}"
        remote_src: true

    - name: Install and register probe (idempotent)
      shell: TOKEN="{{{{ probe_token | default('') }}}}" bash ./install-probe.sh
      args:
        chdir: "{{{{ probe_remote_dir }}}}"
      no_log: true
"""


def ansible_inventory_example(arch: str = "x86_64") -> str:
    arch = _normalize_arch(arch)
    return f"""# 平台生成：Ansible inventory 示例（架构 {arch}）
# 把批量登记返回的令牌填到每台主机的 probe_token
[ywprobes]
10.0.0.11 ansible_user=root probe_token=REPLACE_ME
10.0.0.12 ansible_user=root probe_token=REPLACE_ME
"""
