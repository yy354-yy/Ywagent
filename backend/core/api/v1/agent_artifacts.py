"""智能体生成文件产物 API（Item68 / Item72）。

- GET  /api/v1/agent-artifacts/{artifact_id}/download     鉴权下载（仅归属用户）
- GET  /api/v1/agent-artifacts/{artifact_id}/preview      鉴权安全预览（docx 正文/表/图等，仅归属用户）
- POST /api/v1/agent-artifacts/{artifact_id}/signed-url  鉴权后签发短时 MinIO 临时下载 URL
- GET  /api/v1/agent-artifacts/{artifact_id}             产物元数据（仅归属用户）

权限：agent:chat（仅当前用户本人产物可读；未命中统一 COMMON-0404 不泄露存在性）。
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Response
from fastapi.responses import JSONResponse

from backend.core.modules.agent_artifact.service import AgentArtifactService
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/agent-artifacts", tags=["agent-artifact"])
_chat = require_permission("agent:chat")


def _service() -> AgentArtifactService:
    return AgentArtifactService()


@router.get("/{artifact_id}")
def get_artifact(
    artifact_id: str,
    user: AuthContext = Depends(_chat),
) -> dict:
    svc = _service()
    row = svc.get_artifact(artifact_id, user.user_id)
    return {"data": svc.artifact_view(row)}


@router.get("/{artifact_id}/preview")
def preview_artifact(
    artifact_id: str,
    user: AuthContext = Depends(_chat),
) -> JSONResponse:
    data = _service().preview(artifact_id, user.user_id)
    return JSONResponse(
        {"data": data},
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{artifact_id}/download")
def download_artifact(
    artifact_id: str,
    user: AuthContext = Depends(_chat),
) -> Response:
    svc = _service()
    row, data = svc.download(artifact_id, user.user_id)
    return Response(
        data,
        media_type=row.content_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": svc.content_disposition(row.filename),
        },
    )


@router.post("/{artifact_id}/signed-url")
def signed_url(
    artifact_id: str,
    payload: dict | None = Body(default=None),
    user: AuthContext = Depends(_chat),
) -> dict:
    expires_s = None
    raw_expires = None
    if isinstance(payload, dict):
        raw_expires = payload.get("expires_s", payload.get("expiresS"))
    if raw_expires is not None:
        try:
            expires_s = int(raw_expires)
        except (TypeError, ValueError):
            expires_s = None
    return {"data": _service().signed_url(
        artifact_id, user.user_id, expires_s=expires_s)}
