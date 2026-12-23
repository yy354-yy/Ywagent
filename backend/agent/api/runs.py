"""Agent API 路由（M2-SSE-02/03/04；07 §2.0/§4）。

- POST /api/v1/conversations/{session_id}/messages：client_message_id 幂等；会话串行锁；
  202 {run_id, message_id, conversation_id}。
- GET /api/v1/conversations/{session_id}/events?after_seq=N：SSE
  （replay 缓冲 → 实时跟读 → 15s 心跳注释行 → 终态结束）；Last-Event-ID 头支持。
- POST /api/v1/runs/{run_id}/cancel：置 cancel_requested，调度器协作退出 → CANCELED。
- POST /api/v1/candidate-sets/{cs_id}/select：CAS 选择候选，开新 run。
鉴权：JWT require_permission("agent:chat")（run_token = Bearer 令牌，core 解析）。
Router 只做参数校验与 Service 调用（AGENTS §1.6）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import iso_utc
from backend.shared.security.deps import require_permission

from ..models import AgentRun
from ..runtime.runtime import TERMINAL_STATUSES, AgentRuntime, RevocationGuard
from .state import get_runtime

agent_router = APIRouter(prefix="/api/v1", tags=["agent"])

TERMINAL_EVENTS = {"run.completed", "run.failed", "run.canceled", "run.interrupted"}
RESTRICTED_EVENTS = {"tool.completed", "evidence.ready", "candidates.ready",
                     "text.delta", "citations.ready", "retrieval.progress",
                     "reasoning.delta", "reasoning.done"}
HEARTBEAT_INTERVAL_S = 15.0
TAIL_POLL_INTERVAL_S = 0.4


class InlineImage(BaseModel):
    """随消息内联上传的图片（前端附件抽取接口返回的 data URL）。"""

    name: str = Field(default="image", max_length=255)
    data_url: str = Field(min_length=32, max_length=28_000_000)

    @field_validator("data_url")
    @classmethod
    def _check_data_url(cls, value: str) -> str:
        if not value.startswith("data:image/") or ";base64," not in value[:64]:
            raise ValueError("data_url 必须是 data:image/*;base64,... 形式")
        return value


class SendMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    client_message_id: str = Field(min_length=1, max_length=64)
    capability: str = Field(default="AUTO", pattern="^(AUTO|QA|RETRIEVAL|GENERATION|RCA)$")
    context: dict[str, Any] = Field(default_factory=dict)
    images: list[InlineImage] = Field(default_factory=list, max_length=12)


class SelectCandidateRequest(BaseModel):
    index: int = Field(ge=0)


class AssistantMessageRequest(SendMessageRequest):
    message: str = Field(min_length=1, max_length=300000)  # 含附件文本（前端抽取后拼入）
    conversation_id: str | None = Field(default=None, min_length=1, max_length=26)


def _run_token(request: Request) -> str:
    auth = request.headers.get("Authorization") or ""
    if not auth.startswith("Bearer "):
        raise ApiError("COMMON-0401", details={"reason": "missing_bearer_token"})
    return auth[len("Bearer "):].strip()


@agent_router.post("/conversations/{session_id}/messages", status_code=202)
def post_message(session_id: str, body: SendMessageRequest, request: Request) -> dict[str, Any]:
    principal = require_permission("agent:chat")(request)
    run_token = _run_token(request)
    return get_runtime().start_message(
        session_id, body.message, body.client_message_id, body.capability,
        run_token, principal,
        images=[img.model_dump() for img in body.images],
    )


@agent_router.post("/assistants/{assistant_id}/messages", status_code=202)
def post_assistant_message(assistant_id: str, body: AssistantMessageRequest, request: Request) -> dict[str, Any]:
    principal = require_permission("agent:chat")(request)
    return {"data": get_runtime().start_assistant_message(
        assistant_id, body.conversation_id, body.message, body.client_message_id, body.capability,
        _run_token(request), principal,
        images=[img.model_dump() for img in body.images],
    )}


@agent_router.get("/conversations/{session_id}/events")
async def stream_events(
    session_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    principal = require_permission("agent:chat")(request)
    runtime = get_runtime()
    run = await run_in_threadpool(runtime.latest_run_for_session, session_id, principal.user_id)
    return _stream_run_events(request, runtime, run, after_seq, last_event_id)


@agent_router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    principal = require_permission("agent:chat")(request)
    runtime = get_runtime()
    run = await run_in_threadpool(runtime.owned_run, run_id, principal.user_id)
    return _stream_run_events(request, runtime, run, after_seq, last_event_id)


def _stream_run_events(request: Request, runtime: AgentRuntime, run: AgentRun, after_seq: int,
                       last_event_id: str | None) -> StreamingResponse:
    run_token = _run_token(request)
    if last_event_id:
        try:
            after_seq = max(after_seq, int(last_event_id))
        except ValueError as exc:
            raise ApiError("COMMON-0422", details={"last_event_id": last_event_id}) from exc

    async def gen():
        cursor = after_seq
        loop = asyncio.get_event_loop()
        last_hb = loop.time()
        while True:
            pending = await run_in_threadpool(runtime.bus.replay, run.public_id, cursor)
            if not pending and run.status in TERMINAL_STATUSES:
                tail = await run_in_threadpool(runtime.bus.last_event, run.public_id)
                if tail is None:
                    sequence = max(cursor, run.sse_last_seq) + 1
                    payload = json.dumps({"run_id": run.public_id, "error_code": "AGENT-1420",
                                          "sequence": sequence, "ts": iso_utc()})
                    yield f"id: {sequence}\nevent: run.interrupted\ndata: {payload}\n\n"
                    return
                if tail.event in TERMINAL_EVENTS and tail.sequence <= cursor:
                    return
            for ev in pending:
                cursor = ev.sequence
                event, payload = ev.event, ev.payload
                if event in RESTRICTED_EVENTS or event in TERMINAL_EVENTS:
                    revoked = await run_in_threadpool(
                        RevocationGuard.check, run.perm_version, run_token
                    )
                    if revoked and event in RESTRICTED_EVENTS:
                        continue
                    if revoked:
                        event = "run.canceled"
                        payload = {"run_id": run.public_id, "sequence": ev.sequence,
                                   "ts": payload.get("ts"), "reason": "PERMISSION_REVOKED"}
                data = json.dumps(payload, ensure_ascii=False)
                yield f"id: {ev.sequence}\nevent: {event}\ndata: {data}\n\n"
                if event in TERMINAL_EVENTS:
                    return
            if await request.is_disconnected():
                return
            now = loop.time()
            if now - last_hb >= HEARTBEAT_INTERVAL_S:
                last_hb = now
                yield ": hb\n\n"
            await asyncio.sleep(TAIL_POLL_INTERVAL_S)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@agent_router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request) -> dict[str, Any]:
    principal = require_permission("agent:chat")(request)
    return get_runtime().cancel_run(run_id, principal.user_id)


@agent_router.get("/runs/{run_id}")
def get_run_details(run_id: str, request: Request) -> dict[str, Any]:
    principal = require_permission("agent:chat")(request)
    return {"data": get_runtime().run_details(run_id, principal.user_id, _run_token(request))}


@agent_router.post("/candidate-sets/{cs_id}/select")
def select_candidate(cs_id: str, body: SelectCandidateRequest, request: Request) -> dict[str, Any]:
    require_permission("agent:chat")(request)
    run_token = _run_token(request)
    return get_runtime().select_candidate(cs_id, body.index, run_token)
