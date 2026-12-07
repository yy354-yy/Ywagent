"""audit Service 门面（跨模块唯一合法路径：from backend.core.modules.audit.service import ...）。

- AuditRecorder / record / record_standalone：写入侧（同事务 / REQUIRES_NEW）。
- AuditLogService：读取侧（M0 系统配置「操作日志」页；只读分页 + 事件码清单）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from backend.core.modules.audit.models import AuditLog
from backend.core.modules.audit.recorder import AuditRecorder, record, record_standalone

__all__ = [
    "AuditLog", "AuditRecorder", "AuditLogService", "record", "record_standalone",
]


def _row_view(row: AuditLog) -> dict[str, Any]:
    return {
        "log_id": int(row.log_id),
        "event_code": row.event_code,
        "subject_type": row.subject_type,
        "subject_id": row.subject_id,
        "object_type": row.object_type,
        "object_id": row.object_id,
        "detail_json": row.detail_json or {},
        "result": row.result,
        "request_id": row.request_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "created_by": row.created_by,
    }


class AuditLogService:
    """审计日志查询（03 §19 审计检索；仅 audit:read 可达）。"""

    @staticmethod
    def list_logs(
        session: Any, *, event_code: str | None = None,
        object_type: str | None = None, object_id: str | None = None,
        subject_id: str | None = None, created_by: str | None = None,
        result: str | None = None, start: datetime | None = None,
        end: datetime | None = None, page: int = 1, page_size: int = 20,
    ) -> dict[str, Any]:
        """按条件分页，`created_at DESC, log_id DESC` 稳定排序。"""
        conditions = []
        if event_code:
            conditions.append(AuditLog.event_code == event_code)
        if object_type:
            # 历史数据 object_type 大小写混用（MODEL_CONFIG / sys_user），查询按不区分大小写匹配
            conditions.append(func.lower(AuditLog.object_type) == object_type.lower())
        if object_id:
            conditions.append(AuditLog.object_id == object_id)
        if subject_id:
            conditions.append(AuditLog.subject_id == subject_id)
        if created_by:
            conditions.append(AuditLog.created_by == created_by)
        if result:
            conditions.append(AuditLog.result == result)
        if start is not None:
            conditions.append(AuditLog.created_at >= start)
        if end is not None:
            conditions.append(AuditLog.created_at <= end)

        stmt = select(AuditLog)
        count_stmt = select(func.count()).select_from(AuditLog)
        for condition in conditions:
            stmt = stmt.where(condition)
            count_stmt = count_stmt.where(condition)

        total = int(session.execute(count_stmt).scalar_one())
        rows = session.execute(
            stmt.order_by(AuditLog.created_at.desc(), AuditLog.log_id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return {
            "items": [_row_view(row) for row in rows],
            "page": page, "page_size": page_size, "total": total,
        }

    @staticmethod
    def distinct_event_codes(session: Any, *, limit: int = 200) -> list[str]:
        rows = session.execute(
            select(AuditLog.event_code).distinct()
            .order_by(AuditLog.event_code.asc()).limit(limit)
        ).scalars().all()
        return [str(code) for code in rows]
