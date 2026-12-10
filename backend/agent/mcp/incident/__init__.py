"""incident MCP server：事件/证据只读工具薄封装（M2-AG-05）。

白名单（02 §3.3，M4-55 已移除 ticket.search）：incident.search、incident.get、evidence.get。
逻辑唯一实现在 core（backend/core/modules/incident + evidence），本包只转调
shared/contracts 契约方法；系统流程（告警接收、处置动作）不进 MCP（01 §2.1 王国规则 3）。
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .._common import create_server

SERVER_NAME = "incident_mcp"


def build(**kwargs) -> MCPServer:
    """构造 incident_mcp（依赖由组合根绑定，测试可注入 registry/executor）。"""
    return create_server(SERVER_NAME, **kwargs)


__all__ = ["SERVER_NAME", "build"]
