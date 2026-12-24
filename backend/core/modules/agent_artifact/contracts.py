"""ArtifactContract 适配器（Item68；bootstrap 绑定为 contract_impl("artifact")）。

身份解析只走 shared.contracts.resolve_auth_context(run_token) → user_id；
agent 王国不 import core，核心逻辑全部在 AgentArtifactService。
"""

from __future__ import annotations

from typing import Any

from backend.shared import contracts as contracts_mod

from .service import AgentArtifactService


class ArtifactContractAdapter:
    def __init__(self, service: AgentArtifactService | None = None) -> None:
        self._service = service

    def _svc(self) -> AgentArtifactService:
        if self._service is None:
            self._service = AgentArtifactService()
        return self._service

    def python_generate(
        self, args: dict[str, Any], run_token: str, run_id: int | None = None,
    ) -> dict[str, Any]:
        ctx = contracts_mod.resolve_auth_context(run_token)
        return self._svc().generate_python(
            args, user_id=int(ctx.user_id), run_id=run_id)

    def convert_docx_to_pdf(
        self, args: dict[str, Any], run_token: str, run_id: int | None = None,
    ) -> dict[str, Any]:
        ctx = contracts_mod.resolve_auth_context(run_token)
        return self._svc().convert_docx_to_pdf(
            args, user_id=int(ctx.user_id), run_id=run_id)

    def link_invocation(self, run_id: int | None, invocation_id: int | None) -> None:
        self._svc().link_invocation(run_id, invocation_id)

    def bind_message(self, run_id: int | None, message_public_id: str) -> None:
        self._svc().bind_message(run_id, message_public_id)
