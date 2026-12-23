"""独立沙箱子进程入口（Item68）。

由 runner 以 `python -I sandbox_worker.py <script_path>` 启动，cwd 为任务临时目录。
只依赖标准库，不 import 项目任何配置/数据库模块；模型脚本异常写 stderr 并 exit 1。
"""

from __future__ import annotations

import sys
import traceback


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write("sandbox_worker: expected script path\n")
        return 2
    script_path = sys.argv[1]
    try:
        with open(script_path, "r", encoding="utf-8") as handle:
            source = handle.read()
        code = compile(source, "main.py", "exec")
        namespace = {
            "__name__": "__main__",
            "__file__": "main.py",
            "__builtins__": __builtins__,
        }
        sys.argv = ["main.py"]
        exec(code, namespace, namespace)
        return 0
    except SystemExit as exc:
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        sys.stderr.write(f"{exc.code}\n")
        return 1
    except BaseException:  # noqa: BLE001 —— 把完整 traceback 回传 stderr 供模型重试
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
