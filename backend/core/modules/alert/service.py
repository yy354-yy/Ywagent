"""business/alert：告警接收与发作归并 Service（M1-AL-02/03；03 §5、方案 §5.1）。

- 接收（AL-02）：采集身份鉴权（bearer vs alert_source.source_token，TODO M1 换
  credential 密文）→ 来源背压（速率/批量超限 429 ALERT-1029，REQUIRES_NEW 留痕
  alert_receive_log，不受主事务回滚影响）→ 逐条 delivery_key 去重 →
  alert_delivery + delivery_processing(PENDING) 同事务写入，@transactional 提交后才返回。
- 归并（AL-03）：q.episode 消费骨架——领取 PENDING（FOR UPDATE SKIP LOCKED +
  locked_by/locked_until），按指纹 UPSERT alert_episode（open_key 可空激活键口径，
  06 §1.1 R1 / 04 §3），delivery_processing 置 DONE。恢复消息处理与确认窗留 AL-04。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, text

from backend.core.modules.asset.service import AssetService
from backend.core.modules.alert.models import (
    AlertDelivery,
    AlertEpisode,
    AlertReceiveLog,
    AlertSource,
    AlertSourceContract,
    DeliveryProcessing,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import transactional

logger = logging.getLogger(__name__)

# alert_receive_log.result 枚举（06 §4.3a，任务卡口径）
RESULT_ACCEPTED = "ACCEPTED"
RESULT_DUPLICATE = "DUPLICATE"
RESULT_REJECTED = "REJECTED"
RESULT_RATE_LIMITED = "RATE_LIMITED"

# 迟到证据重算标记（delivery_processing.last_error）：重新置 PENDING 的下一轮
# 只做事件 evidence_revision 重算标记，深度重算留诊断域（05 §2）
LATE_RECOMPUTE_MARKER = "LATE_EVIDENCE_RECOMPUTE"


def compute_fingerprint(
    source_id: int,
    environment: str | None,
    asset_key: str | None,
    alert_type: str,
    group_fields: dict | list | None = None,
) -> str:
    """告警指纹（04 §3）：sha256(source_id + environment + asset_key + alert_type +
    group_by_fields 归一化)。

    归一化：group_fields 走 json.dumps(sort_keys=True, separators 紧凑)，
    同输入（含键序不同的等价 dict）必得同指纹；取前 64 位 hex。
    """
    group_norm = json.dumps(group_fields, sort_keys=True, ensure_ascii=False,
                            separators=(",", ":")) if group_fields else ""
    basis = "|".join([
        str(source_id),
        environment or "",
        asset_key or "",
        alert_type,
        group_norm,
    ])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _asset_key(asset_ref: Any) -> str:
    if asset_ref is None:
        return ""
    if isinstance(asset_ref, str):
        return asset_ref
    return json.dumps(asset_ref, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _standard_fields(item: dict) -> dict:
    """07 §2.4 标准字段投影。"""
    return {
        "occurred_at": item.get("occurred_at"),
        "status": "RECOVERY" if item.get("is_recovery") else "FIRING",
        "environment": item.get("environment"),
        "asset_ref": item.get("asset_ref"),
        "alert_type": item.get("alert_type"),
        "labels": item.get("labels") or {},
        "group_fields": item.get("group_fields") or {},
    }


def _fingerprint_of_delivery(delivery: AlertDelivery) -> str:
    std = delivery.standard_fields_json or {}
    return compute_fingerprint(
        delivery.source_id,
        std.get("environment"),
        _asset_key(std.get("asset_ref")),
        std.get("alert_type") or delivery.raw_payload_json.get("alert_type") or "",
        std.get("group_fields"),
    )


class AlertService:
    """告警接收 / 发作归并用例编排（Router 只做校验 + 本 Service 调用）。"""

    # ------------------------------------------------------------------ 鉴权
    @transactional()
    def authenticate_source(self, token: str) -> AlertSource:
        """采集身份鉴权：bearer 与 alert_source.source_token 比对（M0 简化口径）。

        TODO M1：换 credential 密文校验（alert_source.auth_credential_ref →
        credential 表 + HMAC X-Sign/X-Timestamp 通道）。
        """
        if not token:
            raise ApiError("ALERT-1001", details={"reason": "missing_token"})
        row = self._current_session().execute(
            select(AlertSource).where(
                AlertSource.source_token == token, AlertSource.status == "ACTIVE",
            )
        ).scalar_one_or_none()
        if row is None:
            raise ApiError("ALERT-1001", details={"reason": "unknown_source_or_token"})
        return row

    def _current_session(self) -> Any:
        from backend.shared.persistence import current_session

        session = current_session()
        if session is None:
            raise RuntimeError("AlertService 需在 @transactional 上下文中调用")
        return session

    # ------------------------------------------------------------------ 接收
    @transactional()
    def receive_batch(
        self, source: AlertSource, items: list[dict], *, request_id: str,
        batch_no: str | None = None,
    ) -> dict:
        """批量接收入口（含背压检查；RATE_LIMITED 分支独立事务留痕后抛 429，
        留痕经 REQUIRES_NEW 提交、不受主事务回滚影响）。"""
        session = self._current_session()
        contract = self._load_contract(source.source_id)
        max_batch = min(
            contract.max_batch_size if contract else source.bp_batch_max,
            source.bp_batch_max,
        )
        if len(items) > max_batch:
            self._reject_standalone(
                source.source_id, request_id=request_id, batch_size=len(items),
                result=RESULT_RATE_LIMITED, reason=f"batch_size_exceeded>{max_batch}",
            )
            raise ApiError("ALERT-1029", details={
                "reason": "batch_size_exceeded", "max_batch_size": max_batch,
            })

        return self._receive_inner(
            session, source, items, request_id=request_id, batch_no=batch_no,
            max_batch=max_batch,
        )

    def _receive_inner(
        self, session: Any, source: AlertSource, items: list[dict], *, request_id: str,
        batch_no: str | None, max_batch: int,
    ) -> dict:
        # 来源速率背压：滑动 60s 窗口内已留痕接收请求数 >= rate_limit_per_min → 429
        recent = session.execute(
            text(
                "SELECT count(*) FROM public.alert_receive_log "
                "WHERE source_id = :sid AND received_at > now() - make_interval(secs => 60)"
            ),
            {"sid": source.source_id},
        ).scalar()
        if recent >= source.rate_limit_per_min:
            self._reject_standalone(
                source.source_id, request_id=request_id, batch_size=len(items),
                result=RESULT_RATE_LIMITED, reason=f"rate_exceeded>{source.rate_limit_per_min}/min",
            )
            raise ApiError("ALERT-1029", details={
                "reason": "rate_limit_exceeded",
                "rate_limit_per_min": source.rate_limit_per_min,
                "retry_after_s": 60,
            })

        accepted = duplicate = rejected = 0
        results: list[dict] = []
        now = utcnow()
        for item in items:
            dkey = item.get("delivery_key")
            alert_type = item.get("alert_type")
            # 契约校验（ALERT-1002 口径，逐条 REJECTED 不整批失败）
            if not dkey or not alert_type:
                rejected += 1
                reason = "missing_delivery_key" if not dkey else "missing_alert_type"
                results.append({"delivery_key": dkey, "result": "REJECTED", "reason": reason})
                session.add(AlertReceiveLog(
                    source_id=source.source_id, request_id=request_id,
                    delivery_key=dkey, batch_size=len(items),
                    result=RESULT_REJECTED, reason=reason,
                ))
                continue

            std = _standard_fields(item)
            fp = compute_fingerprint(
                source.source_id, std.get("environment"),
                _asset_key(std.get("asset_ref")), str(alert_type),
                std.get("group_fields"),
            )
            _ = fp  # 指纹在 q.episode 归并侧消费（重算同一函数）；接收侧不落列

            # delivery_key 去重：命中原始行 → DUPLICATE，跳过且不改写原始报文
            existing = session.execute(
                select(AlertDelivery).where(
                    AlertDelivery.source_id == source.source_id,
                    AlertDelivery.delivery_key == str(dkey),
                )
            ).scalar_one_or_none()
            if existing is not None:
                duplicate += 1
                results.append({"delivery_key": dkey, "result": "DUPLICATED", "reason": None})
                session.add(AlertReceiveLog(
                    source_id=source.source_id, request_id=request_id,
                    delivery_key=str(dkey), batch_size=len(items),
                    result=RESULT_DUPLICATE, delivery_id=existing.delivery_id,
                ))
                continue

            captured = item.get("occurred_at")
            if isinstance(captured, str) and captured:
                try:
                    captured = datetime.fromisoformat(captured.replace("Z", "+00:00"))
                except ValueError:
                    captured = None

            # 并发同 delivery_key 竞争（D-1）：SAVEPOINT 内插入，撞
            # ux_alert_delivery_key 唯一冲突 → 回滚 SAVEPOINT 后重读已提交行，
            # 与单线程去重口径一致转 DUPLICATED 幂等回执（不计 accepted）。
            try:
                with session.begin_nested():
                    delivery = AlertDelivery(
                        public_id=new_public_id(),
                        source_id=source.source_id,
                        delivery_key=str(dkey),
                        raw_payload_json=item,
                        standard_fields_json=std,
                        source_captured_at=captured if isinstance(captured, datetime) else None,
                        source_timezone=item.get("source_timezone"),
                        is_recovery=bool(item.get("is_recovery", False)),
                        backfill_flag=bool(item.get("backfill_flag", False)),
                        late_flag=bool(item.get("late_flag", False)),
                        batch_no=batch_no,
                        created_by="ingest",
                    )
                    session.add(delivery)
                    session.flush()
            except Exception:  # noqa: BLE001 —— 唯一冲突：并发对手已写同 delivery_key
                loser = session.execute(
                    select(AlertDelivery).where(
                        AlertDelivery.source_id == source.source_id,
                        AlertDelivery.delivery_key == str(dkey),
                    )
                ).scalar_one_or_none()
                if loser is None:
                    raise
                duplicate += 1
                results.append({
                    "delivery_key": dkey, "result": "DUPLICATED",
                    "reason": "concurrent_duplicate",
                })
                session.add(AlertReceiveLog(
                    source_id=source.source_id, request_id=request_id,
                    delivery_key=str(dkey), batch_size=len(items),
                    result=RESULT_DUPLICATE, delivery_id=loser.delivery_id,
                ))
                continue

            # 原始记录 + 待办同事务写入（02 §4：提交后才返回成功）
            session.add(DeliveryProcessing(
                delivery_id=delivery.delivery_id, processing_state="PENDING",
                created_by="ingest",
            ))
            session.add(AlertReceiveLog(
                source_id=source.source_id, request_id=request_id,
                delivery_key=str(dkey), batch_size=len(items),
                result=RESULT_ACCEPTED, delivery_id=delivery.delivery_id,
            ))
            accepted += 1
            results.append({"delivery_key": dkey, "result": "ACCEPTED", "reason": None})
        _ = now
        return {
            "accepted": accepted, "duplicate": duplicate, "rejected": rejected,
            "request_id": request_id, "results": results,
        }

    @transactional(propagation="REQUIRES_NEW")
    def _reject_standalone(
        self, source_id: int, *, request_id: str, batch_size: int,
        result: str, reason: str,
    ) -> None:
        """429 留痕（REQUIRES_NEW：主事务回滚不影响审计行）。"""
        self._current_session().add(AlertReceiveLog(
            source_id=source_id, request_id=request_id, batch_size=batch_size,
            result=result, reason=reason[:256],
        ))

    def _load_contract(self, source_id: int) -> AlertSourceContract | None:
        return self._current_session().execute(
            select(AlertSourceContract).where(AlertSourceContract.source_id == source_id)
        ).scalar_one_or_none()

    # ------------------------------------------------------------------ 归并（AL-03）
    @transactional()
    def merge_pending_deliveries(
        self, worker_id: str = "q.episode", limit: int = 200,
        lease_s: int = 60,
    ) -> int:
        """领取 PENDING 待办并按指纹 UPSERT 发作；返回处理条数。

        - FOR UPDATE SKIP LOCKED 领取（06 §4.3b），写 locked_by/locked_until；
        - OPEN 活跃发作存在（open_key=fingerprint）→ last_triggered_at/trigger_count+1；
          RECOVERY_PENDING 发作命中触发 → 窗内复发：回 OPEN 且 jitter_count+1（04 §3）；
        - 不存在 → SAVEPOINT 插入新 OPEN（撞 ux_alert_episode_open_key 则回滚
          SAVEPOINT 后重读归并；RECOVERED 是终态、open_key 已 NULL，窗外复发
          一律开新发作，04 §3 冻结，禁"重启本发作"）；
        - 恢复消息（is_recovery）：RECOVERY_PENDING（recovery_deadline_at =
          恢复时间 + 确认窗）；确认窗推进由 beat episode.recovery_confirm_scan；
        - 迟到证据（late_flag）：归并 DONE 后重新置 PENDING（标记
          LATE_EVIDENCE_RECOMPUTE），下一轮仅做事件 evidence_revision 重算标记，
          深度重算留诊断域（DG，05 §2）。
        """
        session = self._current_session()
        now = utcnow()
        rows = session.execute(
            select(DeliveryProcessing)
            .where(DeliveryProcessing.processing_state == "PENDING")
            .order_by(DeliveryProcessing.delivery_id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).scalars().all()
        processed = 0
        for dp in rows:
            delivery = session.get(AlertDelivery, dp.delivery_id)
            if delivery is None:
                dp.processing_state = "FAILED"
                dp.last_error = "delivery_row_missing"
                continue
            dp.locked_by = worker_id
            dp.locked_until = datetime.fromtimestamp(
                now.timestamp() + lease_s, tz=now.tzinfo
            )
            dp.attempts = (dp.attempts or 0) + 1

            # 迟到证据重算标记轮：只做事件 evidence_revision 重算标记，不动计数
            if dp.last_error == LATE_RECOMPUTE_MARKER:
                episode_id = dp.episode_id
                dp.processing_state = "DONE"
                dp.last_error = None
                processed += 1
                if episode_id:
                    self._after_episode_changed(session, episode_id, late_only=True)
                continue

            if delivery.is_recovery:
                self._handle_recovery(session, delivery)
                dp.episode_id = self._episode_id_by_fingerprint(session, delivery)
                dp.processing_state = "DONE"
                dp.last_error = None
                processed += 1
                continue

            fp = _fingerprint_of_delivery(delivery)
            contract = self._load_contract(delivery.source_id)
            confirm_window = contract.recovery_confirm_window_s if contract else 300
            no_recovery_timeout = contract.no_recovery_timeout_s if contract else 86400
            trigger_at = delivery.source_captured_at or delivery.received_at or now
            std = delivery.standard_fields_json or {}

            episode = session.execute(
                select(AlertEpisode)
                .where(AlertEpisode.open_key == fp)
                .with_for_update()
            ).scalar_one_or_none()
            if episode is None:
                episode = self._insert_episode_safe(
                    session, delivery, fp, std, trigger_at, confirm_window,
                    no_recovery_timeout,
                )
            elif episode.status == "RECOVERY_PENDING":
                # 窗内复发（04 §3）：回 OPEN，jitter_count+1，清确认窗
                episode.status = "OPEN"
                episode.jitter_count = (episode.jitter_count or 0) + 1
                episode.last_triggered_at = max(episode.last_triggered_at, trigger_at)
                episode.trigger_count = (episode.trigger_count or 0) + 1
                episode.recovery_received_at = None
                episode.recovery_deadline_at = None
                episode.recovered_reason = None
            else:
                episode.last_triggered_at = max(episode.last_triggered_at, trigger_at)
                episode.trigger_count = (episode.trigger_count or 0) + 1

            dp.episode_id = episode.episode_id
            delivery.episode_id = episode.episode_id
            dp.processing_state = "DONE"
            dp.last_error = None
            processed += 1
            # 归并后回调事件关联 + 状态重算（03 §1.4 步骤 2）
            self._after_episode_changed(session, episode.episode_id)
            # 迟到证据：重新置 PENDING（下一轮只做重算标记），深度重算留 DG
            if delivery.late_flag:
                dp.processing_state = "PENDING"
                dp.last_error = LATE_RECOMPUTE_MARKER
        return processed

    def _episode_id_by_fingerprint(self, session: Any, delivery: AlertDelivery) -> int | None:
        fp = _fingerprint_of_delivery(delivery)
        row = session.execute(
            select(AlertEpisode.episode_id).where(AlertEpisode.open_key == fp)
        ).first()
        return int(row[0]) if row else None

    def _handle_recovery(self, session: Any, delivery: AlertDelivery) -> None:
        """恢复消息（04 §3）：命中活跃发作 → RECOVERY_PENDING（写确认窗）。

        无活跃发作（从未触发/已 RECOVERED/MERGED）：乱序恢复，保存原始投递
        供对账（alert_delivery 已落库），不改写已闭合发作，DONE 返回。
        """
        fp = _fingerprint_of_delivery(delivery)
        episode = session.execute(
            select(AlertEpisode).where(AlertEpisode.open_key == fp).with_for_update()
        ).scalar_one_or_none()
        if episode is None or episode.status not in ("OPEN", "RECOVERY_PENDING"):
            logger.warning(
                "recovery_without_active_episode source=%s delivery_key=%s fp=%s",
                delivery.source_id, delivery.delivery_key, fp,
            )
            return
        recover_at = delivery.source_captured_at or delivery.received_at or utcnow()
        window_s = episode.recovery_confirm_window_s or 300
        episode.status = "RECOVERY_PENDING"
        episode.recovery_received_at = recover_at
        episode.recovery_deadline_at = datetime.fromtimestamp(
            recover_at.timestamp() + window_s, tz=recover_at.tzinfo,
        ) if recover_at.tzinfo else recover_at
        self._after_episode_changed(session, episode.episode_id)

    def _after_episode_changed(
        self, session: Any, episode_id: int, *, late_only: bool = False,
    ) -> None:
        """发作变化后的事件域回调（同事务）：

        - late_only=True：仅事件 evidence_revision+1（迟到证据重算标记，05 §2）；
        - 已关联：on_episode_status_changed（IN-03 守卫量化重算）；
        - 未关联：associate_episode（IN-02 关联规则）。
        """
        from backend.core.modules.incident.service import IncidentService

        svc = IncidentService()
        iid = session.execute(
            text("SELECT incident_id FROM public.alert_episode WHERE episode_id = :eid"),
            {"eid": episode_id},
        ).scalar()
        if late_only:
            if iid:
                svc.bump_evidence_revision(session, int(iid), actor="alert.late_evidence")
            return
        if iid:
            svc.on_episode_status_changed(session, int(iid))
        else:
            svc.associate_episode(session, episode_id)

    def _insert_episode_safe(
        self, session: Any, delivery: AlertDelivery, fp: str, std: dict,
        trigger_at: datetime, confirm_window: int, no_recovery_timeout: int,
    ) -> AlertEpisode:
        """插入新 OPEN 发作；撞并发唯一键（ux_alert_episode_open_key）→
        SAVEPOINT 回滚后重读活跃发作归并（04 §3）。"""
        try:
            with session.begin_nested():
                asset_ref = (delivery.standard_fields_json or {}).get("asset_ref") or {}
                external_key = (
                    asset_ref.get("external_key")
                    if isinstance(asset_ref, dict) else None) or None
                # M4-27：告警按资产键自动归属；无匹配时进待绑定队列，不静默丢弃
                lookup_key = external_key
                hint = "ALERT"
                if isinstance(asset_ref, dict):
                    lookup_key = lookup_key or asset_ref.get("instance") \
                        or asset_ref.get("host") or asset_ref.get("name")
                    hint = str(asset_ref.get("source_type") or "ALERT")
                asset_id = None
                if lookup_key:
                    asset_id = AssetService().resolve_any_source(
                        str(lookup_key),
                        environment=str(std.get("environment") or "default"),
                        raw=asset_ref, source_hint=hint,
                        operator="alert.ingest",
                    )
                episode = AlertEpisode(
                    public_id=new_public_id(),
                    source_id=delivery.source_id,
                    fingerprint=fp,
                    open_key=fp,
                    asset_external_key=external_key or (
                        str(lookup_key) if lookup_key else None),
                    asset_id=asset_id,
                    alert_type=str(std.get("alert_type") or ""),
                    environment=std.get("environment"),
                    status="OPEN",
                    first_triggered_at=trigger_at,
                    last_triggered_at=trigger_at,
                    trigger_count=1,
                    jitter_count=0,
                    recovery_confirm_window_s=confirm_window,
                    no_recovery_deadline_at=datetime.fromtimestamp(
                        trigger_at.timestamp() + no_recovery_timeout, tz=trigger_at.tzinfo,
                    ) if trigger_at.tzinfo else trigger_at,
                    group_fields_json=std.get("group_fields") or {},
                    created_by="episode.merge",
                )
                session.add(episode)
                session.flush()
                return episode
        except Exception:  # noqa: BLE001 —— 唯一冲突：并发对手已建同指纹活跃发作
            # begin_nested 上下文已把 SAVEPOINT 回滚（仅撤销本次插入，外层事务保留）
            episode = session.execute(
                select(AlertEpisode).where(AlertEpisode.open_key == fp).with_for_update()
            ).scalar_one_or_none()
            if episode is None:
                raise
            episode.last_triggered_at = max(episode.last_triggered_at, trigger_at)
            episode.trigger_count = (episode.trigger_count or 0) + 1
            return episode


def new_request_id() -> str:
    """请求留痕 ID：优先透传客户端 X-Request-Id，缺省服务端生成。"""
    return uuid.uuid4().hex
