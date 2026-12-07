"""metric MCP server：归一口径指标查询工具薄封装（M2-AG-05）。

白名单（02 §3.3）：metric.query。归一与聚合口径实现在 core
（backend/core/modules/metric），本包只转调契约方法。
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .._common import create_server

SERVER_NAME = "metric_mcp"


def build(**kwargs) -> MCPServer:
    """构造 metric_mcp（依赖由组合根绑定，测试可注入 registry/executor）。"""
    return create_server(SERVER_NAME, **kwargs)


__all__ = ["SERVER_NAME", "build"]
