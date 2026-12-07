"""business/incident：事件关联 / 恢复传播状态机 / 复核（M1-IN-02/03/04；03 §2、04 §4）。

- 关联（IN-02）：associate_episode 按 cluster_fingerprint（默认 source+asset_key
  维度，CLUSTER_DIMENSIONS 可配，M3 配置平台接管）找活跃 incident 关联；
  两个无关联业务（不同指纹）保持独立事件（测试锚点）；角色 ANCHOR=首发作
  /SYMPTOM=后续；关联变化递增 evidence_revision（证据相关变化）。
- 状态机（IN-03）：数据驱动（同 TaskEngine 模式）：STATES + TRANSITIONS 表 +
  守卫量化（∀/∃，04 §4）；MERGED 终态只读，任何变更抛 INC-1004。
- 复核（IN-04）：submit_review 带 expected_revision 走 guarded_update CAS，
  冲突 COMMON-1409（提示重新加载）；review_record 同事务 + 审计。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import select, text

from backend.core.modules.audit.service import AuditRecorder
from backend.core.modules.incident.models import Incident, IncidentAlert, ReviewRecord
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence import next_biz_no
from backend.shared.persistence.base import guarded_update
from backend.shared.persistence.dialects.upsert import upsert

logger = logging.getLogger(__name__)

# 状态集（04 §4；SPLIT 是动作非状态，parent_incident_id 表达，M1 未实现拆分）
ST_ACTIVE = "ACTIVE"
ST_RECOVERING = "RECOVERING"
ST_RECOVERED = "RECOVERED"
ST_CLOSED = "CLOSED"
ST_MERGED = "MERGED"

EP_OPEN = "OPEN"
EP_RECOVERY_PENDING = "RECOVERY_PENDING"
EP_RECOVERED = "RECOVERED"
EP_MERGED = "MERGED"

# 关联簇维度（可配；默认 source+asset_key，M3 配置平台接管）
CLUSTER_DIMENSIONS: tuple[str, ...] = ("source", "asset_key")

ROLE_ANCHOR = "ANCHOR"
ROLE_SYMPTOM = "SYMPTOM"
ROLE_DERIVED = "DERIVED"

# ---------------------------------------------------------------------------
# 数据驱动状态机（同 TaskEngine 模式：迁移表 + 守卫量化注册）
# ---------------------------------------------------------------------------

# 守卫函数注册表：guard 名 → (session, incident_id) -> bool（量化谓词，04 §4）
GUARDS: dict[str, Callable[[Any, int], bool]] = {}

# 迁移表：from → {to: 守卫名}（04 §4 全部合法迁移；表外迁移一律 INC-1004）
TRANSITIONS: dict[str, dict[str, str]] = {
    ST_ACTIVE: {
        ST_RECOVERING: "G_ALL_IN_RECOVERY",       # ∀e∈E: ∈{RECOVERY_PENDING,RECOVERED} 且 ∃RECOVERY_PENDING
        ST_RECOVERED: "G_ALL_RECOVERED",          # ∀e∈E: RECOVERED（同一次回调全部闭合）
        ST_MERGED: "G_MERGED_TARGET",             # 人工合并（M3）
    },
    ST_RECOVERING: {
        ST_RECOVERED: "G_ALL_RECOVERED",
        ST_ACTIVE: "G_ANY_OPEN",                  # ∃e∈E: OPEN
        ST_MERGED: "G_MERGED_TARGET",
    },
    ST_RECOVERED: {
        ST_ACTIVE: "G_NEW_OPEN_EPISODE",          # 新发作(OPEN)关联进来
        ST_CLOSED: "G_AUTO_CLOSE",                # beat incident.auto_close_scan / 人工关闭
        ST_MERGED: "G_MERGED_TARGET",
    },
    ST_CLOSED: {},  # 终态
    ST_MERGED: {},  # 终态，只读
}


def _guard(fn: Callable[[Any, int], bool]) -> Callable[[Any, int], bool]:
    GUARDS[fn.__name__] = fn
    return fn


def _episode_statuses(session: Any, incident_id: int) -> list[str]:
    """E = 事件当前关联发作集合的状态（经 incident_alert 未解除行）。"""
    rows = session.execute(
        text(
            "SELECT ae.status FROM public.incident_alert ia "
            "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
            "WHERE ia.incident_id = :iid"
        ),
        {"iid": incident_id},
    ).scalars().all()
    return list(rows)


@_guard
def G_ALL_IN_RECOVERY(session: Any, incident_id: int) -> bool:
    sts = _episode_statuses(session, incident_id)
    return bool(sts) and all(s in (EP_RECOVERY_PENDING, EP_RECOVERED) for s in sts) \
        and any(s == EP_RECOVERY_PENDING for s in sts)


@_guard
def G_ALL_RECOVERED(session: Any, incident_id: int) -> bool:
    sts = _episode_statuses(session, incident_id)
    return bool(sts) and all(s == EP_RECOVERED for s in sts)


@_guard
def G_ANY_OPEN(session: Any, incident_id: int) -> bool:
    return any(s == EP_OPEN for s in _episode_statuses(session, incident_id))


@_guard
def G_NEW_OPEN_EPISODE(session: Any, incident_id: int) -> bool:
    """RECOVERED → ACTIVE：新发作（OPEN）关联进来（关联时点判定）。"""
    return G_ANY_OPEN(session, incident_id)


@_guard
def G_AUTO_CLOSE(session: Any, incident_id: int) -> bool:
    """RECOVERED → CLOSED：复核完成或超期（M1 简化：仅人工关闭放行）。"""
    row = session.execute(
        select(Incident).where(Incident.incident_id == incident_id)
    ).scalar_one_or_none()
    return row is not None and row.review_status == "REVIEWED"


@_guard
def G_MERGED_TARGET(session: Any, incident_id: int, merged_into: int | None = None) -> bool:
    if merged_into is None or merged_into == incident_id:
        return False
    status = session.scalar(select(Incident.status).where(Incident.incident_id == merged_into))
    return status in (ST_ACTIVE, ST_RECOVERING, ST_RECOVERED)


def cluster_fingerprint_of(source_id: int, asset_key: str | None) -> str:
    """关联簇指纹（默认维度 source+asset_key；CLUSTER_DIMENSIONS 可配）。"""
    dims: dict[str, str] = {"source": str(source_id), "asset_key": asset_key or ""}
    basis = "|".join(d for d in (dims.get(dim, "") for dim in CLUSTER_DIMENSIONS))
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _asset_ref_key(asset_ref: Any) -> str | None:
    """asset_ref → 归一化 asset_key（dict 走紧凑 JSON；标量转 str）。"""
    if asset_ref is None:
        return None
    if isinstance(asset_ref, str):
        return asset_ref
    return json.dumps(asset_ref, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class IncidentService:
    """事件域用例编排（Router 只做校验 + 本 Service 调用）。"""

    # ------------------------------------------------------------- 关联（IN-02）
    def associate_episode(self, session: Any, episode_id: int) -> dict:
        """发作 → 事件关联（q.episode 归并后回调；加入调用方事务）。

        - 按活跃键 cluster_fingerprint 找 ACTIVE/RECOVERING 事件；命中 → SYMPTOM；
          未命中 → 新建事件（biz_no=INC 前缀，next_biz_no）并以本发作为 ANCHOR。
        - RECOVERED 事件有新 OPEN 发作命中 → RECOVERED→ACTIVE（04 §4）。
        - 关联变化：incident.evidence_revision+1（证据相关变化，06 §5.1）。
        """
        ep = session.execute(
            text(
                "SELECT episode_id, source_id, asset_id, environment, incident_id, "
                "first_triggered_at, alert_type, status FROM public.alert_episode "
                "WHERE episode_id = :eid"
            ),
            {"eid": episode_id},
        ).mappings().first()
        if ep is None:
            raise ApiError("COMMON-0404", details={"resource": "alert_episode", "id": episode_id})
        if ep["incident_id"]:
            # 已关联：仅按守卫重算状态（幂等）
            incident = session.execute(
                select(Incident).where(Incident.incident_id == ep["incident_id"]).with_for_update()
            ).scalar_one_or_none()
            if incident is not None:
                self.recompute_from_episodes(session, incident, actor="incident.associate")
            return {"incident_id": ep["incident_id"], "created": False, "role": None}

        cf = self._cluster_key_for_episode(session, episode_id, ep)
        now = utcnow()
        incident = session.execute(
            select(Incident)
            .where(
                Incident.cluster_fingerprint == cf,
                Incident.status.in_([ST_ACTIVE, ST_RECOVERING]),
            )
            .with_for_update()
        ).scalar_one_or_none()

        if incident is None:
            biz = next_biz_no(session, "INC")
            incident = Incident(
                public_id=new_public_id(),
                biz_no=biz,
                status=ST_ACTIVE,
                title=f"{ep['alert_type']} 事件",
                business=None,
                environment=ep["environment"],
                cluster_fingerprint=cf,
                first_alert_at=ep["first_triggered_at"] or now,
                created_by="incident.associate",
            )
            session.add(incident)
            session.flush()
            role = ROLE_ANCHOR
            created = True
        else:
            role = ROLE_SYMPTOM
            created = False
            if incident.status == ST_RECOVERED and ep["status"] == EP_OPEN:
                self.apply_transition(session, incident, ST_ACTIVE, actor="incident.associate")

        link = IncidentAlert(
            incident_id=incident.incident_id,
            alert_episode_id=episode_id,
            role=role,
            linked_by="SYSTEM",
            created_by="incident.associate",
        )
        session.add(link)
        session.execute(
            text("UPDATE public.alert_episode SET incident_id = :iid, updated_at = now(), "
                 "updated_by = 'incident.associate' WHERE episode_id = :eid"),
            {"iid": incident.incident_id, "eid": episode_id},
        )
        # 证据相关变化 → evidence_revision+1（状态迁移才动 revision，06 §5.1）
        session.execute(
            text("UPDATE public.incident SET evidence_revision = evidence_revision + 1, "
                 "updated_at = now(), updated_by = 'incident.associate' WHERE incident_id = :iid"),
            {"iid": incident.incident_id},
        )
        self.recompute_from_episodes(session, incident, actor="incident.associate")
        return {"incident_id": incident.incident_id, "created": created, "role": role}

    # ------------------------------------------------------- 状态机（IN-03）
    def apply_transition(
        self, session: Any, incident: Incident, to_status: str, *, actor: str = "system",
        merged_into: int | None = None,
    ) -> Incident:
        """按数据驱动迁移表执行状态迁移（表外迁移 / MERGED 只读 → INC-1004）。"""
        from_status = incident.status
        if from_status == ST_MERGED:
            raise ApiError("INC-1004", details={"incident_id": incident.incident_id,
                                                "from": from_status, "to": to_status,
                                                "reason": "merged_readonly"})
        guard_name = TRANSITIONS.get(from_status, {}).get(to_status)
        if guard_name is None:
            raise ApiError("INC-1004", details={"incident_id": incident.incident_id,
                                                "from": from_status, "to": to_status,
                                                "reason": "transition_not_allowed"})
        guard = GUARDS.get(guard_name)
        allowed = (G_MERGED_TARGET(session, incident.incident_id, merged_into)
                   if to_status == ST_MERGED else guard is not None and guard(session, incident.incident_id))
        if not allowed:
            raise ApiError("INC-1004", details={"incident_id": incident.incident_id,
                                                "from": from_status, "to": to_status,
                                                "reason": f"guard_failed:{guard_name}"})
        incident.status = to_status
        incident.updated_at = utcnow()
        incident.updated_by = actor
        if to_status == ST_RECOVERED:
            incident.recovered_at = utcnow()
            incident.recovery_deadline_at = None
            incident.cluster_fingerprint = None          # 激活键终态置 NULL（06 §1.1 R1）
        elif to_status == ST_ACTIVE:
            incident.recovered_at = None
            incident.recovery_deadline_at = None
            incident.cluster_fingerprint = self._rebuild_fingerprint(session, incident)
        elif to_status == ST_RECOVERING:
            # 确认窗：取关联发作最早的 recovery_deadline_at（06 §5.1）
            deadline = session.execute(
                text("SELECT min(ae.recovery_deadline_at) FROM public.incident_alert ia "
                     "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
                     "WHERE ia.incident_id = :iid"), {"iid": incident.incident_id},
            ).scalar()
            incident.recovery_deadline_at = deadline
        elif to_status == ST_CLOSED:
            incident.closed_at = utcnow()
            incident.cluster_fingerprint = None
        elif to_status == ST_MERGED:
            incident.merged_into_incident_id = merged_into
            incident.cluster_fingerprint = None
        incident.revision = (incident.revision or 1) + 1   # 状态迁移递增 revision
        AuditRecorder.record(
            session, event_code="incident_transition",
            object_type="incident", object_id=str(incident.incident_id),
            detail={"from": from_status, "to": to_status, "actor": actor},
            created_by=actor,
        )
        return incident

    # ------------------------------------------------------- 人工拆分（IN-05）
    def split_incident(
        self, session: Any, source_ref: str, incident_alert_ids: list[int], *,
        expected_revision: int, reason: str, actor: str,
    ) -> dict:
        """人工拆分（M1-IN-05；07 §2.7、04 §4）：

        - 把选定的 incident_alert 行（发作）从源事件迁到新建事件，源事件按剩余
          发作重算状态；新事件记 parent_incident_id = 源事件（可追溯父子关系）。
        - SPLIT 是动作不是状态；源/子都保留原状态机语义。
        - 并发：expected_revision CAS（冲突 COMMON-1409）；约束不满足 INC-1003。
        - 两侧证据版本：源事件 evidence_revision+1（证据相关变化），子事件从 v1
          起算；源事件复核状态因证据变化回 PENDING。
        - 同事务写审计 incident_split。
        """
        source_id = self.resolve_incident_ref(session, source_ref)
        ids = sorted({int(i) for i in (incident_alert_ids or [])})
        if not ids or not str(reason or "").strip():
            raise ApiError("INC-1003", details={"reason": "invalid_split_request"})
        source = session.execute(
            select(Incident).where(Incident.incident_id == source_id).with_for_update()
        ).scalar_one_or_none()
        if source is None:
            raise ApiError("COMMON-0404", details={"resource": "incident", "ref": source_ref})
        if source.status in (ST_CLOSED, ST_MERGED):
            raise ApiError("INC-1003", details={"reason": "source_terminal",
                                                "status": source.status})
        if int(source.revision) != int(expected_revision):
            raise ApiError("COMMON-1409", details={"current_revision": int(source.revision)})

        links = session.execute(
            select(IncidentAlert)
            .where(IncidentAlert.incident_id == source_id)
            .order_by(IncidentAlert.incident_alert_id)
        ).scalars().all()
        by_id = {int(link.incident_alert_id): link for link in links}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise ApiError("INC-1003", details={"reason": "link_not_in_incident",
                                                "incident_alert_ids": missing})
        if len(ids) >= len(links):
            raise ApiError("INC-1003", details={"reason": "cannot_split_all_episodes"})

        moving = [by_id[i] for i in ids]
        moving_episode_ids = [int(link.alert_episode_id) for link in moving]
        episode_rows = session.execute(
            text(
                "SELECT episode_id, status, first_triggered_at FROM public.alert_episode "
                "WHERE episode_id IN (" + ",".join(str(e) for e in moving_episode_ids) + ")"
            )
        ).mappings().all()
        if len(episode_rows) != len(moving_episode_ids):
            raise ApiError("INC-1003", details={"reason": "episode_missing"})
        statuses = [r["status"] for r in episode_rows]
        if any(s == EP_OPEN for s in statuses):
            child_status = ST_ACTIVE
        elif all(s == EP_RECOVERED for s in statuses):
            child_status = ST_RECOVERED
        else:
            child_status = ST_RECOVERING
        first_alert_at = min(
            (r["first_triggered_at"] for r in episode_rows if r["first_triggered_at"]),
            default=None,
        )

        child = Incident(
            public_id=new_public_id(),
            biz_no=next_biz_no(session, "INC"),
            status=child_status,
            title=f"拆分：{source.title}"[:256],
            business=source.business,
            environment=source.environment,
            # 人工拆分产物不参与自动关联（cluster_fingerprint 唯一约束与源事件冲突）
            cluster_fingerprint=None,
            parent_incident_id=source.incident_id,
            build_id=source.build_id,
            first_alert_at=first_alert_at,
            review_status="PENDING",
            created_by=actor,
            updated_by=actor,
        )
        if child_status == ST_RECOVERED:
            child.recovered_at = utcnow()
        if child_status == ST_RECOVERING:
            child.recovery_deadline_at = session.execute(
                text(
                    "SELECT min(ae.recovery_deadline_at) FROM public.alert_episode ae "
                    "WHERE ae.episode_id IN ("
                    + ",".join(str(e) for e in moving_episode_ids) + ")"
                )
            ).scalar()
        session.add(child)
        session.flush()

        session.execute(
            text("UPDATE public.incident_alert SET incident_id = :child "
                 "WHERE incident_alert_id IN (" + ",".join(str(i) for i in ids) + ")"),
            {"child": child.incident_id},
        )
        session.execute(
            text("UPDATE public.alert_episode SET incident_id = :child, updated_at = now(), "
                 "updated_by = :actor WHERE episode_id IN ("
                 + ",".join(str(e) for e in moving_episode_ids) + ")"),
            {"child": child.incident_id, "actor": actor},
        )
        self._normalize_anchor(session, child.incident_id)
        self._normalize_anchor(session, source.incident_id)

        # 源事件：证据相关变化 + 复核失效 + revision 递增（CAS 已消费）
        source.evidence_revision = int(source.evidence_revision or 1) + 1
        source.revision = int(source.revision or 1) + 1
        source.review_status = "PENDING"
        source.updated_at = utcnow()
        source.updated_by = actor
        session.flush()
        self.recompute_from_episodes(session, source, actor=actor)

        AuditRecorder.record(
            session, event_code="incident_split", object_type="incident",
            object_id=str(source.incident_id), created_by=actor,
            detail={
                "new_incident_id": child.incident_id,
                "new_incident_public_id": child.public_id,
                "moved_incident_alert_ids": ids,
                "moved_episode_ids": moving_episode_ids,
                "reason": reason,
            },
        )
        return {
            "incident_id": source.public_id,
            "status": source.status,
            "revision": source.revision,
            "new_incident_id": child.public_id,
            "new_status": child.status,
            "new_revision": child.revision,
            "parent_incident_id": source.public_id,
        }

    @staticmethod
    def _normalize_anchor(session: Any, incident_id: int) -> None:
        """每个事件恰保留一个 ANCHOR（最早一行）；其余降为 SYMPTOM。"""
        links = session.execute(
            select(IncidentAlert)
            .where(IncidentAlert.incident_id == incident_id)
            .order_by(IncidentAlert.incident_alert_id)
        ).scalars().all()
        if not links:
            return
        anchors = [link for link in links if link.role == ROLE_ANCHOR]
        keep = (anchors[0] if anchors else links[0]).incident_alert_id
        for link in links:
            target = ROLE_ANCHOR if link.incident_alert_id == keep else (
                ROLE_SYMPTOM if link.role == ROLE_ANCHOR else link.role)
            if link.role != target:
                link.role = target

    def merge_incidents(self, session: Any, source_ref: str, target_ref: str, *,
                        expected_revision: int, reason: str, actor: str) -> dict:
        source_id = self.resolve_incident_ref(session, source_ref)
        target_id = self.resolve_incident_ref(session, target_ref)
        if source_id == target_id or not reason.strip():
            raise ApiError("INC-1003", details={"reason": "invalid_merge_request"})
        locked = session.scalars(select(Incident).where(
            Incident.incident_id.in_([source_id, target_id])
        ).order_by(Incident.incident_id).with_for_update()).all()
        incidents = {incident.incident_id: incident for incident in locked}
        if len(incidents) != 2:
            raise ApiError("INC-1003", details={"reason": "incident_missing"})
        source, target = incidents[source_id], incidents[target_id]
        if source.revision != expected_revision:
            raise ApiError("COMMON-1409", details={"current_revision": source.revision})
        if target.status in (ST_CLOSED, ST_MERGED):
            raise ApiError("INC-1003", details={"reason": "target_terminal"})
        self.apply_transition(session, source, ST_MERGED, actor=actor, merged_into=target_id)
        session.flush()
        member_ids = set(session.scalars(select(IncidentAlert.alert_episode_id).where(
            IncidentAlert.incident_id == target_id)).all())
        moved = []
        for link in session.scalars(select(IncidentAlert).where(
            IncidentAlert.incident_id == source_id).order_by(IncidentAlert.incident_alert_id)):
            if link.alert_episode_id in member_ids:
                continue
            role = "SYMPTOM" if link.role == "ANCHOR" and member_ids else link.role
            upsert(session, IncidentAlert, ("incident_id", "alert_episode_id"), {
                "incident_id": target_id, "alert_episode_id": link.alert_episode_id,
                "delivery_id": link.delivery_id, "role": role, "linked_at": utcnow(),
                "linked_by": "MANUAL", "created_at": utcnow(), "created_by": actor,
            })
            member_ids.add(link.alert_episode_id)
            moved.append(link.alert_episode_id)
        if moved:
            target.evidence_revision += 1
            target.revision += 1
            target.updated_at = utcnow()
            target.updated_by = actor
            self.recompute_from_episodes(session, target, actor=actor)
        session.execute(text(
            "UPDATE public.alert_episode SET incident_id = :target, updated_at = now(), updated_by = :actor "
            "WHERE incident_id = :source"
        ), {"target": target_id, "source": source_id, "actor": actor})
        AuditRecorder.record(session, event_code="incident_merge", object_type="incident",
                             object_id=str(source_id), created_by=actor,
                             detail={"target_incident_id": target_id, "reason": reason,
                                     "linked_episode_ids": moved})
        return {"incident_id": source.public_id, "merged_into_incident_id": target.public_id,
                "status": source.status, "revision": source.revision}

    def _cluster_key_for_episode(self, session: Any, episode_id: int, ep: Any) -> str:
        """发作的关联簇键：asset_key 优先取绑定的 asset_id（资产匹配后），
        M1 未匹配时回退该发作首条投递的标准字段 asset_ref（归一化 JSON）；
        均缺省为空串（仅按 source 维度聚合）。"""
        asset_key = str(ep["asset_id"]) if ep["asset_id"] else None
        if asset_key is None:
            row = session.execute(
                text(
                    "SELECT standard_fields_json FROM public.alert_delivery "
                    "WHERE episode_id = :eid AND is_recovery = false "
                    "ORDER BY delivery_id LIMIT 1"
                ),
                {"eid": episode_id},
            ).first()
            if row is not None and row[0]:
                asset_key = _asset_ref_key(row[0].get("asset_ref"))
        return cluster_fingerprint_of(ep["source_id"], asset_key)

    def _rebuild_fingerprint(self, session: Any, incident: Incident) -> str | None:
        """回 ACTIVE 时恢复激活键：取关联发作重算簇指纹。"""
        row = session.execute(
            text(
                "SELECT ia.alert_episode_id, ae.source_id, ae.asset_id "
                "FROM public.incident_alert ia "
                "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
                "WHERE ia.incident_id = :iid ORDER BY ia.incident_alert_id LIMIT 1"
            ),
            {"iid": incident.incident_id},
        ).first()
        if row is None:
            return None
        return self._cluster_key_for_episode(session, int(row[0]), {"source_id": row[1], "asset_id": row[2]})

    def recompute_from_episodes(self, session: Any, incident: Incident, *, actor: str = "system") -> None:
        """发作状态变化回调：按 04 §4 互斥守卫重算目标态并推进。

        量化（互斥三分支）：∃OPEN → ACTIVE；∀RECOVERED → RECOVERED；
        其余（有 RECOVERY_PENDING、无 OPEN）→ RECOVERING。
        """
        sts = _episode_statuses(session, incident.incident_id)
        if not sts:
            return
        if any(s == EP_OPEN for s in sts):
            target = ST_ACTIVE
        elif all(s == EP_RECOVERED for s in sts):
            target = ST_RECOVERED
        else:
            target = ST_RECOVERING
        if incident.status == target:
            return
        self.apply_transition(session, incident, target, actor=actor)

    def on_episode_status_changed(self, session: Any, incident_id: int) -> None:
        """episode 侧回调入口（确认窗推进/复发/超时后调用）。"""
        incident = session.execute(
            select(Incident).where(Incident.incident_id == incident_id).with_for_update()
        ).scalar_one_or_none()
        if incident is None or incident.status == ST_MERGED:
            return
        self.recompute_from_episodes(session, incident, actor="episode.callback")

    # ------------------------------------------------------------- 复核（IN-04）
    def submit_review(
        self, session: Any, incident_id: int, *, reviewer: str, actual_root_cause: str,
        basis: str | None, disposal_result: str | None, expected_revision: int,
        cause_code: str | None = None, created_by: str = "api",
    ) -> ReviewRecord:
        """人工复核：CAS（expected_revision）→ review_record 同事务 + 审计。

        冲突抛 RevisionConflictError（COMMON-1409，提示重新加载）；
        MERGED 只读 → INC-1004。
        """
        incident = session.execute(
            select(Incident).where(Incident.incident_id == incident_id).with_for_update()
        ).scalar_one_or_none()
        if incident is None:
            raise ApiError("COMMON-0404", details={"resource": "incident", "id": incident_id})
        if incident.status == ST_MERGED:
            raise ApiError("INC-1004", details={"incident_id": incident_id,
                                                "reason": "merged_readonly"})
        guarded_update(session, Incident, incident_id, expected_revision,
                       {"review_status": "REVIEWED"})
        record = ReviewRecord(
            incident_id=incident_id,
            reviewer=reviewer,
            actual_root_cause=actual_root_cause,
            cause_code=cause_code,
            basis=basis,
            disposal_result=disposal_result,
            expected_revision=expected_revision,
            created_by=created_by,
        )
        session.add(record)
        AuditRecorder.record(
            session, event_code="incident_review",
            object_type="incident", object_id=str(incident_id),
            detail={"reviewer": reviewer, "expected_revision": expected_revision},
            created_by=created_by,
        )
        session.flush()
        return record

    def bump_evidence_revision(self, session: Any, incident_id: int, *, actor: str = "system") -> None:
        """证据相关变化（迟到证据等）→ evidence_revision+1（驱动诊断重算指纹）。"""
        session.execute(
            text("UPDATE public.incident SET evidence_revision = evidence_revision + 1, "
                 "updated_at = now(), updated_by = :actor WHERE incident_id = :iid"),
            {"iid": incident_id, "actor": actor},
        )

    # ------------------------------------------------------------- 查询（IN-04）
    def list_incidents(
        self, session: Any, *, status: str | None = None, business: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> dict:
        """分页查询（filter status/business）。"""
        cond = ["1=1"]
        params: dict[str, Any] = {}
        if status:
            cond.append("status = :status")
            params["status"] = status
        if business:
            cond.append("business = :business")
            params["business"] = business
        where = " AND ".join(cond)
        total = session.execute(
            text(f"SELECT count(*) FROM public.incident WHERE {where}"), params
        ).scalar()
        rows = session.execute(
            text(
                f"SELECT incident_id, public_id, biz_no, status, revision, "
                f"evidence_revision, review_status, business, environment, title, "
                f"first_alert_at, recovered_at, cluster_fingerprint "
                f"FROM public.incident WHERE {where} "
                f"ORDER BY incident_id DESC LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": page_size, "off": (page - 1) * page_size},
        ).mappings().all()
        return {"total": int(total or 0), "page": page, "page_size": page_size,
                "items": [dict(r) for r in rows]}

    def list_review_cases(
        self, session: Any, *, keyword: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> dict:
        """已复核案例分页（M3-04 知识入库下拉；review_record ⋈ incident）。"""
        cond = ["1=1"]
        params: dict[str, Any] = {}
        if keyword and keyword.strip():
            cond.append(
                "(i.title ILIKE :kw OR i.biz_no ILIKE :kw OR r.actual_root_cause ILIKE :kw)"
            )
            params["kw"] = f"%{keyword.strip()}%"
        where = " AND ".join(cond)
        base = (
            "FROM public.review_record r JOIN public.incident i "
            "ON i.incident_id = r.incident_id"
        )
        total = session.execute(
            text(f"SELECT count(*) {base} WHERE {where}"), params
        ).scalar()
        rows = session.execute(
            text(
                "SELECT r.review_id, r.reviewer, r.actual_root_cause, r.cause_code, "
                f"r.created_at, r.incident_id, i.public_id AS incident_public_id, "
                f"i.biz_no, i.title, i.business, i.environment {base} "
                f"WHERE {where} ORDER BY r.review_id DESC LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": page_size, "off": (page - 1) * page_size},
        ).mappings().all()
        return {"total": int(total or 0), "page": page, "page_size": page_size,
                "items": [dict(r) for r in rows]}

    def get_incident(self, session: Any, incident_id: int) -> dict:
        """详情：事件 + 发作列表（含各发作最新状态）。"""
        incident = session.execute(
            select(Incident).where(Incident.incident_id == incident_id)
        ).scalar_one_or_none()
        if incident is None:
            raise ApiError("COMMON-0404", details={"resource": "incident", "id": incident_id})
        episodes = session.execute(
            text(
                "SELECT ia.incident_alert_id, ae.episode_id, ae.public_id, ae.status, "
                "ae.alert_type, ae.environment, ae.first_triggered_at, ae.last_triggered_at, "
                "ae.trigger_count, ae.jitter_count, ae.recovered_at, ia.role "
                "FROM public.incident_alert ia "
                "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
                "WHERE ia.incident_id = :iid ORDER BY ia.incident_alert_id"
            ),
            {"iid": incident_id},
        ).mappings().all()
        reviews = session.execute(
            text(
                "SELECT review_id, reviewer, actual_root_cause, basis, disposal_result, "
                "created_at FROM public.review_record WHERE incident_id = :iid "
                "ORDER BY review_id DESC"
            ),
            {"iid": incident_id},
        ).mappings().all()
        children = session.execute(
            text(
                "SELECT public_id, biz_no, status, revision FROM public.incident "
                "WHERE parent_incident_id = :iid ORDER BY incident_id"
            ),
            {"iid": incident_id},
        ).mappings().all()
        parent_public_id = None
        if incident.parent_incident_id:
            parent_public_id = session.scalar(
                text("SELECT public_id FROM public.incident WHERE incident_id = :pid"),
                {"pid": incident.parent_incident_id},
            )
        return {
            "incident_id": incident.incident_id,
            "public_id": incident.public_id,
            "biz_no": incident.biz_no,
            "status": incident.status,
            "revision": incident.revision,
            "evidence_revision": incident.evidence_revision,
            "review_status": incident.review_status,
            "business": incident.business,
            "environment": incident.environment,
            "title": incident.title,
            "first_alert_at": incident.first_alert_at,
            "recovered_at": incident.recovered_at,
            "parent_incident_id": parent_public_id,
            "split_children": [dict(r) for r in children],
            "episodes": [dict(r) for r in episodes],
            "reviews": [dict(r) for r in reviews],
        }

    def resolve_incident_ref(self, session: Any, ref: str) -> int:
        """路由引用解析：数字 ID / public_id / biz_no 均可。"""
        if ref.isdigit():
            return int(ref)
        row = session.execute(
            text("SELECT incident_id FROM public.incident "
                 "WHERE public_id = :ref OR biz_no = :ref"),
            {"ref": ref},
        ).first()
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "incident", "ref": ref})
        return int(row[0])

    def count_open_by_build(self, session: Any, build_id: int) -> int:
        """未结事件引用数（图谱旧版本清理引用检查，M3-03；跨模块只经本方法）。"""
        return int(session.execute(
            text("SELECT count(*) FROM public.incident "
                 "WHERE build_id = :bid AND status NOT IN ('CLOSED', 'CANCELLED')"),
            {"bid": int(build_id)},
        ).scalar_one())

    def get_review_case(self, session: Any, review_id: int) -> dict:
        """已复核案例读取（M3-04 知识入库；跨模块只经本方法）。"""
        row = session.execute(
            text(
                "SELECT r.review_id, r.reviewer, r.actual_root_cause, r.cause_code, "
                "r.basis, r.disposal_result, r.created_at, r.incident_id, "
                "i.public_id AS incident_public_id, i.biz_no, i.title, "
                "i.business, i.environment, i.status AS incident_status "
                "FROM public.review_record r JOIN public.incident i "
                "ON i.incident_id = r.incident_id WHERE r.review_id = :rid"
            ),
            {"rid": int(review_id)},
        ).mappings().first()
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "review_record",
                                                   "review_id": int(review_id)})
        return dict(row)


def recompute_incident_for_episode(session: Any, episode_id: int) -> None:
    """模块间入口（alert 归并侧回调）：按发作所属事件重算状态。"""
    from backend.shared.persistence.base import current_session  # noqa: F401

    iid = session.execute(
        text("SELECT incident_id FROM public.alert_episode WHERE episode_id = :eid"),
        {"eid": episode_id},
    ).scalar()
    if iid:
        IncidentService().on_episode_status_changed(session, int(iid))
