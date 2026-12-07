"""release 域 Service（M1-RL-01；06 §10、方案 §4.3、04 §6 P1-19）。

统一发布机制：release_record 记不可变版本快照（READY→PUBLISHED），
release_active_pointer 记"线上用哪个版本"的唯一权威指针，
release_activation_history 记每一次 PUBLISH/ROLLBACK/OFFLINE（只增不改）。

- activate：同一事务内 置 PUBLISHED + 指针切换 + 激活历史一条（方案 §4.3）；
  同对象其余 PUBLISHED 记录置 SUPERSEDED。
- rollback：新增 ROLLBACK 历史一条 + 指针切回目标版本，不改任何历史记录。
- active_release_id：读活动指针。

Router / 其他模块只经本类（AGENTS.md 原则 6）。错误码 REL-1001/REL-1002。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from backend.core.modules.audit.service import record
from backend.core.modules.release.models import (
    ReleaseActivationHistory,
    ReleaseActivePointer,
    ReleaseRecord,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional

OBJECT_TYPES: tuple[str, ...] = ("GRAPH", "RULE", "ASSISTANT")

ST_READY = "READY"
ST_PUBLISHED = "PUBLISHED"
ST_SUPERSEDED = "SUPERSEDED"

OP_PUBLISH = "PUBLISH"
OP_ROLLBACK = "ROLLBACK"
OP_OFFLINE = "OFFLINE"

EVT_ACTIVATED = "release_activated"
EVT_ROLLED_BACK = "release_rolled_back"


def _current() -> Any:
    session = current_session()
    if session is None:
        raise RuntimeError("ReleaseService 需在 @transactional 上下文中调用")
    return session


class ReleaseService:
    """统一发布 Service（发布机制只有一套，P1-11/P1-19）。"""

    # ------------------------------------------------------------ 创建快照
    @transactional()
    def create_release(self, object_type: str, object_ref: str, snapshot: dict, *,
                       operator: str = "system", biz_no: str | None = None) -> dict:
        """登记一个 READY 快照（不激活）；version 按 (object_type, object_ref) 自增。"""
        session = _current()
        if object_type not in OBJECT_TYPES:
            raise ApiError("REL-1001", details={"reason": f"unknown_object_type:{object_type}"})
        next_version = int(session.execute(
            select(ReleaseRecord.version)
            .where(ReleaseRecord.object_type == object_type,
                   ReleaseRecord.object_ref == object_ref)
            .order_by(ReleaseRecord.version.desc()).limit(1)
        ).scalar_one_or_none() or 0) + 1
        rel = ReleaseRecord(
            public_id=new_public_id(),
            biz_no=biz_no,
            object_type=object_type,
            object_ref=object_ref,
            version=next_version,
            snapshot_json=snapshot,
            status=ST_READY,
            created_by=operator,
            updated_by=operator,
        )
        session.add(rel)
        session.flush()
        return {"release_id": int(rel.release_id), "public_id": rel.public_id,
                "version": next_version, "status": rel.status}

    # ------------------------------------------------------------ 激活
    @transactional()
    def activate(self, object_type: str, object_ref: str, release_id: int, *,
                 operator: str = "system") -> dict:
        """READY → PUBLISHED + 指针切换 + 激活历史一条（同事务，方案 §4.3）。"""
        session = _current()
        rel = self._release_or_401(session, int(release_id))
        if rel.object_type != object_type or rel.object_ref != object_ref:
            raise ApiError("REL-1001", details={
                "reason": "object_mismatch",
                "release_object": f"{rel.object_type}:{rel.object_ref}",
                "asked_object": f"{object_type}:{object_ref}",
            })
        if rel.status == ST_PUBLISHED:
            # 幂等激活（同版本重复激活 = 空操作 + 新历史不写）
            active = self.active_release_id(object_type, object_ref)
            if active == int(release_id):
                return {"release_id": int(release_id), "status": rel.status,
                        "activated_at": (rel.published_at or utcnow()).isoformat()}
        if rel.status != ST_READY:
            raise ApiError("REL-1002", details={
                "reason": f"status={rel.status}", "release_id": int(release_id)})

        now = utcnow()
        # 同对象其余 PUBLISHED → SUPERSEDED（投影不落指针，只记生命周期）
        for other in session.execute(
            select(ReleaseRecord).where(
                ReleaseRecord.object_type == object_type,
                ReleaseRecord.object_ref == object_ref,
                ReleaseRecord.status == ST_PUBLISHED,
            )
        ).scalars():
            other.status = ST_SUPERSEDED
            other.updated_at = now
            other.updated_by = operator

        rel.status = ST_PUBLISHED
        rel.published_at = now
        rel.published_by = operator
        rel.updated_at = now
        rel.updated_by = operator

        pointer = self._pointer_of(session, object_type, object_ref)
        if pointer is None:
            pointer = ReleaseActivePointer(
                object_type=object_type, object_ref=object_ref,
                release_id=int(release_id), activated_at=now,
                created_by=operator, updated_by=operator,
            )
            session.add(pointer)
        else:
            pointer.release_id = int(release_id)
            pointer.activated_at = now
            pointer.updated_at = now
            pointer.updated_by = operator
        session.flush()

        history = ReleaseActivationHistory(
            public_id=new_public_id(),
            object_type=object_type, object_ref=object_ref,
            release_id=int(release_id), operation_type=OP_PUBLISH,
            operator=operator, activated_at=now,
            created_by=operator, updated_by=operator,
        )
        session.add(history)
        session.flush()

        record(
            session,
            event_code=EVT_ACTIVATED,
            subject_type="RELEASE",
            subject_id=rel.public_id,
            object_type="release_active_pointer",
            object_id=f"{object_type}:{object_ref}",
            detail={"release_id": int(release_id), "version": int(rel.version),
                    "operation_type": OP_PUBLISH, "operator": operator},
            created_by=operator,
        )
        return {"release_id": int(release_id), "public_id": rel.public_id,
                "version": int(rel.version), "status": rel.status,
                "activated_at": now.isoformat()}

    # ------------------------------------------------------------ 回滚
    @transactional()
    def rollback(self, object_type: str, object_ref: str, to_release_id: int, *,
                 operator: str = "system") -> dict:
        """回滚 = 新增 ROLLBACK 历史 + 指针切回目标版本；不改任何历史记录（方案 §4.3）。"""
        session = _current()
        target = self._release_or_401(session, int(to_release_id))
        if target.object_type != object_type or target.object_ref != object_ref:
            raise ApiError("REL-1001", details={
                "reason": "object_mismatch",
                "release_object": f"{target.object_type}:{target.object_ref}",
                "asked_object": f"{object_type}:{object_ref}",
            })
        current_active = self.active_release_id(object_type, object_ref)
        if current_active is None:
            raise ApiError("REL-1002", details={"reason": "no_active_release"})
        if current_active == int(to_release_id):
            raise ApiError("REL-1002", details={"reason": "already_active",
                                                "release_id": int(to_release_id)})

        now = utcnow()
        pointer = self._pointer_of(session, object_type, object_ref)
        if pointer is None:  # 防御：activate 保证了存在
            raise ApiError("REL-1002", details={"reason": "pointer_missing"})
        pointer.release_id = int(to_release_id)
        pointer.activated_at = now
        pointer.updated_at = now
        pointer.updated_by = operator
        session.flush()

        history = ReleaseActivationHistory(
            public_id=new_public_id(),
            object_type=object_type, object_ref=object_ref,
            release_id=int(to_release_id), operation_type=OP_ROLLBACK,
            operator=operator, activated_at=now,
            created_by=operator, updated_by=operator,
        )
        session.add(history)
        session.flush()

        record(
            session,
            event_code=EVT_ROLLED_BACK,
            subject_type="RELEASE",
            subject_id=target.public_id,
            object_type="release_active_pointer",
            object_id=f"{object_type}:{object_ref}",
            detail={"from_release_id": int(current_active),
                    "to_release_id": int(to_release_id), "operator": operator},
            created_by=operator,
        )
        return {"object_type": object_type, "object_ref": object_ref,
                "active_release_id": int(to_release_id),
                "previous_release_id": int(current_active),
                "operation_type": OP_ROLLBACK, "activated_at": now.isoformat()}

    # ------------------------------------------------------------ 查询
    @transactional()
    def active_release_id(self, object_type: str, object_ref: str) -> int | None:
        """读活动指针（无活动版本返回 None）。"""
        session = _current()
        pointer = self._pointer_of(session, object_type, object_ref)
        return int(pointer.release_id) if pointer is not None else None

    @transactional()
    def latest_pointer(self, object_type: str) -> dict | None:
        """取指定对象类型最近激活的指针（topology active_build_id 查询通道）。"""
        session = _current()
        pointer = session.execute(
            select(ReleaseActivePointer)
            .where(ReleaseActivePointer.object_type == object_type)
            .order_by(ReleaseActivePointer.activated_at.desc(),
                      ReleaseActivePointer.pointer_id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if pointer is None:
            return None
        return {"release_id": int(pointer.release_id),
                "object_type": pointer.object_type,
                "object_ref": pointer.object_ref,
                "activated_at": pointer.activated_at.isoformat()}

    @transactional()
    def get_release(self, release_id: int) -> dict:
        session = _current()
        rel = self._release_or_401(session, int(release_id))
        return {
            "release_id": int(rel.release_id), "public_id": rel.public_id,
            "object_type": rel.object_type, "object_ref": rel.object_ref,
            "version": int(rel.version), "status": rel.status,
            "snapshot_json": rel.snapshot_json,
            "published_at": rel.published_at.isoformat() if rel.published_at else None,
            "published_by": rel.published_by,
        }

    @transactional()
    def list_releases(self, object_type: str, object_ref: str) -> list[dict]:
        """某对象的历史快照列表（新版本在前；M3-05 配置发布页）。"""
        if object_type not in OBJECT_TYPES:
            raise ApiError("REL-1001", details={
                "reason": f"unknown_object_type:{object_type}"})
        session = _current()
        rows = session.execute(
            select(ReleaseRecord).where(
                ReleaseRecord.object_type == object_type,
                ReleaseRecord.object_ref == object_ref,
            ).order_by(ReleaseRecord.version.desc())
        ).scalars().all()
        active_id = self.active_release_id(object_type, object_ref)
        return [{
            "release_id": int(rel.release_id), "public_id": rel.public_id,
            "version": int(rel.version), "status": rel.status,
            "is_active": int(rel.release_id) == active_id,
            "published_at": rel.published_at.isoformat() if rel.published_at else None,
            "published_by": rel.published_by,
            "created_at": rel.created_at.isoformat() if rel.created_at else None,
        } for rel in rows]

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _release_or_401(session: Any, release_id: int) -> ReleaseRecord:
        rel = session.get(ReleaseRecord, release_id)
        if rel is None:
            raise ApiError("REL-1001", details={"reason": "release_not_found",
                                                "release_id": release_id})
        return rel

    @staticmethod
    def _pointer_of(session: Any, object_type: str, object_ref: str) -> ReleaseActivePointer | None:
        return session.execute(
            select(ReleaseActivePointer).where(
                ReleaseActivePointer.object_type == object_type,
                ReleaseActivePointer.object_ref == object_ref,
            )
        ).scalar_one_or_none()
