"""DataSourceContract 的 core 实现（M2-AG-06 / 02 §3.4）。

- 只接收 run_token；函数权限 `tool:datasource:query`。
- 数据范围（AC-02）：存在显式 DATASOURCE 授权时，模板所属数据源必须在集合内。
- 只读：仅执行已启用模板（管理员预置参数化 SELECT），不接受自由 SQL。
"""

from __future__ import annotations

from typing import Any

from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.datasource.service import DataSourceService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional


class DataSourceContractAdapter:
    """DataSourceContract Protocol 的进程内实现（工具 datasource.*）。"""

    def __init__(self, service: type[DataSourceService] = DataSourceService) -> None:
        self._service = service

    @staticmethod
    def _context(run_token: str) -> Any:
        ctx = AuthorizationService().resolve_auth_context(run_token)
        if "tool:datasource:query" not in ctx.permission_codes:
            raise ApiError("AUTH-1403", details={"required": ["tool:datasource:query"]})
        return ctx

    @staticmethod
    def _allowed_ids(session: Any, user_id: int) -> set[int] | None:
        scope = AuthorizationService.explicit_resource_scope(
            session, user_id, "DATASOURCE")
        if scope is None:
            return None
        return {int(item) for item in scope}

    def list_tables(
        self, datasource_id: int | None, schema: str | None, run_token: str,
    ) -> dict[str, Any]:
        ctx = self._context(run_token)

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            return self._service.agent_list_tables(
                session, datasource_id, schema=schema,
                allowed_ids=self._allowed_ids(session, ctx.user_id))

        return _run()

    def list_columns(
        self, datasource_id: int | None, schema: str | None, table: str, run_token: str,
    ) -> dict[str, Any]:
        ctx = self._context(run_token)

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            return self._service.agent_list_columns(
                session, datasource_id, schema, table,
                allowed_ids=self._allowed_ids(session, ctx.user_id))

        return _run()

    def run_query(
        self, datasource_id: int | None, sql_text: str, run_token: str,
    ) -> dict[str, Any]:
        ctx = self._context(run_token)

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            return self._service.run_free_query(
                session, datasource_id, sql_text, actor=f"agent:{ctx.user_id}",
                allowed_ids=self._allowed_ids(session, ctx.user_id))

        return _run()

    def run_template(
        self, template_code: str, params: dict[str, Any], run_token: str,
    ) -> dict[str, Any]:
        ctx = self._context(run_token)
        code = str(template_code or "").strip()
        if not code:
            raise ApiError("COMMON-0422", details={"field": "template_code"})

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            template = self._service.get_template(session, code)
            scope = AuthorizationService.explicit_resource_scope(
                session, ctx.user_id, "DATASOURCE")
            if scope is not None and int(template.datasource_id) not in scope:
                raise ApiError("AUTH-1403", details={
                    "reason": "datasource_scope",
                    "datasource_id": int(template.datasource_id),
                })
            return self._service.run_template(
                session, code, params or {}, actor=f"agent:{ctx.user_id}")

        return _run()


__all__ = ["DataSourceContractAdapter"]
