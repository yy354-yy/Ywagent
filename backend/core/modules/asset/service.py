"""asset 域 Service（M1-AS-01；06 §9、方案 §4.2 资产映射）。

- resolve_asset：按 (source_type, external_key, environment) 唯一命中返回 asset_id；
  MULTI/ZERO → 写 asset_match_pending 待人工绑定并返回 None（方案 §4.2：
  多匹配及零匹配保留告警并提示人工确认）。
- register_asset：登记资产与跨源别名（UX(source_type, external_key, environment)）。

Router / 其他模块只经本类（AGENTS.md 原则 6）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select

from backend.core.modules.asset.models import (
    ASSET_TYPES,
    Asset,
    AssetAlias,
    AssetMatchPending,
)
from backend.core.modules.audit.service import record
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional


def _current() -> Any:
    session = current_session()
    if session is None:
        raise RuntimeError("AssetService 需在 @transactional 上下文中调用")
    return session


# M4-27 资产发现渠道（origin）；MANUAL 表示人工登记/修正
ASSET_ORIGINS: tuple[str, ...] = ("PROBE", "DATASOURCE", "ALERT", "CMDB", "MANUAL")


class AssetService:
    """资产登记与映射 Service。"""

    # ------------------------------------------------------------ 只读访问器
    def list_assets(
        self, session: Any, *, keyword: str | None = None,
        asset_type: str | None = None, status: str | None = None,
        origin: str | None = None,
        page: int = 1, page_size: int = 50,
    ) -> dict:
        """资产列表（配置页选择器用）：按 id 倒序，支持名称/ID/外部键模糊搜索。"""
        cond = []
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            cond.append(or_(Asset.name.ilike(like),
                            Asset.public_id.ilike(like),
                            Asset.external_key.ilike(like)))
        if asset_type:
            cond.append(Asset.asset_type == str(asset_type))
        if status:
            cond.append(Asset.status == str(status))
        if origin:
            cond.append(Asset.origin == str(origin))
        total = int(session.execute(
            select(func.count(Asset.asset_id)).where(*cond)
        ).scalar_one())
        rows = session.execute(
            select(Asset).where(*cond).order_by(Asset.asset_id.desc())
            .limit(int(page_size)).offset((int(page) - 1) * int(page_size))
        ).scalars().all()
        return {
            "page": int(page), "page_size": int(page_size), "total": total,
            "items": [self._view(a) for a in rows],
        }

    def list_ids_by_scope(self, session: Any, *, environment: str | None = None,
                          business: str | None = None) -> list[int]:
        """按 scope（环境/业务）取启用资产 ID 清单（M3-06 缺席评估覆盖资产）。"""
        stmt = select(Asset.asset_id).where(Asset.status == "ACTIVE")
        if environment:
            stmt = stmt.where(Asset.environment == str(environment))
        if business:
            stmt = stmt.where(Asset.business == str(business))
        return [int(x) for x in session.execute(
            stmt.order_by(Asset.asset_id)).scalars().all()]

    def filter_active_ids(self, session: Any, asset_ids: list[int]) -> list[int]:
        """显式资产清单 ∩ ACTIVE（M4-05 风险指标 asset_scope 用）。"""
        ids = [int(a) for a in asset_ids if int(a) > 0]
        if not ids:
            return []
        rows = session.execute(
            select(Asset.asset_id)
            .where(Asset.asset_id.in_(ids), Asset.status == "ACTIVE")
            .order_by(Asset.asset_id)
        ).scalars().all()
        return [int(x) for x in rows]

    # ------------------------------------------------------------ 登记
    @transactional()
    def register_asset(
        self, asset_type: str, name: str, source_type: str, external_key: str, *,
        environment: str = "default", business: str | None = None,
        managed_by: str | None = None, located_in: str | None = None,
        aliases: list[str] | None = None, build_id: int | None = None,
        origin: str = "MANUAL",
        operator: str = "system",
    ) -> dict:
        """登记资产（asset_type 限首期六类，方案 §4.1）+ 跨源别名。"""
        session = _current()
        if asset_type not in ASSET_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": "asset_type", "reason": f"not_in_first_six:{asset_type}"})
        existing = session.execute(
            select(Asset).where(
                Asset.source_type == source_type,
                Asset.external_key == external_key,
                Asset.environment == environment,
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ApiError("COMMON-0409", details={
                "reason": "asset_already_exists",
                "asset_id": int(existing.asset_id)})
        asset = Asset(
            public_id=new_public_id(),
            asset_type=asset_type, name=name,
            environment=environment, business=business,
            source_type=source_type, external_key=external_key,
            status="ACTIVE", managed_by=managed_by, located_in=located_in,
            build_id=build_id, origin=origin,
            created_by=operator, updated_by=operator,
        )
        session.add(asset)
        session.flush()
        for alias in aliases or []:
            self._add_alias(session, int(asset.asset_id), alias, source_type, operator)
        return self._view(asset)

    # ------------------------------------------------------------ 自动发现（M4-27）
    @transactional()
    def ingest_discovered(
        self, *, asset_type: str, name: str, source_type: str, external_key: str,
        environment: str = "default", origin: str = "PROBE",
        attrs: dict | None = None, business: str | None = None,
        managed_by: str | None = None, located_in: str | None = None,
        seen_at: Any = None, operator: str = "discovery",
    ) -> dict:
        """数据源自动上报资产：存在则增量更新，不存在则建立；人工锁定字段不覆盖。

        - 同一 (source_type, external_key, environment) 或该来源下的别名 → 同一资产；
        - 其他来源已登记同键资产时挂别名复用，避免探针/CMDB 各建一条；
        - `last_seen_at` 每 60 秒最多写一次，降低心跳期写入压力。
        """
        session = _current()
        key = str(external_key or "").strip()
        src = str(source_type or "").strip().upper()
        if not key or not src:
            raise ApiError("COMMON-0422", details={
                "field": "external_key", "reason": "required"})
        if asset_type not in ASSET_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": "asset_type", "reason": f"not_in_first_six:{asset_type}"})
        env = str(environment or "default").strip() or "default"
        now = seen_at or utcnow()

        asset = self._find_for_ingest(session, src, key, env, operator=operator)
        if asset is None:
            asset = Asset(
                public_id=new_public_id(), asset_type=asset_type,
                name=str(name or key).strip() or key, environment=env,
                business=business, source_type=src, external_key=key,
                status="ACTIVE", managed_by=managed_by, located_in=located_in,
                origin=origin if origin in ASSET_ORIGINS else "MANUAL",
                attrs_json=dict(attrs or {}), last_seen_at=now,
                created_by=operator, updated_by=operator,
            )
            session.add(asset)
            session.flush()
            record(
                session, event_code="asset_discovered", subject_type="ASSET",
                subject_id=asset.public_id, object_type="asset",
                object_id=str(asset.asset_id),
                detail={"origin": asset.origin, "asset_type": asset_type,
                        "source_type": src, "external_key": key},
                created_by=operator,
            )
            return self._view(asset)

        locked = set(asset.locked_fields_json or [])
        changed: list[str] = []
        if name and "name" not in locked and asset.name != str(name).strip():
            asset.name = str(name).strip()
            changed.append("name")
        for field, value in (("business", business), ("managed_by", managed_by),
                             ("located_in", located_in)):
            if value is not None and field not in locked \
                    and getattr(asset, field) != value:
                setattr(asset, field, value)
                changed.append(field)
        if "environment" not in locked and asset.environment != env:
            dup = session.execute(
                select(Asset).where(
                    Asset.source_type == asset.source_type,
                    Asset.external_key == asset.external_key,
                    Asset.environment == env,
                    Asset.asset_id != asset.asset_id,
                )
            ).scalar_one_or_none()
            if dup is None:
                asset.environment = env
                changed.append("environment")
        if attrs:
            merged = dict(asset.attrs_json or {})
            merged.update({k: v for k, v in attrs.items() if v is not None})
            if merged != (asset.attrs_json or {}):
                asset.attrs_json = merged
                changed.append("attrs")
        if origin in ASSET_ORIGINS and not asset.origin:
            asset.origin = origin
            changed.append("origin")

        need_seen = True
        if asset.last_seen_at is not None and now.tzinfo is not None \
                and asset.last_seen_at.tzinfo is not None:
            need_seen = (now - asset.last_seen_at).total_seconds() >= 60
        if changed or need_seen:
            if need_seen:
                asset.last_seen_at = now
            asset.updated_at = now
            asset.updated_by = operator
            if changed:
                record(
                    session, event_code="asset_auto_updated", subject_type="ASSET",
                    subject_id=asset.public_id, object_type="asset",
                    object_id=str(asset.asset_id),
                    detail={"origin": origin, "fields": sorted(changed)},
                    created_by=operator,
                )
        return self._view(asset)

    @transactional()
    def update_asset(
        self, asset_id: int, values: dict, *, operator: str = "api",
        unlock: bool = False,
    ) -> dict:
        """人工修正资产：写入的字段记入 locked_fields_json，自动同步不再覆盖。"""
        session = _current()
        asset = session.get(Asset, int(asset_id))
        if asset is None:
            raise ApiError("COMMON-0404", details={"asset_id": int(asset_id)})
        allowed = {"name", "asset_type", "environment", "business",
                   "managed_by", "located_in", "status"}
        patch = {k: v for k, v in (values or {}).items() if k in allowed}
        if not patch and not unlock:
            raise ApiError("COMMON-0422", details={"field": "values", "reason": "empty"})
        if "asset_type" in patch and patch["asset_type"] not in ASSET_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": "asset_type", "reason": f"not_in_first_six:{patch['asset_type']}"})
        if "name" in patch and not str(patch["name"]).strip():
            raise ApiError("COMMON-0422", details={"field": "name", "reason": "required"})
        if "status" in patch and patch["status"] not in ("ACTIVE", "DISABLED"):
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": ["ACTIVE", "DISABLED"]})
        env = str(patch.get("environment") or asset.environment)
        if "environment" in patch and env != asset.environment:
            dup = session.execute(
                select(Asset).where(
                    Asset.source_type == asset.source_type,
                    Asset.external_key == asset.external_key,
                    Asset.environment == env,
                    Asset.asset_id != asset.asset_id,
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise ApiError("COMMON-0409", details={
                    "reason": "asset_environment_conflict",
                    "asset_id": int(dup.asset_id)})
        for field, value in patch.items():
            setattr(asset, field, str(value).strip() if field == "name" else value)
        locked = set(asset.locked_fields_json or [])
        if unlock:
            locked = set()
        else:
            locked |= set(patch)
        asset.locked_fields_json = sorted(locked) or None
        asset.updated_at = utcnow()
        asset.updated_by = operator
        asset.revision = int(asset.revision or 1) + 1
        record(
            session, event_code="asset_manual_override", subject_type="ASSET",
            subject_id=asset.public_id, object_type="asset",
            object_id=str(asset.asset_id),
            detail={"fields": sorted(patch), "unlock": bool(unlock)},
            created_by=operator,
        )
        return self._view(asset)

    @transactional()
    def resolve_any_source(
        self, external_key: str, *, environment: str = "default",
        raw: Any = None, source_hint: str = "ALERT",
        operator: str = "alert.ingest",
    ) -> int | None:
        """跨来源解析（告警接入用）：唯一命中返回 asset_id，否则进待绑定队列。

        与 resolve_asset 的区别：不要求先知道 source_type，按外部键/别名
        在所有已登记资产中找；ZERO/MULTI 只保留一条 PENDING，避免重复刷队列。
        """
        session = _current()
        key = str(external_key or "").strip()
        if not key:
            return None
        env = str(environment or "default").strip() or "default"
        hits: set[int] = set()
        rows = session.execute(
            select(Asset.asset_id).where(
                Asset.external_key == key, Asset.environment == env,
                Asset.status == "ACTIVE",
            )
        ).scalars().all()
        hits.update(int(x) for x in rows)
        alias_rows = session.execute(
            select(AssetAlias.asset_id).where(AssetAlias.alias == key)
        ).scalars().all()
        for asset_id in alias_rows:
            asset = session.get(Asset, int(asset_id))
            if asset is not None and asset.environment == env \
                    and asset.status == "ACTIVE":
                hits.add(int(asset.asset_id))
        if len(hits) == 1:
            return hits.pop()
        reason = "MULTI" if len(hits) > 1 else "ZERO"
        exists = session.execute(
            select(AssetMatchPending).where(
                AssetMatchPending.source_type == source_hint,
                AssetMatchPending.external_key == key,
                AssetMatchPending.environment == env,
                AssetMatchPending.status == "PENDING",
            )
        ).scalar_one_or_none()
        if exists is None:
            session.add(AssetMatchPending(
                source_type=source_hint, external_key=key,
                environment=env, raw_json=raw if isinstance(raw, dict) else None,
                reason=reason, status="PENDING",
                created_by=operator, updated_by=operator,
            ))
            session.flush()
        return None

    def _find_for_ingest(
        self, session: Any, source_type: str, key: str, env: str, *,
        operator: str,
    ) -> Asset | None:
        """自动发现的归并查找：精确键 → 同来源别名 → 跨来源同键（挂别名复用）。"""
        exact = session.execute(
            select(Asset).where(
                Asset.source_type == source_type,
                Asset.external_key == key,
                Asset.environment == env,
            )
        ).scalar_one_or_none()
        if exact is not None:
            return exact
        for row in session.execute(
            select(AssetAlias).where(
                AssetAlias.source_type == source_type, AssetAlias.alias == key,
            )
        ).scalars().all():
            asset = session.get(Asset, int(row.asset_id))
            if asset is not None and asset.environment == env \
                    and asset.status == "ACTIVE":
                return asset
        # 同一来源同一键只应有一个对象：环境从 default 变成上报值时归并（探针注册→首次心跳）
        same_source = session.execute(
            select(Asset).where(
                Asset.source_type == source_type, Asset.external_key == key,
                Asset.status == "ACTIVE",
            ).order_by(Asset.asset_id)
        ).scalars().all()
        if len(same_source) == 1:
            return same_source[0]
        same = session.execute(
            select(Asset).where(
                Asset.external_key == key, Asset.environment == env,
                Asset.status == "ACTIVE",
            ).order_by(Asset.asset_id)
        ).scalars().all()
        if not same:
            return None
        target = same[0]
        if len(same) > 1:
            record(
                session, event_code="asset_discovery_ambiguous", subject_type="ASSET",
                subject_id=target.public_id, object_type="asset",
                object_id=str(target.asset_id),
                detail={"external_key": key, "environment": env,
                        "candidates": [int(a.asset_id) for a in same]},
                created_by=operator,
            )
        existing_alias = session.execute(
            select(AssetAlias).where(
                AssetAlias.source_type == source_type, AssetAlias.alias == key,
            )
        ).scalar_one_or_none()
        if existing_alias is None:
            session.add(AssetAlias(
                asset_id=target.asset_id, alias=key, source_type=source_type,
                created_by=operator, updated_by=operator,
            ))
            session.flush()
        return target

    @transactional()
    def add_alias(self, asset_id: int, alias: str, source_type: str, *,
                  operator: str = "system") -> dict:
        session = _current()
        if session.get(Asset, int(asset_id)) is None:
            raise ApiError("COMMON-0404", details={"asset_id": int(asset_id)})
        row = self._add_alias(session, int(asset_id), alias, source_type, operator)
        return {"alias_id": int(row.alias_id), "asset_id": int(asset_id),
                "alias": alias, "source_type": source_type}

    # ------------------------------------------------------------ 映射解析
    @transactional()
    def resolve_asset(self, source_type: str, external_key: str, *,
                      environment: str = "default", raw: dict | None = None,
                      operator: str = "system") -> int | None:
        """映射三分支（方案 §4.2）：唯一命中 → asset_id；MULTI/ZERO → pending + None。

        命中范围：资产外部唯一键 + 该 source_type 下登记的别名。
        """
        session = _current()
        hits: set[int] = set()
        direct = session.execute(
            select(Asset).where(
                Asset.source_type == source_type,
                Asset.external_key == external_key,
                Asset.environment == environment,
            )
        ).scalars().all()
        for a in direct:
            hits.add(int(a.asset_id))
        alias_rows = session.execute(
            select(AssetAlias).where(
                AssetAlias.source_type == source_type,
                AssetAlias.alias == external_key,
            )
        ).scalars().all()
        for row in alias_rows:
            asset = session.get(Asset, int(row.asset_id))
            if asset is not None and asset.environment == environment \
                    and asset.status == "ACTIVE":
                hits.add(int(asset.asset_id))

        if len(hits) == 1:
            return hits.pop()
        reason = "MULTI" if len(hits) > 1 else "ZERO"
        pending = AssetMatchPending(
            source_type=source_type, external_key=external_key,
            environment=environment, raw_json=raw, reason=reason,
            status="PENDING",
            created_by=operator, updated_by=operator,
        )
        session.add(pending)
        session.flush()
        return None

    @transactional()
    def bind_pending(self, pending_id: int, asset_id: int, *,
                     operator: str = "system") -> dict:
        """人工绑定待处理项（PENDING → RESOLVED，回填 resolved_asset_id）。"""
        session = _current()
        pending = session.get(AssetMatchPending, int(pending_id))
        if pending is None:
            raise ApiError("COMMON-0404", details={"pending_id": int(pending_id)})
        if pending.status != "PENDING":
            raise ApiError("COMMON-0409", details={
                "reason": f"status={pending.status}", "pending_id": int(pending_id)})
        if session.get(Asset, int(asset_id)) is None:
            raise ApiError("COMMON-0404", details={"asset_id": int(asset_id)})
        pending.status = "RESOLVED"
        pending.resolved_asset_id = int(asset_id)
        pending.updated_at = utcnow()
        pending.updated_by = operator
        return {"pending_id": int(pending_id), "status": "RESOLVED",
                "resolved_asset_id": int(asset_id)}

    @transactional()
    def list_pending(self) -> list[dict]:
        """待人工绑定列表（PENDING，方案 §4.2 人工确认队列）。"""
        session = _current()
        rows = session.execute(
            select(AssetMatchPending).where(AssetMatchPending.status == "PENDING")
            .order_by(AssetMatchPending.pending_id)
        ).scalars().all()
        return [{
            "pending_id": int(r.pending_id), "source_type": r.source_type,
            "external_key": r.external_key, "environment": r.environment,
            "reason": r.reason, "status": r.status,
            "resolved_asset_id": int(r.resolved_asset_id) if r.resolved_asset_id else None,
        } for r in rows]

    @transactional()
    def find_asset(self, source_type: str, external_key: str, *,
                   environment: str = "default") -> dict | None:
        """按映射唯一键直查资产（跨模块复用只经本公开方法）。"""
        session = _current()
        asset = session.execute(
            select(Asset).where(
                Asset.source_type == source_type,
                Asset.external_key == external_key,
                Asset.environment == environment,
            )
        ).scalar_one_or_none()
        return self._view(asset) if asset is not None else None

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _add_alias(session: Any, asset_id: int, alias: str, source_type: str,
                   operator: str) -> AssetAlias:
        existing = session.execute(
            select(AssetAlias).where(
                AssetAlias.alias == alias, AssetAlias.source_type == source_type,
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ApiError("COMMON-0409", details={
                "reason": "alias_exists", "alias": alias,
                "asset_id": int(existing.asset_id)})
        row = AssetAlias(
            asset_id=asset_id, alias=alias, source_type=source_type,
            created_by=operator, updated_by=operator,
        )
        session.add(row)
        session.flush()
        return row

    @staticmethod
    def _view(asset: Asset) -> dict:
        return {
            "asset_id": int(asset.asset_id), "public_id": asset.public_id,
            "asset_type": asset.asset_type, "name": asset.name,
            "environment": asset.environment, "business": asset.business,
            "source_type": asset.source_type, "external_key": asset.external_key,
            "status": asset.status, "managed_by": asset.managed_by,
            "located_in": asset.located_in,
            "build_id": int(asset.build_id) if asset.build_id else None,
            "origin": asset.origin, "attrs": asset.attrs_json or {},
            "locked_fields": list(asset.locked_fields_json or []),
            "last_seen_at": (
                asset.last_seen_at.isoformat() if asset.last_seen_at else None),
        }
