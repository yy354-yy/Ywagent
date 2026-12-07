"""ToolRegistry + ToolExecutor 占位（02 §3）。

handler 只调 backend.shared.contracts 契约方法；身份只传 run_token，由 core 解析为 AuthContext。
失败映射：TOOL-1403 / 1404 / 1504 / 1422。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    name: str                               # "incident.search"
    version: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_permissions: tuple[str, ...]   # 如 ("tool:incident:read",)
    contract_method: str                    # 如 "IncidentContract.search_incidents"
    mcp_server: str | None                  # None = 仅进程内
    timeout_s: float
    summary_template: str                   # tool.completed 摘要，≤200 字符
    side_effect: bool = False               # 首期内置工具全部 False


ToolHandler = Callable[[dict[str, Any], str], Any]  # (args, run_token) -> result


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, tuple[ToolSpec, ToolHandler | None]] = {}

    def declare(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"工具重复登记: {spec.name}")
        self._specs[spec.name] = (spec, None)

    def bind(self, name: str, handler: ToolHandler) -> None:
        spec, _ = self._specs[name]
        self._specs[name] = (spec, handler)

    def unbound(self) -> list[str]:
        """01 §5 步骤 13 自检：存在未绑定工具则禁止上线。"""
        return sorted(n for n, (_, h) in self._specs.items() if h is None)

    def get(self, name: str) -> tuple[ToolSpec, ToolHandler | None]:
        return self._specs[name]

    def specs(self) -> list[ToolSpec]:
        """全部注册项（M2-AG-05：MCP 白名单据此按 mcp_server 过滤，不另列名单）。"""
        return [spec for spec, _ in self._specs.values()]


class ToolExecutorStub:
    async def execute(self, name: str, args: dict[str, Any], run_token: str) -> dict[str, Any]:
        raise NotImplementedError
