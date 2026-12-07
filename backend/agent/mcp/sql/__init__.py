"""sql MCP server：只读 SQL 模板执行薄封装（M2-AG-05；02 §3.4）。

白名单（02 §3.3）：datasource.sql_template。只执行管理员预置的参数化单条 SELECT
（模板校验、参数绑定、行数截断、脱敏、出站校验、超时均在 core datasource 侧），
不提供 Text2SQL / 任意 SQL。
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .._common import create_server

SERVER_NAME = "sql_mcp"


def build(**kwargs) -> MCPServer:
    """构造 sql_mcp（依赖由组合根绑定，测试可注入 registry/executor）。"""
    return create_server(SERVER_NAME, **kwargs)


__all__ = ["SERVER_NAME", "build"]
