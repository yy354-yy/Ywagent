"""MCP server 进程入口（M2-AG-05；组合根层）。

装配只能在 bootstrap 完成（agent 王国不得 import core，AGENTS.md §2）：
先 `bind_security()`（run_token → AuthContext）+ `_bind_agent_contracts()`
（incident/metric/rule/topology/datasource/knowledge 契约实现），再把启动交给
`backend/agent/mcp` 的薄封装。

    python -m backend.bootstrap.mcp incident
    python -m backend.bootstrap.mcp topology
    MCP_TRANSPORT=streamable-http python -m backend.bootstrap.mcp sql

传输方式由 `MCP_TRANSPORT`（stdio|sse|streamable-http，默认 stdio）决定。
回滚：停掉对应 server 进程即可——进程内工具调用与注册表不受影响。
"""

from __future__ import annotations

import os
import sys

from backend.agent.mcp import SERVERS
from backend.agent.mcp._common import create_server


def serve(server_name: str) -> None:
    """绑定契约实现后按 MCP_TRANSPORT 启动 server。"""
    from backend.bootstrap import composition

    composition.bind_security()
    composition._bind_agent_contracts()
    create_server(server_name).run(transport=os.environ.get("MCP_TRANSPORT", "stdio"))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    key = (argv[0] if argv else os.environ.get("MCP_SERVER", "")).strip().lower()
    name = SERVERS.get(key, key if key.endswith("_mcp") else "")
    if name not in SERVERS.values():
        print("用法: python -m backend.bootstrap.mcp <" + "|".join(SERVERS) + ">", file=sys.stderr)
        return 2
    serve(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
