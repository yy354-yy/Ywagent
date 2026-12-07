"""本机一条命令串起本地检查（M0-CI-03 配套，供无 CI 环境使用）。

依次执行：ruff check → pytest tests/ + probe/tests/ → lint-imports → check_contracts。
mypy 可选（--with-mypy）。任何一步失败即退出非零。

运行：python scripts/run_local_checks.py [--with-mypy]
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(name: str, cmd: list[str], allow_fail: bool = False) -> bool:
    print(f"\n===== {name}: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=ROOT, check=False)
    if proc.returncode != 0 and not allow_fail:
        print(f"[FAIL] {name} (exit={proc.returncode})")
        return False
    if allow_fail and proc.returncode != 0:
        print(f"[WARN] {name} 失败但允许（allow_failure）")
    return True


def main(argv: list[str]) -> int:
    with_mypy = "--with-mypy" in argv
    py = sys.executable
    steps: list[tuple[str, list[str], bool]] = [
        # 默认规则集（ruff>=0.4 文档口径），跨版本确定；扩展规则待基线清理后另卡开启
        ("ruff", [py, "-m", "ruff", "check", "backend", "probe", "--select", "E4,E7,E9,F"], False),
        (
            "pytest",
            [py, "-m", "pytest", "tests/", "probe/tests/", "-q"],
            False,
        ),
        ("lint-imports", [py, "-m", "importlinter.cli", "lint-imports"], False),
        ("gen_error_codes", [py, "scripts/gen_error_codes.py", "--check"], False),
        ("check_contracts", [py, "scripts/check_contracts.py"], False),
    ]
    if with_mypy:
        steps.insert(1, ("mypy", [py, "-m", "mypy", "backend"], True))

    ok = True
    for name, cmd, allow in steps:
        if not run(name, cmd, allow):
            ok = False
            break
    print("\n[run_local_checks] " + ("ALL PASSED" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
