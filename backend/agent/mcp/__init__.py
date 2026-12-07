"""MCP 工具面薄封装（02 §3.3 表中 MCP 列非空的工具）：incident / knowledge / metric / sql / topology。

每个子包提供 `build()` 构造对应 MCPServer；公共装配（白名单、run_token 身份、
错误映射）在 `_common`，调用统一走 `agent.tools.executor.ToolExecutor`。
"""

from __future__ import annotations

from ._common import SERVERS, build_registry, create_server

__all__ = ["SERVERS", "build_registry", "create_server"]
