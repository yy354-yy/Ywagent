"""topology MCP server：图谱有参模板查询薄封装（M2-AG-05；02 §8.4）。

白名单（02 §3.3）：graph.query。只走预置有参模板（禁任意 Cypher），强制活动
GRAPH build_id，深度按模板上限截断，授权裁剪在 core topology 侧完成。
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .._common import create_server

SERVER_NAME = "topology_mcp"


def build(**kwargs) -> MCPServer:
    """构造 topology_mcp（依赖由组合根绑定，测试可注入 registry/executor）。"""
    return create_server(SERVER_NAME, **kwargs)


__all__ = ["SERVER_NAME", "build"]
