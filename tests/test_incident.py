"""M1-AL-04 / M1-IN-01~04 集成测试（连真金仓；前缀 TESTIN，用例后清理）。

覆盖：恢复确认窗满→RECOVERED、窗内复发 jitter+1、窗外复发新发作（04 §3 冻结）、
两无依赖业务独立事件、incident 状态机每边 + 非法迁移（04 §4 守卫量化）、
reviews 并发 409 COMMON-1409、biz_no 递增、MERGED 只读拒绝更新（INC-1004）、
迟到证据重算标记、迁移表结构（m1_0002_incident）。

说明：q.episode 归并回调内置事件关联（03 §1.4 步骤 2），归并后发作已带
incident_id；状态机直调用例经 IncidentService 单独驱动。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.router import api_v1_router
from backend.core.modules.alert.models import AlertSource, AlertSourceContract
from backend.core.modules.alert.service import AlertService
from backend.core.modules.incident.models import Incident
from backend.core.modules.incident.service import IncidentService
from backend.core.workers.tasks.episode import (
    episode_merge,
    episode_no_recovery_scan,
    episode_recovery_confirm_scan,
)
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext

pytestmark = pytest.mark.usefixtures("kingbase_engine")

ALL_CODES = frozenset({"incident:read", "incident:review", "incident:manage"})


def _code() -> str:
    return f"TESTIN{uuid.uuid4().hex[:10]}"


@pytest.fixture
def db(sessionmaker_):
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


@pytest.fixture
def source(db) -> AlertSource:
    src = AlertSource(
        public_id="TESTIN" + uuid.uuid4().hex[:18],
        code=_code(),
        name="TESTIN 来源",
        source_type="WEBHOOK",
        auth_type="CREDENTIAL",
        source_token=f"TESTIN-tok-{uuid.uuid4().hex[:12]}",
        status="ACTIVE",
        rate_limit_per_min=1000,
        created_by="pytest-m1in",
    )
    db.add(src)
    db.flush()
    db.add(AlertSourceContract(
        source_id=src.source_id,
        supports_retry=True, supports_backfill=False,
        delivery_id_field="delivery_key", retry_window_s=300,
        max_batch_size=500, reconciliation_mode="DELIVERY_LOG",
        recovery_confirm_window_s=300, no_recovery_timeout_s=86400,
        created_by="pytest-m1in",
    ))
    db.commit()
    return src


@pytest.fixture
def client(source, monkeypatch):
    from backend.shared.security import deps as deps_mod

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990101, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990101, username="TESTIN-op1", permission_codes=ALL_CODES,
        ),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


# ---------------------------------------------------------------- 工具函数

def _ingest(source: AlertSource, items: list[dict]) -> None:
    """走既有接收入口（AL-02）落 delivery + PENDING 待办。"""

    @transactional()
    def _run() -> None:

        AlertService().receive_batch(
            source, items, request_id="TESTIN-req-" + uuid.uuid4().hex[:8],
        )

    _run()


def _item(source: AlertSource, key: str, *, recovery: bool = False,
          asset: str = "db-01", late: bool = False) -> dict:
    return {
        "delivery_key": f"TESTIN-{key}", "alert_type": "db_connections_high",
        "occurred_at": "2026-12-01T08:00:00+00:00", "source_timezone": "Asia/Shanghai",
        "environment": "prod", "asset_ref": {"instance": asset},
        "is_recovery": recovery, "late_flag": late,
        "labels": {"severity": "warning"},
    }


def _merge() -> int:
    return episode_merge()


def _episodes(db, source: AlertSource, *, order: str = "episode_id") -> list[dict]:
    rows = db.execute(
        text("SELECT episode_id, public_id, status, trigger_count, jitter_count, "
             "open_key, recovery_deadline_at, incident_id, recovered_reason "
             "FROM alert_episode WHERE source_id=:s ORDER BY " + order),
        {"s": source.source_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def _run_in_tx(fn):
    @transactional()
    def _run():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _run()


def _recompute_status(iid: int) -> str:
    def _fn(session):
        inc = session.get(Incident, iid)
        IncidentService().recompute_from_episodes(session, inc, actor="pytest")
        return inc.status

    return _run_in_tx(_fn)


def _apply(iid: int, to: str) -> str:
    def _fn(session):
        inc = session.get(Incident, iid)
        IncidentService().apply_transition(session, inc, to, actor="pytest")
        return inc.status

    return _run_in_tx(_fn)


def _inc_status(db, iid: int) -> str:
    return db.execute(text("SELECT status FROM incident WHERE incident_id=:i"),
                      {"i": iid}).scalar()


# ---------------------------------------------------------------------------
# AL-04：恢复确认窗满 → RECOVERED，事件随之 RECOVERED
# ---------------------------------------------------------------------------

def test_recovery_confirm_window_full(db, source):
    _ingest(source, [_item(source, "w-1")])
    _merge()
    eps = _episodes(db, source)
    assert len(eps) == 1 and eps[0]["status"] == "OPEN"
    iid = eps[0]["incident_id"]
    assert iid is not None  # 归并回调已关联（ANCHOR）
    assert _inc_status(db, iid) == "ACTIVE"

    # 恢复消息 → RECOVERY_PENDING（写确认窗）
    _ingest(source, [_item(source, "w-1-r", recovery=True)])
    _merge()
    eps = _episodes(db, source)
    assert eps[0]["status"] == "RECOVERY_PENDING" and eps[0]["recovery_deadline_at"]
    inc = db.execute(
        text("SELECT status, recovery_deadline_at FROM incident WHERE incident_id=:i"),
        {"i": iid},
    ).first()
    assert inc[0] == "RECOVERING" and inc[1] is not None  # ∀∈{RP,RECOVERED} 且 ∃RP

    # 确认窗到期 → RECOVERED，事件 RECOVERED
    db.execute(text("UPDATE alert_episode SET recovery_deadline_at = now() - interval '1s' "
                    "WHERE episode_id=:e"), {"e": eps[0]["episode_id"]})
    db.commit()
    n = episode_recovery_confirm_scan()
    assert n >= 1
    eps = _episodes(db, source)
    assert eps[0]["status"] == "RECOVERED" and eps[0]["open_key"] is None
    assert eps[0]["recovered_reason"] == "RECOVERY_MSG"
    inc = db.execute(
        text("SELECT status, recovered_at, cluster_fingerprint FROM incident "
             "WHERE incident_id=:i"), {"i": iid},
    ).first()
    assert inc[0] == "RECOVERED" and inc[1] is not None and inc[2] is None


# ---------------------------------------------------------------------------
# AL-04：窗内复发 → 回 OPEN，jitter_count+1，事件回 ACTIVE
# ---------------------------------------------------------------------------

def test_window_refire_jitter(db, source):
    _ingest(source, [_item(source, "j-1")])
    _merge()
    eps = _episodes(db, source)
    iid = eps[0]["incident_id"]

    _ingest(source, [_item(source, "j-1-r", recovery=True)])
    _merge()
    assert _episodes(db, source)[0]["status"] == "RECOVERY_PENDING"
    assert _inc_status(db, iid) == "RECOVERING"

    # 窗内复发
    _ingest(source, [_item(source, "j-2")])
    _merge()
    eps = _episodes(db, source)
    assert len(eps) == 1  # 未开新发作
    assert eps[0]["status"] == "OPEN" and eps[0]["jitter_count"] == 1
    assert eps[0]["recovery_deadline_at"] is None
    assert _inc_status(db, iid) == "ACTIVE"


# ---------------------------------------------------------------------------
# AL-04：窗外复发一律开新发作（RECOVERED 终态，禁"重启本发作"，04 §3 冻结）
# ---------------------------------------------------------------------------

def test_out_of_window_refire_new_episode(db, source):
    _ingest(source, [_item(source, "o-1")])
    _merge()
    old = _episodes(db, source)[0]
    old_iid = old["incident_id"]
    # 直接终态化旧发作（模拟确认窗满后闭合）
    db.execute(text(
        "UPDATE alert_episode SET status='RECOVERED', open_key=NULL, recovered_at=now(), "
        "recovered_reason='RECOVERY_MSG' WHERE episode_id=:e"), {"e": old["episode_id"]})
    db.execute(text("UPDATE incident SET status='RECOVERED', recovered_at=now(), "
                    "cluster_fingerprint=NULL WHERE incident_id=:i"), {"i": old_iid})
    db.commit()

    _ingest(source, [_item(source, "o-2")])
    _merge()
    eps = _episodes(db, source)
    assert len(eps) == 2  # 新发作
    old_row = [e for e in eps if e["episode_id"] == old["episode_id"]][0]
    new_row = [e for e in eps if e["episode_id"] != old["episode_id"]][0]
    assert old_row["status"] == "RECOVERED" and old_row["trigger_count"] == 1  # 未被重启
    assert new_row["status"] == "OPEN" and new_row["trigger_count"] == 1
    assert new_row["incident_id"] is not None and new_row["incident_id"] != old_iid


# ---------------------------------------------------------------------------
# IN-02：两无依赖业务保持独立事件；同簇后续发作 SYMPTOM 归入既有事件
# ---------------------------------------------------------------------------

def test_two_businesses_independent_incidents(db, source):
    _ingest(source, [_item(source, "a-1", asset="db-01")])
    _ingest(source, [_item(source, "b-1", asset="db-02")])
    _merge()
    eps = _episodes(db, source)
    assert len(eps) == 2
    i_a, i_b = eps[0]["incident_id"], eps[1]["incident_id"]
    assert i_a is not None and i_b is not None and i_a != i_b  # 独立事件（测试锚点）

    roles_a = db.execute(text(
        "SELECT role FROM incident_alert WHERE incident_id=:i AND alert_episode_id=:e"),
        {"i": i_a, "e": eps[0]["episode_id"]}).scalar()
    roles_b = db.execute(text(
        "SELECT role FROM incident_alert WHERE incident_id=:i AND alert_episode_id=:e"),
        {"i": i_b, "e": eps[1]["episode_id"]}).scalar()
    assert roles_a == "ANCHOR" and roles_b == "ANCHOR"  # 各自首发作

    # 同簇（同 source+asset_key）但不同发作指纹（alert_type 不同）→
    # 新发作 SYMPTOM 归入既有事件（同指纹会同 episode 归并，不产生第二行）
    _ingest(source, [{"delivery_key": "TESTIN-a-2", "alert_type": "cpu_high",
                      "occurred_at": "2026-12-01T08:01:00+00:00",
                      "source_timezone": "Asia/Shanghai", "environment": "prod",
                      "asset_ref": {"instance": "db-01"}, "is_recovery": False,
                      "late_flag": False, "labels": {}}])
    _merge()
    new_ep = db.execute(text(
        "SELECT ae.episode_id, ae.incident_id, ad.delivery_key FROM alert_episode ae "
        "JOIN alert_delivery ad ON ad.episode_id = ae.episode_id "
        "WHERE ad.source_id=:s AND ad.delivery_key = 'TESTIN-a-2'"),
        {"s": source.source_id}).mappings().first()
    assert new_ep is not None
    assert new_ep["incident_id"] == i_a
    role = db.execute(text(
        "SELECT role FROM incident_alert WHERE incident_id=:i AND alert_episode_id=:e"),
        {"i": i_a, "e": new_ep["episode_id"]}).scalar()
    assert role == "SYMPTOM"


# ---------------------------------------------------------------------------
# IN-01/IN-02：biz_no（INC 前缀）行级序列递增
# ---------------------------------------------------------------------------

def test_biz_no_increment(db, source):
    _ingest(source, [_item(source, "n-1", asset="db-01")])
    _ingest(source, [_item(source, "n-2", asset="db-02")])
    _merge()
    eps = _episodes(db, source)
    bizs = [r[0] for r in db.execute(
        text("SELECT biz_no FROM incident WHERE incident_id IN (:a,:b) ORDER BY incident_id"),
        {"a": eps[0]["incident_id"], "b": eps[1]["incident_id"]},
    ).fetchall()]
    assert all(b.startswith("INC-") for b in bizs)
    seqs = [int(b.rsplit("-", 1)[1]) for b in bizs]
    assert seqs[1] == seqs[0] + 1  # 行级序列递增


# ---------------------------------------------------------------------------
# IN-03：incident 状态机每边 + 非法迁移（INC-1004）
# ---------------------------------------------------------------------------

def _make_incident(db, source, n_episodes: int = 2) -> tuple[int, list[int]]:
    tag = uuid.uuid4().hex[:6]
    items = [_item(source, f"sm-{tag}-{k}", asset=f"db-09-{k}")
             for k in range(n_episodes)]
    _ingest(source, items)
    _merge()
    eps = _episodes(db, source, order="episode_id desc")[:n_episodes]
    eids = [e["episode_id"] for e in eps]
    return eps[0]["incident_id"], eids  # noqa: RUF015（切片语义清晰）


def _set_ep(db, eid: int, status: str) -> None:
    db.execute(text("UPDATE alert_episode SET status=:s WHERE episode_id=:e"),
               {"s": status, "e": eid})
    db.commit()


def test_incident_state_machine_edges(db, source):
    iid, (e1, e2) = _make_incident(db, source, 2)
    assert _inc_status(db, iid) == "ACTIVE"

    # ACTIVE → RECOVERING（∀∈{RP,RECOVERED} 且 ∃RP）
    _set_ep(db, e1, "RECOVERY_PENDING")
    assert _recompute_status(iid) == "RECOVERING"
    _set_ep(db, e2, "RECOVERED")
    assert _recompute_status(iid) == "RECOVERING"  # 仍有 RECOVERY_PENDING

    # RECOVERING → ACTIVE（∃OPEN）
    _set_ep(db, e1, "OPEN")
    assert _recompute_status(iid) == "ACTIVE"

    # RECOVERING → RECOVERED（∀RECOVERED）
    _set_ep(db, e1, "RECOVERY_PENDING")
    assert _recompute_status(iid) == "RECOVERING"
    _set_ep(db, e1, "RECOVERED")
    assert _recompute_status(iid) == "RECOVERED"

    # ACTIVE → RECOVERED（全部发作在同一次回调中已闭合）
    iid2, (e3,) = _make_incident(db, source, 1)
    _set_ep(db, e3, "RECOVERED")
    assert _recompute_status(iid2) == "RECOVERED"

    # RECOVERED → ACTIVE（新发作(OPEN)关联进来，激活键恢复）
    # M1 关联规则只按活跃键（ACTIVE/RECOVERING）指纹匹配，RECOVERED 事件的
    # 重关联（时间窗/拓扑/依赖规则）留 M3；此处直连一条 OPEN 发作驱动本边。
    tag = uuid.uuid4().hex[:6]
    _ingest(source, [_item(source, f"re-{tag}", asset="db-77")])
    _merge()
    new_open = _episodes(db, source, order="episode_id desc")[0]
    assert new_open["status"] == "OPEN" and new_open["incident_id"] != iid  # 先建独立事件

    def _link(session):
        session.execute(text(
            "INSERT INTO incident_alert (incident_id, alert_episode_id, role, linked_by, "
            "created_by) VALUES (:i, :e, 'SYMPTOM', 'SYSTEM', 'pytest')"), {"i": iid, "e": new_open["episode_id"]})
        session.execute(text(
            "UPDATE alert_episode SET incident_id=:i WHERE episode_id=:e"),
            {"i": iid, "e": new_open["episode_id"]})
        session.execute(text("UPDATE incident SET cluster_fingerprint=NULL WHERE incident_id=:i"),
                        {"i": iid})
        return _apply(iid, "ACTIVE")

    assert _run_in_tx(_link) == "ACTIVE"
    fp = db.execute(text("SELECT cluster_fingerprint FROM incident WHERE incident_id=:i"),
                    {"i": iid}).scalar()
    assert fp is not None  # active_cluster_key 恢复


def test_incident_illegal_transitions(db, source):
    iid, _ = _make_incident(db, source, 1)

    # ACTIVE → CLOSED：迁移表未登记 → INC-1004
    with pytest.raises(ApiError) as ei:
        _apply(iid, "CLOSED")
    assert ei.value.code == "INC-1004"
    # ACTIVE → RECOVERED 守卫不满足（episode 仍 OPEN）→ INC-1004
    with pytest.raises(ApiError) as ei2:
        _apply(iid, "RECOVERED")
    assert ei2.value.code == "INC-1004"
    assert ei2.value.details["reason"].startswith("guard_failed")

    # CLOSED 终态无出边
    db.execute(text("UPDATE incident SET status='CLOSED', closed_at=now(), "
                    "cluster_fingerprint=NULL WHERE incident_id=:i"), {"i": iid})
    db.commit()
    with pytest.raises(ApiError) as ei3:
        _apply(iid, "ACTIVE")
    assert ei3.value.code == "INC-1004"


# ---------------------------------------------------------------------------
# IN-04：reviews 端点（200 + 并发 409 COMMON-1409 + MERGED 只读 INC-1004）
# ---------------------------------------------------------------------------

def test_merge_incidents_preserves_history_and_moves_active_ownership(db, client, source):
    _ingest(source, [_item(source, "merge-1", asset="db-merge-1"),
                     _item(source, "merge-2", asset="db-merge-2")])
    _merge()
    first, second = _episodes(db, source)
    source_id, target_id = first["incident_id"], second["incident_id"]
    query = text("SELECT public_id, revision, evidence_revision FROM incident WHERE incident_id = :id")
    source_state = db.execute(query, {"id": source_id}).one()
    target_state = db.execute(query, {"id": target_id}).one()
    path = f"/api/v1/incidents/{source_state.public_id}/merge"
    headers = {"Authorization": "Bearer t"}
    body = {"target_incident_id": target_state.public_id, "reason": "同一故障",
            "expected_revision": source_state.revision}
    stale = client.post(path, headers=headers, json={**body, "expected_revision": source_state.revision + 1})
    assert stale.status_code == 409 and stale.json()["code"] == "COMMON-1409"
    merged = client.post(path, headers=headers, json=body)
    assert merged.status_code == 200, merged.text
    assert merged.json()["data"]["merged_into_incident_id"] == target_state.public_id
    assert _inc_status(db, source_id) == "MERGED"
    assert db.execute(query, {"id": target_id}).one().evidence_revision == target_state.evidence_revision + 1
    assert db.execute(text("SELECT incident_id FROM alert_episode WHERE episode_id = :id"),
                      {"id": first["episode_id"]}).scalar_one() == target_id
    linked = db.execute(text(
        "SELECT incident_id, role FROM incident_alert WHERE alert_episode_id = :id ORDER BY incident_id"
    ), {"id": first["episode_id"]}).all()
    assert dict(linked) == {source_id: "ANCHOR", target_id: "SYMPTOM"}
    assert db.execute(text(
        "SELECT detail_json->>'reason' FROM audit_log WHERE event_code = 'incident_merge' AND object_id = :id"
    ), {"id": str(source_id)}).scalar_one() == "同一故障"


def test_review_endpoint_and_conflict_409(db, client, source):
    _ingest(source, [_item(source, "rv-1", asset="db-11")])
    _merge()
    eps = _episodes(db, source)
    iid = eps[0]["incident_id"]
    pub, rev0 = db.execute(
        text("SELECT public_id, revision FROM incident WHERE incident_id=:i"), {"i": iid}
    ).first()

    r1 = client.post(f"/api/v1/incidents/{pub}/reviews",
                     headers={"Authorization": "Bearer t"},
                     json={"actual_root_cause": "连接池耗尽", "basis": "指标+日志",
                           "disposal_result": "扩容并限流", "expected_revision": rev0})
    assert r1.status_code == 200
    row = db.execute(text("SELECT review_status, revision FROM incident WHERE incident_id=:i"),
                     {"i": iid}).first()
    assert row[0] == "REVIEWED" and row[1] == rev0 + 1
    rec = db.execute(text("SELECT count(*) FROM review_record WHERE incident_id=:i"),
                     {"i": iid}).scalar()
    assert rec == 1

    # 并发：用旧 expected_revision → 409 COMMON-1409（提示重新加载）
    r2 = client.post(f"/api/v1/incidents/{pub}/reviews",
                     headers={"Authorization": "Bearer t"},
                     json={"actual_root_cause": "过期修订", "expected_revision": rev0})
    assert r2.status_code == 409 and r2.json()["code"] == "COMMON-1409"

    # MERGED 只读 → 409 INC-1004
    db.execute(text("UPDATE incident SET status='MERGED', cluster_fingerprint=NULL, "
                    "revision=revision+1 WHERE incident_id=:i"), {"i": iid})
    db.commit()
    rev1 = db.execute(text("SELECT revision FROM incident WHERE incident_id=:i"),
                      {"i": iid}).scalar()
    r3 = client.post(f"/api/v1/incidents/{pub}/reviews",
                     headers={"Authorization": "Bearer t"},
                     json={"actual_root_cause": "x", "expected_revision": rev1})
    assert r3.status_code == 409 and r3.json()["code"] == "INC-1004"

    # Service 直调 MERGED 只读同样拒绝
    def _try_review(session):
        return IncidentService().submit_review(
            session, iid, reviewer="TESTIN-op1",
            actual_root_cause="x", basis=None, disposal_result=None,
            expected_revision=rev1)

    with pytest.raises(ApiError) as ei:
        _run_in_tx(_try_review)
    assert ei.value.code == "INC-1004"


# ---------------------------------------------------------------------------
# IN-05：人工拆分（父子关系可追溯、发作迁移、两侧证据版本、审计、并发冲突）
# ---------------------------------------------------------------------------

def _split_fixture(db, source) -> tuple[int, list[int]]:
    """构造同一事件下两个发作：返回 (incident_id, incident_alert_ids)。"""
    tag = uuid.uuid4().hex[:6]
    _ingest(source, [
        _item(source, f"sp-{tag}-1", asset=f"db-sp-{tag}"),
        {"delivery_key": f"TESTIN-sp-{tag}-2", "alert_type": "cpu_high",
         "occurred_at": "2026-12-01T08:01:00+00:00", "source_timezone": "Asia/Shanghai",
         "environment": "prod", "asset_ref": {"instance": f"db-sp-{tag}"},
         "is_recovery": False, "late_flag": False, "labels": {}},
    ])
    _merge()
    rows = db.execute(text(
        "SELECT episode_id, incident_id FROM alert_episode WHERE source_id = :s "
        "ORDER BY episode_id DESC LIMIT 2"), {"s": source.source_id},
    ).all()
    assert len(rows) == 2
    iids = {int(r[1]) for r in rows}
    assert len(iids) == 1  # 同簇（source+asset_key）归入同一事件
    iid = iids.pop()
    ids = [int(r[0]) for r in db.execute(
        text("SELECT incident_alert_id FROM incident_alert WHERE incident_id = :i "
             "ORDER BY incident_alert_id"), {"i": iid},
    ).fetchall()]
    assert len(ids) == 2
    return iid, ids


def test_split_endpoint_creates_traceable_child(db, client, source):
    iid, link_ids = _split_fixture(db, source)
    pub, rev = db.execute(
        text("SELECT public_id, revision FROM incident WHERE incident_id = :i"), {"i": iid}
    ).one()
    ep_id = db.execute(text(
        "SELECT alert_episode_id FROM incident_alert WHERE incident_alert_id = :l"
    ), {"l": link_ids[1]}).scalar_one()

    resp = client.post(
        f"/api/v1/incidents/{pub}/split", headers={"Authorization": "Bearer t"},
        json={"incident_alert_ids": [link_ids[1]], "reason": "误合并：第二个发作为独立故障",
              "expected_revision": rev},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["incident_id"] == pub and data["parent_incident_id"] == pub
    child_pub = data["new_incident_id"]
    child = db.execute(
        text("SELECT incident_id, parent_incident_id, status, biz_no FROM incident "
             "WHERE public_id = :p"), {"p": child_pub},
    ).one()
    assert child.parent_incident_id == iid and child.status == "ACTIVE"
    assert child.biz_no.startswith("INC-")
    # 发作迁到子事件，源事件保留另一条并仍有唯一 ANCHOR
    assert db.execute(text(
        "SELECT incident_id FROM incident_alert WHERE incident_alert_id = :l"
    ), {"l": link_ids[1]}).scalar_one() == child.incident_id
    assert db.execute(text(
        "SELECT incident_id FROM alert_episode WHERE episode_id = :e"
    ), {"e": ep_id}).scalar_one() == child.incident_id
    src_links = db.execute(text(
        "SELECT count(*) FROM incident_alert WHERE incident_id = :i"), {"i": iid}
    ).scalar_one()
    assert src_links == 1
    assert db.execute(text(
        "SELECT role FROM incident_alert WHERE incident_id = :i"), {"i": iid}
    ).scalar_one() == "ANCHOR"
    assert db.execute(text(
        "SELECT role FROM incident_alert WHERE incident_id = :c"), {"c": child.incident_id}
    ).scalar_one() == "ANCHOR"
    # 两侧证据版本：源 +1；子事件自 v1 起算
    src_ev = db.execute(text(
        "SELECT evidence_revision, revision FROM incident WHERE incident_id = :i"), {"i": iid}
    ).one()
    assert src_ev.evidence_revision >= 2
    assert db.execute(text(
        "SELECT evidence_revision FROM incident WHERE incident_id = :c"), {"c": child.incident_id}
    ).scalar_one() == 1
    # 审计 + 详情可追溯
    detail = db.execute(text(
        "SELECT detail_json FROM audit_log WHERE event_code = 'incident_split' "
        "AND object_id = :o ORDER BY log_id DESC LIMIT 1"), {"o": str(iid)},
    ).scalar_one()
    assert detail["new_incident_public_id"] == child_pub
    assert detail["moved_episode_ids"] == [ep_id]
    body = client.get(f"/api/v1/incidents/{pub}", headers={"Authorization": "Bearer t"}).json()["data"]
    assert body["split_children"][0]["public_id"] == child_pub


def test_split_rejects_stale_revision_and_invalid_scope(db, client, source):
    iid, link_ids = _split_fixture(db, source)
    pub, rev = db.execute(
        text("SELECT public_id, revision FROM incident WHERE incident_id = :i"), {"i": iid}
    ).one()
    body = {"incident_alert_ids": [link_ids[0]], "reason": "拆分", "expected_revision": rev + 1}
    stale = client.post(f"/api/v1/incidents/{pub}/split",
                        headers={"Authorization": "Bearer t"}, json=body)
    assert stale.status_code == 409 and stale.json()["code"] == "COMMON-1409"

    # 一次拆走全部发作 → 422 INC-1003
    all_out = client.post(
        f"/api/v1/incidents/{pub}/split", headers={"Authorization": "Bearer t"},
        json={"incident_alert_ids": link_ids, "reason": "拆分", "expected_revision": rev},
    )
    assert all_out.status_code == 422 and all_out.json()["code"] == "INC-1003"

    # 不属于该事件的 incident_alert → 422 INC-1003
    foreign = client.post(
        f"/api/v1/incidents/{pub}/split", headers={"Authorization": "Bearer t"},
        json={"incident_alert_ids": [999999999], "reason": "拆分", "expected_revision": rev},
    )
    assert foreign.status_code == 422 and foreign.json()["code"] == "INC-1003"

    # MERGED/CLOSED 终态只读 → 422 INC-1003
    db.execute(text("UPDATE incident SET status = 'MERGED', cluster_fingerprint = NULL, "
                    "revision = revision + 1 WHERE incident_id = :i"), {"i": iid})
    db.commit()
    merged = client.post(
        f"/api/v1/incidents/{pub}/split", headers={"Authorization": "Bearer t"},
        json={"incident_alert_ids": [link_ids[0]], "reason": "拆分",
              "expected_revision": rev + 1},
    )
    assert merged.status_code == 422 and merged.json()["code"] == "INC-1003"


# ---------------------------------------------------------------------------
# IN-04：列表 / 详情端点（发作列表 + 最新状态）
# ---------------------------------------------------------------------------

def test_incident_list_and_detail(db, client, source):
    _ingest(source, [_item(source, "ls-1", asset="db-21")])
    _merge()
    eps = _episodes(db, source)
    iid = eps[0]["incident_id"]
    pub = db.execute(text("SELECT public_id FROM incident WHERE incident_id=:i"),
                     {"i": iid}).scalar()

    r = client.get("/api/v1/incidents", headers={"Authorization": "Bearer t"},
                   params={"status": "ACTIVE", "page": 1, "page_size": 10})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    assert any(it["incident_id"] == iid for it in body["data"])

    r2 = client.get(f"/api/v1/incidents/{pub}", headers={"Authorization": "Bearer t"})
    assert r2.status_code == 200
    detail = r2.json()["data"]
    assert detail["status"] == "ACTIVE" and detail["biz_no"].startswith("INC-")
    assert len(detail["episodes"]) == 1 and detail["episodes"][0]["status"] == "OPEN"
    assert detail["episodes"][0]["role"] == "ANCHOR"
    assert isinstance(detail["episodes"][0]["incident_alert_id"], int)

    r3 = client.get("/api/v1/incidents/NOPE-not-exists", headers={"Authorization": "Bearer t"})
    assert r3.status_code == 404 and r3.json()["code"] == "COMMON-0404"


# ---------------------------------------------------------------------------
# AL-04：no_recovery_scan（OPEN 超时 → RECOVERED reason=TIMEOUT + 告警日志）
# ---------------------------------------------------------------------------

def test_no_recovery_scan(db, source):
    _ingest(source, [_item(source, "nr-1", asset="db-31")])
    _merge()
    eps = _episodes(db, source)
    eid, iid = eps[0]["episode_id"], eps[0]["incident_id"]
    db.execute(text("UPDATE alert_episode SET no_recovery_deadline_at = now() - interval '1s' "
                    "WHERE episode_id=:e"), {"e": eid})
    db.commit()
    n = episode_no_recovery_scan()
    assert n >= 1
    row = db.execute(text("SELECT status, recovered_reason, open_key FROM alert_episode "
                          "WHERE episode_id=:e"), {"e": eid}).first()
    assert row[0] == "RECOVERED" and row[1] == "TIMEOUT" and row[2] is None
    assert _inc_status(db, iid) == "RECOVERED"


# ---------------------------------------------------------------------------
# AL-04：迟到证据（late_flag）→ 重算标记轮：事件 evidence_revision+1
# ---------------------------------------------------------------------------

def test_late_evidence_recompute_marker(db, source):
    _ingest(source, [_item(source, "lt-1", asset="db-41")])
    _merge()
    eps = _episodes(db, source)
    iid = eps[0]["incident_id"]
    er0 = db.execute(text("SELECT evidence_revision FROM incident WHERE incident_id=:i"),
                     {"i": iid}).scalar()

    _ingest(source, [_item(source, "lt-2", asset="db-41", late=True)])
    _merge()  # 归并 + 重新置 PENDING（标记轮）
    dp = db.execute(text("SELECT processing_state, last_error FROM delivery_processing dp "
                         "JOIN alert_delivery ad ON ad.delivery_id=dp.delivery_id "
                         "WHERE ad.source_id=:s AND ad.delivery_key LIKE '%lt-2'"),
                    {"s": source.source_id}).first()
    assert dp[0] == "PENDING" and dp[1] == "LATE_EVIDENCE_RECOMPUTE"

    n = _merge()  # 标记轮：只做重算标记，不再计数
    assert n >= 1
    dp = db.execute(text("SELECT processing_state, last_error FROM delivery_processing dp "
                         "JOIN alert_delivery ad ON ad.delivery_id=dp.delivery_id "
                         "WHERE ad.source_id=:s AND ad.delivery_key LIKE '%lt-2'"),
                    {"s": source.source_id}).first()
    assert dp[0] == "DONE" and dp[1] is None
    er1 = db.execute(text("SELECT evidence_revision FROM incident WHERE incident_id=:i"),
                     {"i": iid}).scalar()
    # lt-2 与 lt-1 同发作指纹 → 归并不新增关联（早退无 +1）；仅迟到重算标记 +1
    assert er1 == er0 + 1


# ---------------------------------------------------------------------------
# IN-01：迁移表结构与关键约束（m1_0002_incident）
# ---------------------------------------------------------------------------

def test_incident_migration_tables(kingbase_engine):
    from sqlalchemy import inspect

    insp = inspect(kingbase_engine)
    for t in ("incident", "incident_alert", "review_record"):
        assert t in insp.get_table_names(), f"缺少事件域表 {t}"

    ux = {i["name"] for i in insp.get_indexes("incident")}
    assert "ux_incident_cluster_fingerprint" in ux  # 可空激活键（06 §1.1 R1）
    assert "ux_incident_biz_no" in ux

    cols = {c["name"] for c in insp.get_columns("incident")}
    assert {"incident_id", "public_id", "biz_no", "status", "revision",
            "recovery_deadline_at", "merged_into_incident_id", "cluster_fingerprint",
            "build_id"} <= cols

    pair_ux = {tuple(i["column_names"]) for i in insp.get_indexes("incident_alert")}
    assert ("incident_id", "alert_episode_id") in pair_ux

    fks = insp.get_foreign_keys("incident_alert")
    assert any(fk["referred_table"] == "alert_episode" for fk in fks)
