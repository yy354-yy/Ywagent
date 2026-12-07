"""M4-27 资产自动发现：探针/数据源/告警写入、归并与人工锁定。

真金仓 + 用例前缀环境 TESTAD（用例前后清理 asset/asset_alias/asset_match_pending）。
覆盖：
- ingest_discovered 新建 → 重复上报只更新不重建；
- 跨来源同键挂别名复用，不产生第二条资产；
- 人工修正加锁后自动同步不覆盖，unlock 后恢复；
- resolve_any_source 唯一命中返回 id，ZERO 只入队一次。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.ingest.alerts import router as ingest_router
from backend.core.modules.alert.models import AlertSource, AlertSourceContract
from backend.core.modules.asset.service import AssetService
from backend.core.workers.tasks.episode import episode_merge
from backend.shared.common.errors import ApiError

pytestmark = pytest.mark.usefixtures("kingbase_engine")

ENV = "TESTAD"


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _clean(sessionmaker) -> None:
    with sessionmaker() as session:
        session.execute(text(
            "DELETE FROM public.asset_alias WHERE asset_id IN "
            "(SELECT asset_id FROM public.asset WHERE environment = :env)"
        ), {"env": ENV})
        session.execute(text(
            "DELETE FROM public.asset_match_pending WHERE environment = :env"
        ), {"env": ENV})
        session.execute(text(
            "DELETE FROM public.asset WHERE environment = :env"
        ), {"env": ENV})
        session.execute(text(
            "DELETE FROM public.audit_log WHERE created_by = 'pytest-m4ad'"
        ))
        session.commit()


@pytest.fixture()
def clean_assets(sessionmaker_):
    _clean(sessionmaker_)
    yield
    _clean(sessionmaker_)


def test_ingest_creates_then_updates_same_asset(clean_assets):
    svc = AssetService()
    key = f"TESTAD-host-{_uid()}"
    first = svc.ingest_discovered(
        asset_type="Host", name="node-a", source_type="PROBE",
        external_key=key, environment=ENV, origin="PROBE",
        attrs={"ip": "10.0.0.1", "arch": "x86_64"}, operator="pytest-m4ad",
    )
    assert first["origin"] == "PROBE"
    assert first["attrs"]["ip"] == "10.0.0.1"
    assert first["last_seen_at"]

    second = svc.ingest_discovered(
        asset_type="Host", name="node-a-renamed", source_type="PROBE",
        external_key=key, environment=ENV, origin="PROBE",
        attrs={"ip": "10.0.0.2"}, operator="pytest-m4ad",
    )
    assert second["asset_id"] == first["asset_id"]
    assert second["name"] == "node-a-renamed"
    assert second["attrs"]["ip"] == "10.0.0.2"
    assert second["attrs"]["arch"] == "x86_64"  # 增量合并，不清空旧属性


def test_cross_source_same_key_reuses_asset_with_alias(clean_assets):
    svc = AssetService()
    key = f"TESTAD-cross-{_uid()}"
    host = svc.ingest_discovered(
        asset_type="Host", name="cross-host", source_type="PROBE",
        external_key=key, environment=ENV, origin="PROBE",
        attrs={"ip": "10.0.1.1"}, operator="pytest-m4ad",
    )
    db = svc.ingest_discovered(
        asset_type="DatabaseInstance", name="cross-db", source_type="DATASOURCE",
        external_key=key, environment=ENV, origin="DATASOURCE",
        attrs={"host": "10.0.1.1", "database": "app"}, operator="pytest-m4ad",
    )
    assert db["asset_id"] == host["asset_id"]
    assert db["asset_type"] == "Host"  # 类型不自动改，避免误判，交给人工修正
    assert db["attrs"]["database"] == "app"


def test_manual_override_locks_field_until_unlock(clean_assets):
    svc = AssetService()
    key = f"TESTAD-lock-{_uid()}"
    created = svc.ingest_discovered(
        asset_type="Host", name="auto-name", source_type="PROBE",
        external_key=key, environment=ENV, origin="PROBE",
        operator="pytest-m4ad",
    )
    svc.update_asset(
        created["asset_id"], {"name": "人工改名", "business": "交易域"},
        operator="pytest-m4ad",
    )
    after = svc.ingest_discovered(
        asset_type="Host", name="auto-name-2", source_type="PROBE",
        external_key=key, environment=ENV, origin="PROBE",
        business="自动业务", operator="pytest-m4ad",
    )
    assert after["name"] == "人工改名"
    assert after["business"] == "交易域"
    assert set(after["locked_fields"]) >= {"name", "business"}

    svc.update_asset(created["asset_id"], {}, operator="pytest-m4ad", unlock=True)
    unlocked = svc.ingest_discovered(
        asset_type="Host", name="auto-name-3", source_type="PROBE",
        external_key=key, environment=ENV, origin="PROBE",
        operator="pytest-m4ad",
    )
    assert unlocked["name"] == "auto-name-3"


def test_alert_ingest_binds_episode_asset(clean_assets, sessionmaker_):
    """告警里的资产键命中资产时，episode.asset_id 自动写入（图谱/事件链路才连得上）。"""
    svc = AssetService()
    key = f"TESTAD-alert-{_uid()}"
    asset = svc.ingest_discovered(
        asset_type="Service", name="alert-svc", source_type="CMDB",
        external_key=key, environment=ENV, origin="CMDB",
        operator="pytest-m4ad",
    )
    token = f"TESTAL-tok-{uuid.uuid4().hex[:10]}"
    with sessionmaker_() as db:
        src = AlertSource(
            public_id="TESTAL" + uuid.uuid4().hex[:18],
            code=f"TESTAL{uuid.uuid4().hex[:10]}",
            name="TESTAD 告警源", source_type="WEBHOOK",
            auth_type="CREDENTIAL", source_token=token, status="ACTIVE",
            rate_limit_per_min=1000, created_by="pytest-m4ad",
        )
        db.add(src)
        db.flush()
        db.add(AlertSourceContract(
            source_id=src.source_id,
            supports_retry=True, supports_backfill=False,
            delivery_id_field="delivery_key", retry_window_s=300,
            max_batch_size=500, reconciliation_mode="DELIVERY_LOG",
            recovery_confirm_window_s=300, no_recovery_timeout_s=86400,
            created_by="pytest-m4ad",
        ))
        db.commit()
        source_id = int(src.source_id)

    app = FastAPI()
    app.include_router(ingest_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    client = TestClient(app, raise_server_exceptions=True)
    resp = client.post(
        "/ingest/alerts",
        headers={"Authorization": f"Bearer {token}"},
        json={"items": [{
            "delivery_key": f"TESTAD-{_uid()}",
            "alert_type": "db_connections_high",
            "occurred_at": "2026-12-06T08:00:00+00:00",
            "source_timezone": "Asia/Shanghai",
            "environment": ENV,
            "asset_ref": {"instance": key},
            "is_recovery": False,
        }]},
    )
    assert resp.status_code == 200, resp.text
    episode_merge()
    with sessionmaker_() as db:
        row = db.execute(text(
            "SELECT asset_id FROM public.alert_episode WHERE source_id = :s"
        ), {"s": source_id}).fetchone()
    assert row is not None
    assert int(row[0]) == asset["asset_id"]


def test_resolve_any_source_binds_and_dedupes_pending(clean_assets, sessionmaker_):
    svc = AssetService()
    key = f"TESTAD-resolve-{_uid()}"
    created = svc.ingest_discovered(
        asset_type="Service", name="resolve-svc", source_type="CMDB",
        external_key=key, environment=ENV, origin="CMDB",
        operator="pytest-m4ad",
    )
    assert svc.resolve_any_source(
        key, environment=ENV, source_hint="ALERT", operator="pytest-m4ad",
    ) == created["asset_id"]

    missing = f"{key}-missing"
    assert svc.resolve_any_source(
        missing, environment=ENV, source_hint="ALERT", operator="pytest-m4ad",
    ) is None
    assert svc.resolve_any_source(
        missing, environment=ENV, source_hint="ALERT", operator="pytest-m4ad",
    ) is None
    with sessionmaker_() as session:
        count = session.execute(text(
            "SELECT count(*) FROM public.asset_match_pending "
            "WHERE external_key = :key AND environment = :env"
        ), {"key": missing, "env": ENV}).scalar_one()
    assert int(count) == 1
