"""AgentRuntime 实装（M2-AG-03/10；02 §1、04 §11 状态机）。

- 会话串行：Redis lock:sess:{public_id}（MemoryManager；提交后持有至终态，10s 续租）。
- client_message_id 幂等：ConversationContract.append_user_message（message 表 unique）。
- 事件发射：SseBus（0-{seq}，seq 按 agent_run.sse_last_seq 分配，终态先落库再 emit，
  07 §4）；受限事件投递前 RevocationGuard 比对 perm_version（run 记录 vs AuthContext
  现值，不一致 → CANCELED reason=PERMISSION_REVOKED 停止）。
- 取消：cancel_run 置 Redis run:cancel:{public_id}，调度器协作检查点退出 → CANCELED。
- 候选：rca 对象不唯一 → candidate_set + candidates.ready，本 run 正常 SUCCEEDED；
  select_candidate 开新 run；重复选择返回已 resolved_run_id 不重复执行。
- 后台线程执行确定性调度器（graph.run_graph）；同进程内运行（TODO(M3)：多进程
  run_token 快照与失租恢复 beat agent_run.lease_recover）。
"""

from __future__ import annotations

import anyio
import asyncio
import logging
import threading
from copy import deepcopy
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from backend.shared import contracts
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.retrieval_progress import observer
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.biz_no import next_biz_no

from ..memory.manager import LOCK_RENEW_MS, MemoryManager
from ..models import AgentNodeRun, AgentRun, SessionState, ToolInvocation
from ..sse.bus import SseBus
from ..tools.executor import ToolExecutor
from .context_store import SessionContextStore
from .decision import (
    CONTEXT_REUSE_TTL_S,
    capability_for_decision,
    context_reusable,
    decide,
    explicit_artifact_decision,
    explicit_artifact_fallback_decision,
)
from .graph import (
    Cancelled,
    Revoked,
    RunContext,
    resolve_nodes,
    run_graph,
)

TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELED", "INTERRUPTED")
# 决策相位硬超时（超时降级 KNOWLEDGE_RETRIEVAL）。Item71 只读证据：本地
# _api.log/usage_log 显示 09:49:46、09:51:12、09:52:57 连续三次 decision_timeout，
# 对应决策 CHAT 单次 latency 20.47s/17.8s（另有 13.4s 后重试再 13.8s，总 ~27s），
# 属上游慢响应超过原 15s，非本地死锁；适度放宽至 25s，但根治仍是明确文件请求
# 确定性快路径 + 超时/失败兜底改 ARTIFACT。
DECISION_TIMEOUT_S = 25
logger = logging.getLogger(__name__)


class RevocationGuard:
    """撤权看门狗（02 §1.8 b/c）：受限事件投递前比对 run.perm_version 与现值。"""

    @staticmethod
    def check(run_perm_version: int, run_token: str) -> bool:
        """True = 已撤权（现 perm_version 与建 run 时不一致；解析失败视为撤权）。"""
        try:
            ctx = contracts.resolve_auth_context(run_token)
        except ApiError:
            return True
        return ctx.perm_version != run_perm_version


class AgentRuntime:
    """agent_run 状态机驱动器（QUEUED→RUNNING→终态；04 §11）。"""

    def __init__(
        self,
        sessionmaker: Any = None,
        bus: SseBus | None = None,
        executor: ToolExecutor | None = None,
        memory: MemoryManager | None = None,
        redis_client: Any = None,
    ) -> None:
        self._sm = sessionmaker
        self.bus = bus or SseBus()
        self.executor = executor
        self.memory = memory or MemoryManager(redis_client=redis_client)
        self._redis = redis_client
        self._seq_locks: dict[int, threading.Lock] = {}
        self._run_tokens: dict[str, str] = {}      # run public_id → run_token（同进程快照）
        self._lock_tokens: dict[str, str] = {}     # run public_id → 会话锁 token

    # ---- 基础设施 -----------------------------------------------------------

    def _session(self):
        if self._sm is not None:
            return self._sm()
        from backend.shared.persistence import base as pbase

        return pbase._get_default_sessionmaker()()

    def _client(self) -> Any:
        if self._redis is None:
            self._redis = self.memory._client()
        return self._redis

    def _get_run(self, run_public_id: str) -> AgentRun:
        with self._session() as session:
            row = session.execute(
                select(AgentRun).where(AgentRun.public_id == run_public_id)
            ).scalar_one_or_none()
            if row is None:
                raise ApiError("AGENT-1401", details={"run_id": run_public_id})
            session.expunge(row)
            return row

    def recover_orphan_runs(self, *, run_ids: list[int] | None = None) -> dict[str, int]:
        """服务启动时收敛上一进程遗留的 RUNNING run/node（单 API 进程模型）。

        - RUNNING/PENDING run → FAILED（error_json=AGENT-1420），写 finished_at；
        - RUNNING node → FAILED，写 ended_at；含已终态 run 下残留的 RUNNING 节点；
        - 不删除任何消息/产物/会话数据；run_ids 仅供测试限定范围。
        """
        now = utcnow()
        err = {"code": "AGENT-1420", "message": "服务重启，运行已中断"}
        with self._session() as session, session.begin():
            run_q = select(AgentRun.run_id).where(AgentRun.status.in_(("RUNNING", "PENDING")))
            node_q = select(AgentNodeRun.node_run_id).where(AgentNodeRun.status == "RUNNING")
            if run_ids is not None:
                run_q = run_q.where(AgentRun.run_id.in_(run_ids))
                node_q = node_q.where(AgentNodeRun.run_id.in_(run_ids))
            orphan_runs = list(session.scalars(run_q))
            orphan_nodes = list(session.scalars(node_q))
            if orphan_runs:
                session.execute(
                    update(AgentRun)
                    .where(AgentRun.run_id.in_(orphan_runs),
                           AgentRun.status.in_(("RUNNING", "PENDING")))
                    .values(status="FAILED", finished_at=now, updated_at=now,
                            lease_owner=None, lease_until=None, error_json=err))
            if orphan_nodes:
                session.execute(
                    update(AgentNodeRun)
                    .where(AgentNodeRun.node_run_id.in_(orphan_nodes),
                           AgentNodeRun.status == "RUNNING")
                    .values(status="FAILED", ended_at=now, updated_at=now,
                            error_json=err))
        return {"runs": len(orphan_runs), "nodes": len(orphan_nodes)}

    # ---- 事件发射（07 §4：受限事件先 Guard；seq 落库再 publish） -------------

    def emit(self, run: AgentRun, run_token: str, event: str, payload: dict[str, Any],
             restricted: bool = True) -> None:
        if restricted and RevocationGuard.check(run.perm_version, run_token):
            self._revoke(run, run_token)
            raise Revoked()
        self._publish(run.run_id, run.public_id, event, payload)

    def _publish(self, run_pk: int, run_public_id: str, event: str, payload: dict[str, Any]) -> None:
        lock = self._seq_locks.setdefault(run_pk, threading.Lock())
        with lock:
            with self._session() as session, session.begin():
                seq = session.execute(
                    select(AgentRun.sse_last_seq).where(AgentRun.run_id == run_pk)
                ).scalar_one() + 1
                session.execute(
                    update(AgentRun)
                    .where(AgentRun.run_id == run_pk, AgentRun.sse_last_seq == seq - 1)
                    .values(sse_last_seq=seq, updated_at=utcnow())
                )
            self.bus.publish(run_public_id, seq, event, {
                "run_id": run_public_id, "sequence": seq,
                "ts": utcnow().isoformat().replace("+00:00", "Z"), **payload,
            })

    def _revoke(self, run: AgentRun, run_token: str) -> None:
        """撤权取消：落库 CANCELED(PERMISSION_REVOKED) → 终态消息 → emit run.canceled。"""
        with self._session() as session, session.begin():
            session.execute(
                update(AgentRun)
                .where(AgentRun.run_id == run.run_id, AgentRun.status.notin_(TERMINAL_STATUSES))
                .values(status="CANCELED", cancel_reason="PERMISSION_REVOKED",
                        finished_at=utcnow(), updated_at=utcnow())
            )
        self._finalize_placeholder_message(run, {"status": "CANCELED", "reason": "PERMISSION_REVOKED"})
        # 终态事件不受限（07 §4 生命周期事件），保证客户端收到收尾
        self._publish(run.run_id, run.public_id, "run.canceled", {"reason": "PERMISSION_REVOKED"})
        self._release(run.public_id)

    # ---- 提交（POST /conversations/{id}/messages） ---------------------------

    @staticmethod
    def _load_assistant_snapshot(user_id: int) -> dict[str, Any]:
        """加载活动智能体快照；无活动发布（未发布/已下架）→ AGENT-1421 拒绝对话。

        口径（2026-12-11）：对话只使用「已发布且未下架」的智能体配置，
        不再回落内置默认——下架即停服，避免用户以为下架了却仍在服务。"""
        try:
            snap = contracts.contract_impl("authorized_assistant")(user_id)
        except ApiError:
            raise
        except Exception:
            logger.exception("Cannot load active assistant configuration")
            raise ApiError("AGENT-1421", details={"reason": "config_load_failed"}) from None
        if not snap:
            raise ApiError("AGENT-1421", details={"reason": "no_active_assistant"})
        return deepcopy(snap)

    def start_assistant_message(
        self, assistant_id: str, conversation_id: str | None, message: str, client_message_id: str,
        capability: str, run_token: str, ctx: contracts.AuthContext,
        *, images: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        active = self._load_assistant_snapshot(ctx.user_id)  # 无活动智能体 → AGENT-1421
        active_id = active.get("public_id")
        if assistant_id != "default" and assistant_id != active_id:
            raise ApiError("COMMON-0404", details={"resource": "assistant", "id": assistant_id})
        if conversation_id is None:
            open_conversation = contracts.contract_impl("conversation_open")
            conversation_id = open_conversation(ctx.user_id, str(active_id or "default"), client_message_id)
        return self.start_message(conversation_id, message, client_message_id, capability, run_token, ctx,
                                  assistant_snapshot=active, images=images)

    def start_message(
        self, session_public_id: str, message_text: str, client_message_id: str,
        capability: str, run_token: str, ctx: contracts.AuthContext,
        *, assistant_snapshot: dict[str, Any] | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """取会话串行锁 → 幂等检查 → 建 agent_run → 后台线程跑 graph（04 §11）。"""
        conversation_state = self.memory.require_session(session_public_id)
        if conversation_state.user_id != ctx.user_id:
            raise ApiError("AUTH-1403")
        # 活动智能体校验前置（取锁前）：无活动发布 → AGENT-1421，不进入运行。
        # 幂等重放除外：同 client_message_id 的重发直接返回原 run，不因下架而失败。
        snapshot = (self._load_assistant_snapshot(ctx.user_id) if assistant_snapshot is None
                    else deepcopy(assistant_snapshot))
        lock_token = self.memory.acquire_session_lock(session_public_id)
        conversation = contracts.contract_impl("conversation")
        try:
            msg = conversation.append_user_message(
                session_public_id, client_message_id, message_text, run_id="")
            message_pk = msg.get("message_pk")
            if msg.get("duplicate"):
                existing_run = None
                if message_pk is not None:
                    with self._session() as session:
                        existing_run = session.scalar(select(AgentRun.public_id).where(
                            AgentRun.session_id == conversation_state.session_id,
                            AgentRun.message_id == message_pk,
                        ).order_by(AgentRun.run_id.desc()).limit(1))
                if existing_run is not None or message_pk is None:
                    self._release_lock_only(session_public_id, lock_token)
                    return {"duplicate": True, "run_id": existing_run,
                            "message_id": msg["message_id"], "conversation_id": session_public_id}
            from .graph import route_capability

            resolved = route_capability(capability)  # AUTO 保留原值，运行期决策层解析
            # 长期记忆（M4-17）：仅当生效策略开启时装载用户显式偏好；失败不阻断运行。
            try:
                policy = (conversation.effective_policy(session_public_id) or {}).get("policy") or {}
                enabled = bool(policy.get("memory_enabled", True)) and bool(
                    policy.get("long_term_memory_enabled"))
                if enabled:
                    prefs = conversation.list_preferences(ctx.user_id)
                    if prefs:
                        snapshot["user_preferences"] = {
                            str(p["key"]): p.get("value") or {} for p in prefs}
            except Exception:  # noqa: BLE001 —— 偏好读取失败按无偏好继续
                logger.debug("load user preferences failed session=%s",
                             session_public_id, exc_info=True)
            sess_pk = conversation_state.session_id
            with self._session() as session, session.begin():
                self.memory.lock_active_session(session, sess_pk)
                biz_no = next_biz_no(session, "RN")
                run = AgentRun(
                    public_id=new_public_id(), biz_no=biz_no,
                    session_id=sess_pk, message_id=message_pk, capability=resolved,
                    status="RUNNING", perm_version=ctx.perm_version,
                    lease_owner=f"thread:{threading.get_ident()}", lease_until=utcnow(),
                    heartbeat_at=utcnow(), created_by="agent",
                )
                session.add(run)
                session.flush()
                run_public_id = run.public_id
            self._run_tokens[run_public_id] = run_token
            self._lock_tokens[run_public_id] = lock_token
            threading.Thread(
                target=self._execute_thread,
                args=(run_public_id, session_public_id, message_text, lock_token, snapshot, None,
                      [dict(img) for img in (images or [])]),
                name=f"agent-run-{run_public_id}", daemon=True,
            ).start()
            return {
                "duplicate": False, "run_id": run_public_id,
                "message_id": msg["message_id"], "conversation_id": session_public_id,
            }
        except BaseException:
            self._release_lock_only(session_public_id, lock_token)
            raise

    # ---- 后台执行（检查点协作取消 + 撤权看门狗） ------------------------------

    def _execute_thread(
        self, run_public_id: str, session_public_id: str, message_text: str, lock_token: str,
        assistant_snapshot: dict[str, Any],
        resolved_candidate: dict[str, Any] | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> None:
        try:
            asyncio.run(self._run_async(
                run_public_id, session_public_id, message_text, lock_token, assistant_snapshot,
                resolved_candidate, images))
        finally:
            self._run_tokens.pop(run_public_id, None)
            self._lock_tokens.pop(run_public_id, None)

    def _make_ctx(
        self, run_public_id: str, session_public_id: str, message_text: str,
        resolved_capability: str, resolved_candidate: dict[str, Any] | None,
        images: list[dict[str, Any]] | None = None,
    ) -> RunContext:
        run = self._get_run(run_public_id)
        run_token = self._run_tokens.get(run_public_id, "")
        ctx = RunContext(
            run_pk=run.run_id, run_public_id=run_public_id,
            session_public_id=session_public_id,
            capability="RCA" if resolved_candidate else resolved_capability,
            resolved_capability=resolved_capability,
            message_text=message_text,
            resolved_candidate=resolved_candidate, run_token=run_token,
            perm_version=int(run.perm_version or 0),
            images=[dict(img) for img in (images or [])],
        )
        ctx.emit = lambda event, payload, restricted=True: self.emit(
            self._get_run(run_public_id), run_token, event, payload, restricted)

        async def check_cancel() -> bool:
            reason = self._client().get(f"run:cancel:{run_public_id}")
            if reason:
                ctx.state["cancel_reason"] = reason
                return True
            return False

        ctx.check_cancel = check_cancel  # type: ignore[method-assign]
        return ctx

    async def _run_async(
        self, run_public_id: str, session_public_id: str, message_text: str,
        lock_token: str, assistant_snapshot: dict[str, Any], resolved_candidate: dict[str, Any] | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> None:
        run = self._get_run(run_public_id)
        run_token = self._run_tokens.get(run_public_id, "")
        ctx = self._make_ctx(run_public_id, session_public_id, message_text,
                             run.capability, resolved_candidate, images)

        renew_stop = threading.Event()

        # AC-01 运行时装配（方案 §6.6）：run 启动时读活动 assistant_config 快照
        # （capability→route_key 传 ModelGateway.resolve；knowledge_set_ids 传检索）。
        # 无活动发布/契约未绑定 → 内置默认（空路由 + 空数据范围）。
        ctx.state["assistant"] = assistant_snapshot or {
            "capability_routes": {}, "knowledge_set_ids": [],
            "tool_enabled": {}, "prompt_template_ref": None,
            "release_record_id": None, "source": "BUILTIN_DEFAULT",
        }
        ctx.state["route_key"] = (ctx.state["assistant"].get("capability_routes") or {}).get(
            ctx.resolved_capability)

        def renew_loop() -> None:
            while not renew_stop.wait(LOCK_RENEW_MS / 1000.0):
                try:
                    self.memory.renew_session_lock(session_public_id, lock_token)
                except Exception:
                    logger.debug("renew session lock failed session=%s", session_public_id,
                                 exc_info=True)

        threading.Thread(target=renew_loop, daemon=True).start()
        try:
            # ---- AUTO 决策相位（决策层改造；必须在 try 内：任何决策层异常
            # ---- 都转 FAILED 终态，绝不产生无线程的 RUNNING 僵尸 run） ------
            # 显式能力（QA/RCA/...）走规则快速路径直映射；AUTO 经模型结构化决策解析，
            # 失败一律降级 KNOWLEDGE_RETRIEVAL（含原因记录），不中断 run。
            if ctx.capability == "AUTO":
                if ctx.images:
                    # 多模态直接回答：带图片的消息跳过纯文本决策层（决策模型看不到图片，
                    # 可能误判为 CLARIFY/RETRIEVAL），直接进 compose 把图片交给多模态模型。
                    routes = (ctx.state.get("assistant") or {}).get("capability_routes") or {}
                    ctx.resolved_capability = "DIRECT"
                    ctx.state["route_key"] = (
                        routes.get("DIRECT") or routes.get("CHAT")
                        or routes.get("GENERATION") or routes.get("QA"))
                    ctx.state["decision"] = {
                        "action": "DIRECT_ANSWER",
                        "decision_type": "IMAGE_DIRECT",
                        "confidence": 1.0,
                        "reason": "message_with_images",
                    }
                else:
                    await self._decide_phase(ctx, session_public_id)

            self.emit(run, run_token, "run.started",
                      {"capability": ctx.capability,
                       "resolved_capability": ctx.resolved_capability,
                       "release_record_id": ctx.state["assistant"].get("release_record_id")},
                      restricted=False)
            def emit_lifecycle(event: str, payload: dict[str, Any], restricted: bool = False) -> None:
                # 06 §12.12：节点运行审计链落库（运行抽屉/复盘依赖；失败不阻断主流程）
                if event in ("node.started", "node.completed"):
                    self._record_node_event(run_public_id, payload)
                self.emit(self._get_run(run_public_id), run_token, event, payload, restricted)

            token = observer.set(lambda data: ctx.emit('retrieval.progress', data))
            try:
                await run_graph(resolve_nodes(ctx.resolved_capability), ctx, self.executor,
                                emit_lifecycle=emit_lifecycle, memory=self.memory)
            finally:
                observer.reset(token)
            await self._finish_success(run_public_id, session_public_id, ctx)
        except Revoked:
            return  # _revoke 已完成落库与终态事件
        except Cancelled:
            reason = ctx.state.get("cancel_reason") or "USER"
            await self._finish_terminal(
                run_public_id, session_public_id, "CANCELED", cancel_reason=reason,
                content={"status": "CANCELED", "reason": reason},
                event="run.canceled", payload={"reason": reason})
        except ApiError as exc:
            await self._finish_terminal(
                run_public_id, session_public_id, "FAILED",
                content={"status": "FAILED", "error_code": exc.code},
                event="run.failed",
                payload={"error_code": exc.code, "message": exc.message},
                error_json={"code": exc.code, "message": exc.message})
        except Exception:
            logger.exception("Unexpected failure in agent run %s", run_public_id)
            await self._finish_terminal(
                run_public_id, session_public_id, "FAILED",
                content={"status": "FAILED", "error_code": "COMMON-0500"},
                event="run.failed", payload={"error_code": "COMMON-0500"},
                error_json={"code": "COMMON-0500"})
        finally:
            renew_stop.set()
            self._release(run_public_id)

    # ---- AUTO 决策相位（决策层） ---------------------------------------------

    async def _decide_phase(self, ctx: RunContext, session_public_id: str) -> None:
        """模型结构化决策：意图/能力/证据需求/工具选择分离；永不抛出（含降级链）。

        决策过程作为伪节点 `decision` 进入 node.started/completed 生命周期
        （agent_node_run 审计 + 运行抽屉可见）；决策结果写 ctx.state["decision"]。
        """
        def emit_lifecycle(event: str, payload: dict[str, Any], restricted: bool = False) -> None:
            if event in ("node.started", "node.completed"):
                self._record_node_event(ctx.run_public_id, payload)
            self.emit(self._get_run(ctx.run_public_id),
                      self._run_tokens.get(ctx.run_public_id, ""), event, payload, restricted)

        emit_lifecycle("node.started", {"node_id": "decision", "status": "RUNNING"}, restricted=False)
        store = SessionContextStore(self.memory)
        session_context = store.load(session_public_id)
        history_digest: list[str] = []
        try:
            rows = self.memory.short_term_window(session_public_id)
            for row in rows[-6:]:
                if row.get("role") == "user":
                    history_digest.append(str(row.get("content") or "")[:120])
        except Exception:  # noqa: BLE001 —— 历史摘要失败不阻断决策
            logger.debug("decision history digest failed", exc_info=True)
        assistant = ctx.state.get("assistant") or {}

        async def gateway_stream(messages: list[dict[str, str]], *, route_key: str | None = None):  # noqa: ANN202
            gateway = contracts.resolve_model_gateway()
            chat_route = (assistant.get("capability_routes") or {}).get("CHAT")
            # 决策输出是小 JSON：显式限制输出上限 + 字符硬截断，防止上游异常输出
            # （无限流/超大响应）把决策线程拖入紧循环（GIL 饥饿拖死主循环）。
            budget = 4000
            async for delta in gateway.chat_stream(messages, route_key=chat_route,
                                                   max_tokens=256):
                budget -= len(delta)
                if budget <= 0:
                    return
                yield delta

        # 硬超时护栏：决策调用挂起（上游不发内容/DNS·建连同步阻塞）时不能拖死整轮
        # run。注意：必须在**独立线程+独立事件循环**里跑 decide()——httpx 异步客户端、
        # EgressGuard DNS 解析、ModelGateway.resolve（同步 DB/IO）都可能阻塞当前
        # 循环线程，阻塞中的同步调用无法被 anyio 取消打断；独立线程 + move_on_after
        # 可保证 15s 后主循环必然恢复，超时线程后台自然消亡。
        def _decide_sync() -> dict[str, Any]:
            import asyncio

            async def _inner() -> dict[str, Any]:
                return await decide(
                    ctx.message_text,
                    gateway_stream=gateway_stream,
                    route_key=(assistant.get("capability_routes") or {}).get("CHAT"),
                    assistant=assistant,
                    session_context=session_context,
                    history_digest=history_digest,
                )

            return asyncio.run(_inner())

        # Item71 根因：明确文件请求不依赖决策模型，先走确定性 ARTIFACT 快路径，
        # 避免决策模型偶发慢响应/超时被硬兜底成 KNOWLEDGE_RETRIEVAL 而绕过 Word 生成。
        decision: dict[str, Any] | None = explicit_artifact_decision(
            ctx.message_text, assistant)
        if decision is None:
            with anyio.move_on_after(DECISION_TIMEOUT_S):
                # cancellable=True：超时立刻放弃等待（决策线程后台自然消亡），run 继续走降级链
                decision = await anyio.to_thread.run_sync(_decide_sync, cancellable=True)
            if decision is None:  # 超时放弃（决策线程后台继续/消亡，不阻塞本 run）
                decision = {
                    "action": "KNOWLEDGE_RETRIEVAL", "decision_type": "FALLBACK",
                    "fallback_reason": "decision_timeout", "confidence": 0.0,
                    "duration_ms": DECISION_TIMEOUT_S * 1000,
                }
            # 决策超时/模型异常等失败兜底也必须把明确文件请求改走 ARTIFACT。
            fallback_decision = explicit_artifact_fallback_decision(
                decision, ctx.message_text, assistant)
            if fallback_decision is not None:
                decision = fallback_decision
        action = str(decision.get("action") or "KNOWLEDGE_RETRIEVAL")
        # 动作 → 能力落点映射（CONTEXT_REUSE 先做时效+权限校验，过期回落检索）
        if action == "CONTEXT_REUSE":
            if context_reusable(session_context, now_epoch_s=utcnow().timestamp(),
                                perm_version=int(ctx.perm_version or 0),
                                ttl_s=CONTEXT_REUSE_TTL_S):
                evidence = session_context.get("last_evidence") or {}
                ctx.state["citations"] = list(evidence.get("citations") or [])
                ctx.state["retrieval_skipped"] = "context_reuse"
                ctx.resolved_capability = "DIRECT"
                decision["reuse"] = True
            else:
                action = "KNOWLEDGE_RETRIEVAL"
                decision["fallback_reason"] = decision.get("fallback_reason") or "context_stale"
        resolved = capability_for_decision(decision)
        ctx.resolved_capability = resolved
        ctx.state["decision"] = decision
        try:
            logger.info(
                "agent decision run=%s action=%s tool=%s plan_steps=%d fallback=%s",
                ctx.run_public_id, action, decision.get("tool"),
                len(decision.get("plan") or []), decision.get("fallback_reason"))
        except Exception:  # noqa: BLE001 —— 诊断日志绝不阻断运行
            pass
        routes = assistant.get("capability_routes") or {}
        if resolved == "ARTIFACT":
            # 文件生成写码优先专用 ARTIFACT 路由，未单独配置时沿用 CHAT/QA 路由。
            ctx.state["route_key"] = (
                routes.get("ARTIFACT") or routes.get("CHAT") or routes.get("QA"))
        else:
            ctx.state["route_key"] = routes.get(resolved) or routes.get(resolved.removeprefix("PLAN_")) or routes.get("QA")
        decision["resolved_capability"] = resolved
        emit_lifecycle("node.completed", {
            "node_id": "decision", "status": "SUCCEEDED",
            "duration_ms": decision.get("duration_ms"),
            "decision_type": decision.get("decision_type"),
            "action": action, "tool": decision.get("tool"),
            "fallback_reason": decision.get("fallback_reason"),
        }, restricted=False)

    def _record_node_event(self, run_public_id: str, payload: dict[str, Any]) -> None:
        """节点生命周期落 `agent_node_run`（同节点 RUNNING 行就地更新，不重复插入）。"""
        node_id = payload.get("node_id")
        status = payload.get("status")
        if not node_id or not status:
            return
        try:
            with self._session() as session, session.begin():
                run_pk = session.execute(
                    select(AgentRun.run_id).where(AgentRun.public_id == run_public_id)
                ).scalar_one_or_none()
                if run_pk is None:
                    return
                row = session.execute(
                    select(AgentNodeRun).where(
                        AgentNodeRun.run_id == run_pk,
                        AgentNodeRun.node_id == str(node_id),
                        AgentNodeRun.status == "RUNNING",
                    ).order_by(AgentNodeRun.node_run_id.desc())
                ).scalars().first()
                if row is None:
                    row = AgentNodeRun(
                        run_id=run_pk, node_id=str(node_id), attempt=1, status=str(status),
                    )
                    session.add(row)
                row.status = str(status)
                if status != "RUNNING":
                    row.ended_at = utcnow()
                    row.duration_ms = payload.get("duration_ms")
        except Exception:  # 审计落库失败不得影响运行主流程
            logger.debug("record node run failed run=%s node=%s", run_public_id, node_id,
                         exc_info=True)

    # ---- 终态（04 §11 顺序：落库 → emit） ------------------------------------

    async def _finish_success(self, run_public_id: str, session_public_id: str, ctx: RunContext) -> None:
        run = self._get_run(run_public_id)
        run_token = self._run_tokens.get(run_public_id, "")
        if ctx.pending_candidates:
            # 候选快照：写 candidate_set → candidates.ready → 本 run 正常 SUCCEEDED（02 §1.5）
            candidate_ttl = 300
            expires_at = utcnow() + timedelta(seconds=candidate_ttl)
            cs_public_id = self.memory.create_candidate_set(
                session_public_id, run.run_id, "SELECT_INCIDENT",
                ctx.state.get("candidates") or [], ttl_s=candidate_ttl)
            options = ctx.state.get("candidates") or []
            self._mark_terminal(run.run_id, "SUCCEEDED")
            self.emit(run, run_token, "candidates.ready", {
                "candidate_set_id": cs_public_id,
                "expires_at": expires_at.isoformat(),
                "options": [{"index": o["index"], "label": o.get("label"), "summary": o.get("summary")}
                            for o in options],
            }, restricted=True)
            self._publish(run.run_id, run_public_id, "run.completed", {
                "final_message_id": None,
                "explanation": {"mode": "FALLBACK_SUMMARY", "violation_recorded": False},
                "candidate_set_id": cs_public_id,
            })
            return
        explanation_mode = ctx.state.get("explanation_mode") or "LLM"
        violations = list(ctx.state.get("validation_violations") or [])
        decision = ctx.state.get("decision") or {}
        content = {"text": ctx.state.get("text") or "",
                   "citations": ctx.state.get("citations") or [],
                   "explanation_mode": explanation_mode}
        if decision:
            # 决策日志（验收要求：每轮决策类型/路径/工具/跳过原因/降级原因入运行记录）
            content["decision"] = {
                key: decision.get(key) for key in
                ("action", "tool", "decision_type", "confidence", "reason",
                 "fallback_reason", "resolved_capability", "duration_ms", "reuse")
                if decision.get(key) is not None
            }
        if violations:
            # 只记规则与命中项（可判定、无原始模型文本重放）
            content["validation_violations"] = violations
        artifacts = [a for a in (ctx.state.get("artifacts") or []) if isinstance(a, dict)]
        if artifacts:
            # 最终消息携带文件卡片元数据（历史接口/前端卡片消费；不存原始字节）
            content["artifacts"] = artifacts
        artifact_result = ctx.state.get("artifact_result")
        if isinstance(artifact_result, dict) and artifact_result:
            content["artifact_result"] = {
                k: artifact_result.get(k) for k in ("ok", "rounds", "error")
                if artifact_result.get(k) is not None
            }
        message_public_id = self._append_assistant_message(session_public_id, run_public_id, content)
        if artifacts and message_public_id:
            # 产物 <-> 最终消息关联（DB 记录 message_id/conversation_id）
            try:
                contracts.contract_impl("artifact").bind_message(
                    ctx.run_pk, message_public_id)
            except Exception:  # noqa: BLE001 —— 关联失败不阻断终态
                logger.debug("bind artifacts to message failed run=%s", run_public_id,
                             exc_info=True)
        # 上下文管理：记录本轮决策与证据摘要（失败仅日志）；放在终态标记**之前**，
        # 避免拉大「终态可见 → 会话锁释放」的窗口（e2e 复用锁语义依赖）。
        try:
            SessionContextStore(self.memory).record_run(
                session_public_id, decision=decision,
                citations=list(ctx.state.get("citations") or []),
                perm_version=int(run.perm_version or 0),
                epoch_s=utcnow().timestamp(), explanation_mode=explanation_mode)
        except Exception:  # noqa: BLE001
            logger.debug("record decision context failed run=%s", run_public_id, exc_info=True)
        self._mark_terminal(run.run_id, "SUCCEEDED")
        self.emit(run, run_token, "run.completed", {
            "final_message_id": message_public_id,
            "usage": {"estimated": True},
            "explanation": {"mode": explanation_mode, "violation_recorded": bool(violations)},
        }, restricted=False)

    async def _finish_terminal(
        self, run_public_id: str, session_public_id: str, status: str, *,
        cancel_reason: str | None = None, content: dict[str, Any] | None = None,
        event: str | None = None, payload: dict[str, Any] | None = None,
        error_json: dict[str, Any] | None = None,
    ) -> None:
        """终态顺序（04 §11/07 §4）：落库（终态 + 最终消息）→ emit 终态事件。"""
        run = self._get_run(run_public_id)
        run_token = self._run_tokens.get(run_public_id, "")
        message_public_id = None
        if content is not None:
            message_public_id = self._append_assistant_message(session_public_id, run_public_id, content)
        self._mark_terminal(run.run_id, status, cancel_reason=cancel_reason, error_json=error_json)
        if event:
            body = dict(payload or {})
            body.setdefault("final_message_id", message_public_id)
            self.emit(run, run_token, event, body, restricted=False)

    def _mark_terminal(
        self, run_pk: int, status: str, cancel_reason: str | None = None,
        error_json: dict[str, Any] | None = None,
    ) -> None:
        with self._session() as session, session.begin():
            values: dict[str, Any] = {
                "status": status, "finished_at": utcnow(), "updated_at": utcnow(),
                "lease_owner": None, "lease_until": None,
            }
            if cancel_reason:
                values["cancel_reason"] = cancel_reason
            if error_json:
                values["error_json"] = error_json
            session.execute(
                update(AgentRun)
                .where(AgentRun.run_id == run_pk, AgentRun.status.notin_(TERMINAL_STATUSES))
                .values(**values)
            )
            # 终态收尾时同步关闭残留 RUNNING 节点（如取消打断写码节点），避免审计抽屉长期转圈
            session.execute(
                update(AgentNodeRun)
                .where(AgentNodeRun.run_id == run_pk, AgentNodeRun.status == "RUNNING")
                .values(status="FAILED", ended_at=utcnow(), updated_at=utcnow(),
                        error_json={"code": "AGENT-1420", "message": "运行已终止"})
            )

    def _append_assistant_message(
        self, session_public_id: str, run_public_id: str, content: dict[str, Any],
    ) -> str:
        conversation = contracts.contract_impl("conversation")
        run = self._get_run(run_public_id)
        return str(conversation.append_message(
            session_public_id, "assistant", {**content, "perm_version": run.perm_version}, run_public_id,
        ))

    def _finalize_placeholder_message(self, run: AgentRun, content: dict[str, Any]) -> None:
        try:
            conversation = contracts.contract_impl("conversation")
            if run.message_id:
                conversation.finalize_message(str(run.message_id), content, "CANCELED")
        except Exception:
            logger.debug("finalize placeholder message failed run=%s", run.public_id, exc_info=True)

    def _release_lock_only(self, session_public_id: str, lock_token: str) -> None:
        try:
            self.memory.release_session_lock(session_public_id, lock_token)
        except Exception:
            logger.debug("release session lock failed session=%s", session_public_id,
                         exc_info=True)

    def _release(self, run_public_id: str) -> None:
        lock_token = self._lock_tokens.pop(run_public_id, None)
        run_pk = None
        try:
            run_pk = self._get_run(run_public_id).run_id
        except ApiError:
            pass
        if lock_token:
            sess_pk = None
            if run_pk is not None:
                with self._session() as session:
                    sess_pk = session.execute(
                        select(AgentRun.session_id).where(AgentRun.run_id == run_pk)
                    ).scalar_one_or_none()
            if sess_pk is not None:
                with self._session() as session:
                    pub = session.execute(
                        select(SessionState.public_id).where(SessionState.session_id == sess_pk)
                    ).scalar_one_or_none()
                if pub:
                    self._release_lock_only(pub, lock_token)
        try:
            self._client().delete(f"run:cancel:{run_public_id}")
        except Exception:
            logger.debug("clear cancel marker failed run=%s", run_public_id, exc_info=True)

    # ---- 取消（协作；POST /runs/{id}/cancel） --------------------------------

    def owned_run(self, run_public_id: str, user_id: int) -> AgentRun:
        run = self._get_run(run_public_id)
        with self._session() as session:
            owner_id = session.scalar(
                select(SessionState.user_id).where(SessionState.session_id == run.session_id,
                    SessionState.dynamic_state_json["deleted_at"].as_string().is_(None))
            )
        if owner_id is None:
            raise ApiError("COMMON-0404", details={"resource": "run"})
        if owner_id != user_id:
            raise ApiError("AUTH-1403")
        return run

    def run_details(self, run_public_id: str, user_id: int, run_token: str) -> dict[str, Any]:
        run = self.owned_run(run_public_id, user_id)
        if RevocationGuard.check(run.perm_version, run_token):
            raise ApiError("AUTH-1403")
        with self._session() as session:
            nodes = session.execute(select(
                AgentNodeRun.node_id, AgentNodeRun.attempt, AgentNodeRun.status, AgentNodeRun.duration_ms,
            ).where(AgentNodeRun.run_id == run.run_id).order_by(AgentNodeRun.node_run_id)).mappings().all()
            tools = session.execute(select(
                ToolInvocation.tool_name, ToolInvocation.status, ToolInvocation.latency_ms,
                ToolInvocation.summary_text, ToolInvocation.error_code,
            ).where(ToolInvocation.run_id == run.run_id).order_by(ToolInvocation.invocation_id)).mappings().all()
        citations = []
        fact_card = None
        for event in self.bus.replay(run_public_id, 0):
            if event.event == "evidence.ready":
                fact_card = event.payload.get("fact_card")
            elif event.event == "citations.ready":
                citations.extend({key: citation[key] for key in ("doc_id", "doc_name", "version", "document_version_id")
                                  if key in citation} for citation in event.payload.get("citations", []))
        if RevocationGuard.check(run.perm_version, run_token):
            raise ApiError("AUTH-1403")
        return {"run_id": run_public_id, "status": run.status, "nodes": [dict(row) for row in nodes],
                "tools": [dict(row) for row in tools], "citations": citations, "fact_card": fact_card}

    def cancel_run(self, run_public_id: str, user_id: int, reason: str = "USER") -> dict[str, Any]:
        """幂等取消：置 cancel_requested（Redis 标记），调度器检查点退出 → CANCELED。"""
        run = self.owned_run(run_public_id, user_id)
        if run.status in TERMINAL_STATUSES:
            return {"run_id": run_public_id, "status": run.status, "cancel_reason": run.cancel_reason}
        self._client().set(f"run:cancel:{run_public_id}", reason)
        return {"run_id": run_public_id, "status": run.status, "cancel_requested": True}

    # ---- 候选选择（POST /candidate-sets/{id}/select；02 §1.5/04 §11） ---------

    def select_candidate(self, cs_public_id: str, index: int, run_token: str) -> dict[str, Any]:
        ctx = contracts.resolve_auth_context(run_token)
        snapshot = self._load_assistant_snapshot(ctx.user_id)
        resolution = self.memory.resolve_candidate(cs_public_id, index, ctx)
        if resolution["duplicate"]:
            resolved_run = resolution.get("resolved_run_id")
            run_public_id = None
            if resolved_run:
                with self._session() as session:
                    run_public_id = session.execute(
                        select(AgentRun.public_id).where(AgentRun.run_id == int(resolved_run))
                    ).scalar_one_or_none()
            return {"duplicate": True, "run_id": run_public_id, "candidate_set_id": cs_public_id}
        # CAS 成功方：开新 run 处理（本 run 已结束），快照带入已解析对象
        option = resolution["option"]
        sess_pk = self._cs_session_pk(cs_public_id)
        with self._session() as session:
            session_public_id = session.execute(
                select(SessionState.public_id).where(SessionState.session_id == sess_pk)
            ).scalar_one()
        lock_token = self.memory.acquire_session_lock(session_public_id)
        try:
            with self._session() as session, session.begin():
                self.memory.lock_active_session(session, sess_pk)
                biz_no = next_biz_no(session, "RN")
                run = AgentRun(
                    public_id=new_public_id(), biz_no=biz_no,
                    session_id=sess_pk, capability="RCA",
                    status="RUNNING", perm_version=ctx.perm_version,
                    lease_owner=f"thread:{threading.get_ident()}", created_by="agent",
                )
                session.add(run)
                session.flush()
                run_public_id, run_pk = run.public_id, run.run_id
            self.memory.mark_resolved_run(cs_public_id, run_pk)
            self._run_tokens[run_public_id] = run_token
            self._lock_tokens[run_public_id] = lock_token
            threading.Thread(
                target=self._execute_thread,
                args=(run_public_id, session_public_id,
                      f"分析候选对象 {option.get('label')}", lock_token, snapshot, option),
                name=f"agent-run-{run_public_id}", daemon=True,
            ).start()
            return {"duplicate": False, "run_id": run_public_id, "candidate_set_id": cs_public_id}
        except BaseException:
            self._release_lock_only(session_public_id, lock_token)
            raise

    def _cs_session_pk(self, cs_public_id: str) -> int | None:
        from ..models import CandidateSet

        with self._session() as session:
            return session.execute(
                select(CandidateSet.session_id).where(CandidateSet.public_id == cs_public_id)
            ).scalar_one_or_none()

    def latest_run_for_session(self, session_public_id: str, user_id: int) -> AgentRun:
        """会话最近一条 run（GET events SSE 订阅目标；07 §2.0）。"""
        conversation = self.memory.require_session(session_public_id)
        if conversation.user_id != user_id:
            raise ApiError("AUTH-1403")
        sess_pk = conversation.session_id
        with self._session() as session:
            row = session.execute(
                select(AgentRun)
                .where(AgentRun.session_id == sess_pk)
                .order_by(AgentRun.run_id.desc())
                .limit(1)
            ).scalar_one_or_none()
        if row is None:
            raise ApiError("AGENT-1401", details={"session_id": session_public_id})
        return row
