"""RuleContract 的 core 实现（M2-AG-01 / 02 §3.3 工具清单）。

只读已发布规则（rule.list / rule.get）；函数权限 rule:read。
规则正文原样返回（body_json），工具侧只作数据展示，不允许 agent 改写或执行规则。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.rule_mgmt.models import RuleVersion
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional


class RuleContractAdapter:
    """RuleContract Protocol 的进程内实现（工具 rule.list / rule.get）。"""

    def list_published(self, run_token: str) -> list[dict[str, Any]]:
        self._ctx(run_token)

        @transactional()
        def _run() -> list[dict]:
            session = current_session()
            assert session is not None
            rows = session.execute(
                select(RuleVersion).where(RuleVersion.status == "PUBLISHED")
                .order_by(RuleVersion.priority, RuleVersion.rule_version_id)
            ).scalars().all()
            return [self._view(rv) for rv in rows]

        return _run()

    def get_published(self, rule_code: str, run_token: str) -> dict[str, Any]:
        self._ctx(run_token)

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            rv = session.execute(
                select(RuleVersion).where(
                    RuleVersion.code == str(rule_code),
                    RuleVersion.status == "PUBLISHED",
                ).order_by(RuleVersion.version.desc()).limit(1)
            ).scalar_one_or_none()
            if rv is None:
                raise ApiError("COMMON-0404", details={"resource": "rule", "code": rule_code})
            return self._view(rv)

        return _run()

    @staticmethod
    def _ctx(run_token: str) -> Any:
        ctx = AuthorizationService().resolve_auth_context(run_token)
        if "rule:read" not in ctx.permission_codes:
            raise ApiError("AUTH-1403", details={"required": ["rule:read"]})
        return ctx

    @staticmethod
    def _view(rv: RuleVersion) -> dict:
        return {
            "rule_version_id": int(rv.rule_version_id),
            "code": rv.code,
            "version": int(rv.version),
            "priority": int(rv.priority),
            "published_at": rv.published_at.isoformat() if rv.published_at else None,
            "body": rv.body_json,
        }
