"""通知渠道 Service（M4-55）：CRUD + 规则命中后的 outbox 入队。

设计要点：
- 渠道只是"往哪里发"，发送本身由 outbox purpose=NOTIFY 的 HttpNotifyPort 完成，
  投递结果留在 outbox（可对账、可重试），通知失败不影响诊断主链路。
- 幂等键 `NOTIFY:{事件 biz_no}:{规则}:{证据修订}:{渠道 code}`：同一事件同一证据
  版本重复命中只发一次；证据修订变化才允许再发。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select

from backend.core.engines.task.outbox import OutboxEngine
from backend.core.modules.notification.models import CHANNEL_TYPES, NotifyChannel
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.persistence.base import guarded_update

_CODE_MAX = 64
_URL_MAX = 512


def _invalid(field: str, reason: str) -> ApiError:
    return ApiError("COMMON-0422", details={"field": field, "reason": reason})


def _check_url(url: str) -> str:
    text = str(url or "").strip()
    if not text or len(text) > _URL_MAX:
        raise _invalid("url", "required_or_too_long")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise _invalid("url", "must_be_http_url")
    # 与数据源一致的出站策略：保存即校验，避免"存得下、发不出"
    from backend.shared.security.egress import EgressDenied, guard_from_settings

    try:
        guard_from_settings().check_url(text, purpose="NOTIFY")
    except EgressDenied:
        raise ApiError("DS-1002", message="目标不可达或不被允许") from None
    return text


def _check_headers(headers: Any) -> dict | None:
    if headers is None:
        return None
    if not isinstance(headers, dict):
        raise _invalid("headers", "must_be_object")
    out: dict[str, str] = {}
    for key, value in headers.items():
        k = str(key).strip()
        if not k or len(k) > 64:
            raise _invalid("headers", "invalid_key")
        if k.lower() in ("authorization", "cookie", "x-api-key"):
            raise _invalid("headers", "secret_header_not_allowed")
        out[k] = str(value)[:512]
    return out or None


class NotificationService:
    """通知渠道用例编排（Router 只做校验与本类调用）。"""

    @staticmethod
    def _view(row: NotifyChannel) -> dict[str, Any]:
        return {
            "channel_id": int(row.channel_id),
            "public_id": row.public_id,
            "code": row.code,
            "name": row.name,
            "type": row.type,
            "url": row.url,
            "headers": row.headers_json or {},
            "secret_ref": row.secret_ref,
            "enabled": bool(row.enabled),
            "revision": int(row.revision),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def list_channels(self, session: Any) -> list[dict]:
        rows = session.execute(
            select(NotifyChannel).order_by(NotifyChannel.channel_id)
        ).scalars().all()
        return [self._view(row) for row in rows]

    def get_channel(self, session: Any, channel_id: int) -> dict:
        return self._view(self._get(session, channel_id))

    def create_channel(
        self, session: Any, *, code: str, name: str, url: str,
        headers: dict | None = None, secret_ref: int | None = None,
        enabled: bool = True, operator: str = "system",
    ) -> dict:
        code = str(code or "").strip()
        if not code or len(code) > _CODE_MAX:
            raise _invalid("code", "required_or_too_long")
        name = str(name or "").strip()
        if not name or len(name) > 128:
            raise _invalid("name", "required_or_too_long")
        exists = session.execute(
            select(NotifyChannel.channel_id).where(NotifyChannel.code == code)
        ).first()
        if exists is not None:
            raise _invalid("code", "duplicated")
        row = NotifyChannel(
            public_id=new_public_id(),
            code=code,
            name=name,
            type="HTTP",
            url=_check_url(url),
            headers_json=_check_headers(headers),
            secret_ref=secret_ref,
            enabled=bool(enabled),
            created_by=operator,
            updated_by=operator,
        )
        session.add(row)
        session.flush()
        return self._view(row)

    def update_channel(
        self, session: Any, channel_id: int, *, expected_revision: int,
        patch: dict, operator: str = "system",
    ) -> dict:
        row = self._get(session, channel_id)
        values: dict[str, Any] = {}
        if "name" in patch:
            name = str(patch["name"] or "").strip()
            if not name or len(name) > 128:
                raise _invalid("name", "required_or_too_long")
            values["name"] = name
        if "url" in patch:
            values["url"] = _check_url(patch["url"])
        if "headers" in patch:
            values["headers_json"] = _check_headers(patch["headers"])
        if "secret_ref" in patch:
            values["secret_ref"] = patch["secret_ref"]
        if "enabled" in patch:
            if not isinstance(patch["enabled"], bool):
                raise _invalid("enabled", "must_be_bool")
            values["enabled"] = patch["enabled"]
        if not values:
            return self._view(row)
        values["updated_by"] = operator
        guarded_update(session, NotifyChannel, int(row.channel_id),
                       int(expected_revision), values)
        session.flush()
        session.refresh(row)
        return self._view(row)

    def _get(self, session: Any, channel_id: int) -> NotifyChannel:
        row = session.get(NotifyChannel, int(channel_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "notify_channel",
                                                   "channel_id": channel_id})
        return row

    # ---- 规则命中 → outbox 入队 -------------------------------------------
    def resolve_channels(
        self, session: Any, codes: list[str] | None,
    ) -> list[NotifyChannel]:
        """按 code 取启用渠道；未指定 code 时取全部启用渠道。"""
        stmt = select(NotifyChannel).where(NotifyChannel.enabled.is_(True))
        if codes:
            stmt = stmt.where(NotifyChannel.code.in_([str(c) for c in codes]))
        return list(session.execute(stmt).scalars().all())

    def enqueue_incident(
        self, session: Any, *, incident: dict, rule_code: str,
        conclusion: str | None = None, note: str | None = None,
        channels: list[NotifyChannel] | None = None,
        evidence_revision: int | None = None,
        actor: str = "system",
    ) -> list[dict]:
        """把一次规则命中写入 outbox（每个渠道一条），返回入队结果。

        incident 至少包含 incident_id / biz_no / title；缺失 biz_no 时用 id。
        """
        if channels is None:
            channels = self.resolve_channels(session, None)
        if not channels:
            return []
        biz_no = str(incident.get("biz_no") or incident.get("incident_id") or "")
        rev = str(evidence_revision if evidence_revision is not None else 0)
        payload = {
            "event": "INCIDENT_RULE_HIT",
            "incident": {
                "id": incident.get("incident_id"),
                "biz_no": incident.get("biz_no"),
                "title": incident.get("title"),
                "status": incident.get("status"),
                "occurred_at": incident.get("first_alert_at"),
            },
            "rule": {"code": rule_code},
            "conclusion": conclusion,
            "note": note,
            "evidence_revision": evidence_revision,
            "operator": actor,
        }
        engine = OutboxEngine(session)
        results: list[dict] = []
        for ch in channels:
            key = f"NOTIFY:{biz_no}:{rule_code}:{rev}:{ch.code}"
            outbox_id = engine.enqueue(
                "NOTIFY", key, ch.url, payload, session=session,
            )
            results.append({
                "channel_code": ch.code,
                "outbox_id": outbox_id,
                "enqueued": outbox_id is not None,
            })
        return results


__all__ = ["NotificationService", "CHANNEL_TYPES"]
