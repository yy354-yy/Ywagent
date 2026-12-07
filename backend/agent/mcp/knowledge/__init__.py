"""knowledge MCP server：混合检索工具薄封装（M2-AG-05）。

白名单（02 §3.3）：knowledge.search。检索管道与知识集授权在 core 侧
（backend/core/modules/assistant/KnowledgeToolPort），本包不做任何裁剪逻辑。
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .._common import create_server

SERVER_NAME = "knowledge_mcp"


def build(**kwargs) -> MCPServer:
    """构造 knowledge_mcp（依赖由组合根绑定，测试可注入 registry/executor）。"""
    return create_server(SERVER_NAME, **kwargs)


__all__ = ["SERVER_NAME", "build"]
