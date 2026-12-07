#!/usr/bin/env python3
"""探针便携运行时打包（M4-23）：在 Windows / macOS / Linux 上产出 Linux 探针包。

为什么不用 PyInstaller：PyInstaller 不能交叉编译，Windows 上只能产出 .exe。
本脚本改为「便携 CPython 运行时 + 离线 wheels + 探针源码」：

    ywprobe-runtime-{arch}.tar.gz
    ├── runtime/          python-build-standalone 的 CPython 3.12（install_only_stripped）
    ├── wheels/           psutil / httpx / PyYAML 及其依赖的 manylinux wheel
    └── src/              probe/ywprobe 源码 + run_probe.py + requirements.txt

目标机执行 `install.sh --runtime` 后解压到 /opt/ywprobe，离线 pip 安装依赖，
/usr/local/bin/ywprobe 变成调用该运行时的 sh 包装脚本，目标机无需预装 Python。

用法：
    python scripts/build_probe_runtime.py --arch all
    python scripts/build_probe_runtime.py --arch aarch64 --download-python
    python scripts/build_probe_runtime.py --arch x86_64 --python-tar D:/tmp/x86_64.tar.gz

默认从系统临时目录的 ywpbs/{arch}.tar.gz 复用已下载的 CPython 包；没有且未加
--download-python 时报错并给出下载地址。产物写入 probe/dist/。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PROBE_DIR = REPO_ROOT / "probe"
SRC_PKG = PROBE_DIR / "ywprobe"
DIST_DIR = PROBE_DIR / "dist"
SUPPORTED_ARCHES = ("x86_64", "aarch64")

# python-build-standalone（阿里云镜像可用；GitHub 直连在国内经常失败）
PBS_DATE = "20260814"
PBS_VERSION = "3.12.14"
PBS_BASE = ("https://mirrors.aliyun.com/github/releases/astral-sh/"
            f"python-build-standalone/{PBS_DATE}")
PBS_FILE = ("cpython-{version}+{date}-{arch}-unknown-linux-gnu-"
            "install_only_stripped.tar.gz")

PYPI_INDEX = "https://pypi.org/simple"
REQUIREMENTS = ["psutil>=5.9", "httpx>=0.27", "PyYAML>=6.0"]
PLATFORM_TAG = {"x86_64": "manylinux2014_x86_64",
                "aarch64": "manylinux2014_aarch64"}


def log(msg: str) -> None:
    print(f"[build_probe_runtime] {msg}", flush=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _python_cache_dir() -> Path:
    return Path(tempfile.gettempdir()) / "ywpbs"


def _pbs_url(arch: str) -> str:
    name = PBS_FILE.format(version=PBS_VERSION, date=PBS_DATE, arch=arch)
    # 文件名里的 '+' 必须编码，否则部分镜像会 404
    return f"{PBS_BASE}/{urllib.parse.quote(name)}"


def _locate_python_tar(arch: str, explicit: str | None, download: bool) -> Path:
    if explicit:
        path = Path(explicit)
        if path.is_dir():
            path = path / f"{arch}.tar.gz"
        if not path.is_file():
            raise SystemExit(f"找不到 CPython 包：{path}")
        return path
    cached = _python_cache_dir() / f"{arch}.tar.gz"
    if cached.is_file():
        return cached
    if not download:
        raise SystemExit(
            f"缺少 CPython 包：{cached}\n"
            f"  手动下载：{_pbs_url(arch)}\n"
            f"  或加 --download-python 自动下载")
    cached.parent.mkdir(parents=True, exist_ok=True)
    url = _pbs_url(arch)
    log(f"下载 CPython 运行时 {arch}：{url}")
    tmp = cached.with_suffix(".part")
    with urllib.request.urlopen(url, timeout=120) as resp, tmp.open("wb") as fh:
        shutil.copyfileobj(resp, fh, length=1024 * 1024)
    tmp.replace(cached)
    log(f"下载完成：{cached}（{cached.stat().st_size / 1048576:.1f} MB）")
    return cached


def _download_wheels(arch: str, dest: Path) -> list[str]:
    """交叉下载 manylinux wheel（含传递依赖），目标机完全离线安装。"""
    cmd = [
        sys.executable, "-m", "pip", "download",
        "--dest", str(dest),
        "--only-binary=:all:",
        "--platform", PLATFORM_TAG[arch],
        "--python-version", "3.12",
        "--implementation", "cp",
        "--abi", "cp312", "--abi", "abi3", "--abi", "none",
        "--no-cache-dir",
        "-i", PYPI_INDEX,
        *REQUIREMENTS,
    ]
    log(f"下载 {arch} wheels：{' '.join(REQUIREMENTS)}")
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"pip download 失败（{arch}）：\n{proc.stdout}")
    names = sorted(p.name for p in dest.iterdir() if p.is_file())
    required = ("psutil", "httpx", "pyyaml")
    missing = [key for key in required
               if not any(n.lower().startswith(key) for n in names)]
    if missing:
        raise SystemExit(f"wheels 不完整（{arch}），缺少 {missing}：{names}")
    if not any("cp312" in n or "abi3" in n
               for n in names if n.startswith("psutil")):
        raise SystemExit(f"psutil 未取得二进制 wheel（{arch}）：{names}")
    log(f"wheels 就绪 {len(names)} 个：{', '.join(names)}")
    return names


def _add_dir(tar: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    tar.addfile(info)


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def _copy_python_members(tar: tarfile.TarFile, python_tar: Path) -> int:
    """把 CPython 包的顶层 python/ 改名为 runtime/ 流式重打包。

    Windows 无法物理解压包内的 1048 个符号链接，且 install_only 包里的
    python3 -> python3.12 必须保留为链接，因此这里逐成员复制、不落盘。
    """
    count = 0
    with tarfile.open(python_tar, "r:gz") as src:
        for member in src:
            name = member.name
            if name == "python":
                target = "runtime"
            elif name.startswith("python/"):
                target = "runtime/" + name[len("python/"):]
            else:
                continue
            info = tarfile.TarInfo(target)
            info.type = member.type
            info.mode = member.mode
            info.linkname = member.linkname
            info.mtime = int(member.mtime)
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            if member.isreg():
                info.size = member.size
                tar.addfile(info, src.extractfile(member))
            else:
                tar.addfile(info)
            count += 1
    if count == 0:
        raise SystemExit(f"CPython 包结构异常（无 python/ 顶层目录）：{python_tar}")
    return count


def _copy_src(tar: tarfile.TarFile) -> int:
    count = 0
    for path in sorted(SRC_PKG.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(SRC_PKG)
        _add_bytes(tar, f"src/ywprobe/{rel.as_posix()}", path.read_bytes())
        count += 1
    _add_bytes(tar, "src/run_probe.py", (PROBE_DIR / "run_probe.py").read_bytes())
    count += 1
    _add_bytes(tar, "src/requirements.txt",
               ("\n".join(REQUIREMENTS) + "\n").encode("utf-8"))
    return count + 1


def _copy_wheels(tar: tarfile.TarFile, wheels_dir: Path) -> int:
    count = 0
    for path in sorted(wheels_dir.iterdir()):
        if path.is_file():
            _add_bytes(tar, f"wheels/{path.name}", path.read_bytes())
            count += 1
    return count


def _validate(tar_path: Path, arch: str) -> dict:
    with tarfile.open(tar_path, "r:gz") as tar:
        members = tar.getmembers()
    by_name = {m.name: m for m in members}
    required = ["runtime/bin/python3", "runtime/bin/python3.12",
                "src/run_probe.py", "src/requirements.txt",
                "src/ywprobe/__main__.py"]
    missing = [n for n in required if n not in by_name]
    if missing:
        raise SystemExit(f"产物校验失败（{arch}），缺少成员：{missing}")
    if not by_name["runtime/bin/python3"].issym():
        raise SystemExit("runtime/bin/python3 应为符号链接（python3 -> python3.12）")
    if not by_name["runtime/bin/python3.12"].isreg():
        raise SystemExit("runtime/bin/python3.12 缺失或不是普通文件")
    wheels = [m for m in members if m.name.startswith("wheels/")]
    if not wheels:
        raise SystemExit("产物中没有 wheels/")
    return {"members": len(members), "size": tar_path.stat().st_size,
            "wheels": len(wheels)}


def build_one(arch: str, python_tar: Path, out_dir: Path) -> Path:
    tmp_root = Path(tempfile.mkdtemp(prefix=f"ywprobe-{arch}-"))
    wheels_dir = tmp_root / "wheels"
    wheels_dir.mkdir()
    try:
        _download_wheels(arch, wheels_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"ywprobe-runtime-{arch}.tar.gz"
        log(f"打包 {target} ...")
        with tarfile.open(target, "w:gz", format=tarfile.PAX_FORMAT,
                          compresslevel=6) as tar:
            _add_dir(tar, "runtime")
            n_py = _copy_python_members(tar, python_tar)
            _add_dir(tar, "wheels")
            n_wh = _copy_wheels(tar, wheels_dir)
            _add_dir(tar, "src")
            n_src = _copy_src(tar)
        stats = _validate(target, arch)
        digest = _sha256(target)
        (out_dir / f"ywprobe-runtime-{arch}.tar.gz.sha256").write_text(
            f"{digest}  ywprobe-runtime-{arch}.tar.gz\n", encoding="utf-8")
        log(f"完成 {arch}：python={n_py} wheels={n_wh} src={n_src} "
            f"members={stats['members']} "
            f"size={stats['size'] / 1048576:.1f}MB sha256={digest[:16]}...")
        return target
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 Linux 探针便携运行时包")
    parser.add_argument("--arch", default="all",
                        choices=("all",) + SUPPORTED_ARCHES)
    parser.add_argument("--python-tar", default=None,
                        help="CPython 包路径或目录（默认系统临时目录下 ywpbs/{arch}.tar.gz）")
    parser.add_argument("--out", default=str(DIST_DIR))
    parser.add_argument("--download-python", action="store_true",
                        help="缓存不存在时从阿里云镜像下载 CPython")
    args = parser.parse_args(argv)

    arches = SUPPORTED_ARCHES if args.arch == "all" else (args.arch,)
    out_dir = Path(args.out)
    built = []
    for arch in arches:
        python_tar = _locate_python_tar(arch, args.python_tar, args.download_python)
        log(f"{arch} 使用 CPython：{python_tar}")
        built.append(build_one(arch, python_tar, out_dir))
    log("产物：")
    for path in built:
        log(f"  {path}  ({path.stat().st_size / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
