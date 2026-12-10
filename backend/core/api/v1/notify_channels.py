"""通知渠道端点（M4-55；规则动作 notify 的投递目标）。

- GET   /notify-channels            渠道列表
- POST  /notify-channels            新建（HTTP Webhook）
- GET   /notify-channels/{id}       详情
- PATCH /notify-channels/{id}       修改（CAS：expected_revision）
- POST  /notify-channels/test       存前试发（不落库）

权限：notify:read / notify:manage。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from backend.core.modules.notification.service import NotificationService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/notify-channels", tags=["notify"])

_svc = NotificationService()


class ChannelIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=512)
    headers: dict | None = None
    secret_ref: int | None = None
    enabled: bool = True


class ChannelPatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    url: str | None = Field(default=None, max_length=512)
    headers: dict | None = None
    secret_ref: int | None = None
    enabled: bool | None = None
    expected_revision: int = Field(ge=1)


class TestIn(BaseModel):
    url: str = Field(min_length=1, max_length=512)


@router.get("")
def list_channels(
    _user: AuthContext = Depends(require_permission("notify:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_channels(current_session())

    return {"data": _run()}


@router.post("")
def create_channel(
    body: ChannelIn,
    user: AuthContext = Depends(require_permission("notify:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_channel(
            current_session(), code=body.code, name=body.name, url=body.url,
            headers=body.headers, secret_ref=body.secret_ref,
            enabled=body.enabled, operator=user.username or "api")

    return {"data": _run()}


@router.get("/{channel_id}")
def get_channel(
    channel_id: int,
    _user: AuthContext = Depends(require_permission("notify:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_channel(current_session(), channel_id)

    return {"data": _run()}


@router.patch("/{channel_id}")
def update_channel(
    channel_id: int,
    body: ChannelPatchIn,
    user: AuthContext = Depends(require_permission("notify:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude={"expected_revision"}, exclude_none=True)
        return _svc.update_channel(
            current_session(), channel_id,
            expected_revision=body.expected_revision, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}


@router.post("/test")
def test_channel(
    body: TestIn,
    _user: AuthContext = Depends(require_permission("notify:manage")),  # noqa: B008
) -> dict:
    """存前试发：真实 POST 一次测试报文，返回状态；不写 outbox、不落库。"""
    from backend.core.modules.notification.http_port import deliver_payload

    return {"data": deliver_payload(body.url, {
        "event": "INCIDENT_RULE_HIT_TEST",
        "message": "这是一条来自智能运维助手的测试通知",
    })}
