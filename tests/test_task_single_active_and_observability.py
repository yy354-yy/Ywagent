"""单活收敛 / 连接级超时 / 管道阶段日志 的回归用例（P1 加固）。

对应三项「已知问题」修复：
1. `submit(single_active=True)`：同 (type, business_key) 只留一个在途 job，
   其余 PENDING/RETRYING 被 CANCELED(superseded)，payload 取最新一次提交；
   RUNNING/UNKNOWN 不打断。
2. `db_connect_args`：PG 系连接注入 statement_timeout / lock_timeout
   （现场「等锁干等、日志无输出」的根因防护）。
3. `knowledge.pipeline`：阶段推进 / 失败 / 管道起止都有日志，可定位卡点。

连真金仓；测试数据前缀 TESTSA / created_by=pytest-single，用例后清理。
"""

from __future__ import annotations

import logging
import uuid

import pytest
from sqlalchemy import text

from backend.core.engines.task.engine import (
    CANCELED,
    PENDING,
    RUNNING,
    UNKNOWN,
    TaskEngine,
)
from backend.core.engines.task.models import Job
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OWNER = "pytest-single"
TYPE = "unit.test.single"


@pytest.fixture
def db(sessionmaker_):
    s = sessionmaker_()
    yield s
    try:
        s.rollback()
    except Exception:  # noqa: BLE001
        pass
    s.close()


@pytest.fixture(autouse=True)
def _cleanup(kingbase_engine):
    yield
    for stmt in (
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job "
        "WHERE public_id LIKE 'TESTSA%' OR created_by = :o)",
        "DELETE FROM job WHERE public_id LIKE 'TESTSA%' OR created_by = :o "
        "OR business_key LIKE 'TESTSA%'",
        "DELETE FROM document_version WHERE created_by = :o",
        "DELETE FROM knowledge_document WHERE created_by = :o",
    ):
        try:
            with kingbase_engine.begin() as conn:
                conn.execute(text(stmt), {"o": OWNER})
        except Exception:  # noqa: BLE001
            pass


def _k() -> str:
    return f"TESTSA{uuid.uuid4().hex[:16]}"


def _get(s, job_id: int) -> dict:
    return dict(s.execute(
        text("SELECT * FROM job WHERE job_id = :j"), {"j": job_id}
    ).mappings().first())


def _make_job(s, *, job_type: str = TYPE, business_key: str | None = None,
              status: str = PENDING, attempts: int = 0, execution_token: int | None = None,
              payload: dict | None = None) -> int:
    job = Job(
        public_id="TESTSA" + new_public_id()[7:],
        type=job_type,
        business_key=business_key or _k(),
        status=status,
        idempotency_key=_k(),
        queue="q.test",
        max_attempts=8,
        attempts=attempts,
        execution_token=execution_token,
        payload_json=payload,
        created_by=OWNER,
        updated_by=OWNER,
    )
    s.add(job)
    s.commit()
    return job.job_id


def _active(s, business_key: str) -> list[dict]:
    return [dict(r) for r in s.execute(
        text("SELECT job_id, status, payload_json FROM job "
             "WHERE type = :t AND business_key = :k AND deleted_at IS NULL "
             "AND status IN ('PENDING','RETRYING','RUNNING','UNKNOWN') "
             "ORDER BY job_id"),
        {"t": TYPE, "k": business_key},
    ).mappings()]


# ---- 1. 单活收敛 ---------------------------------------------------------------
def test_single_active_reuses_and_collapses_pending(db):
    key = _k()
    eng = TaskEngine(db)
    j1 = eng.submit(TYPE, key, {"v": 1}, f"{key}:a", queue="q.test",
                    session=db, single_active=True)
    db.commit()
    j2 = eng.submit(TYPE, key, {"v": 2}, f"{key}:b", queue="q.test",
                    session=db, single_active=True)
    db.commit()
    assert j2 == j1, "同业务键的非终态任务应复用，而不是新建"
    row = _get(db, j1)
    assert row["status"] == PENDING
    assert row["payload_json"] == {"v": 2}, "payload 应取最新一次提交"

    # 历史堆叠（改分段配置/改清洗策略留下的多条 PENDING）应被收敛
    stale = _make_job(db, business_key=key, status=PENDING, payload={"v": 0})
    eng.submit(TYPE, key, {"v": 3}, f"{key}:c", queue="q.test",
               session=db, single_active=True)
    db.commit()
    assert _get(db, stale)["status"] == CANCELED
    actives = _active(db, key)
    assert len(actives) == 1 and actives[0]["job_id"] == j1
    assert _get(db, j1)["payload_json"] == {"v": 3}


def test_single_active_keeps_running_instance(db):
    """RUNNING（有 worker 在跑）不被打断，也不覆盖它的 payload。"""
    key = _k()
    running = _make_job(db, business_key=key, status=RUNNING, attempts=1,
                        execution_token=5, payload={"v": "running"})
    db.execute(text("UPDATE job SET lease_until = now() + make_interval(secs => 300) "
                    "WHERE job_id = :j"), {"j": running})
    db.commit()
    pending = _make_job(db, business_key=key, status=PENDING, payload={"v": "queued"})
    reused = TaskEngine(db).submit(TYPE, key, {"v": "new"}, f"{key}:n", queue="q.test",
                                  session=db, single_active=True)
    db.commit()
    assert reused == running
    assert _get(db, running)["payload_json"] == {"v": "running"}
    assert _get(db, pending)["status"] == CANCELED
    assert [r["job_id"] for r in _active(db, key)] == [running]


def test_single_active_does_not_touch_unknown(db):
    """UNKNOWN 必须人工对账 → 不取消、不覆盖；待执行条目照常收敛为单活。"""
    key = _k()
    unknown = _make_job(db, business_key=key, status=UNKNOWN)
    pending = _make_job(db, business_key=key, status=PENDING)
    reused = TaskEngine(db).submit(TYPE, key, {"v": 9}, f"{key}:u", queue="q.test",
                                  session=db, single_active=True)
    db.commit()
    assert _get(db, unknown)["status"] == UNKNOWN
    assert reused == pending, "有可复用的待执行条目时不应新建 job"
    assert _get(db, pending)["status"] == PENDING
    assert _get(db, pending)["payload_json"] == {"v": 9}
    assert len(_active(db, key)) == 2, "UNKNOWN 不计入单活收敛"


# ---- 2. 连接级超时 -------------------------------------------------------------
def test_db_connect_args_injects_pg_timeouts(kingbase_engine):
    from backend.shared.persistence.base import create_engine_and_sessionmaker

    engine, _sm = create_engine_and_sessionmaker()
    try:
        with engine.connect() as conn:
            statement_ms = conn.execute(text("SHOW statement_timeout")).scalar()
            lock_ms = conn.execute(text("SHOW lock_timeout")).scalar()
        assert statement_ms in ("300000", "5min", "300s"), statement_ms
        assert lock_ms in ("5000", "5s"), lock_ms
    finally:
        engine.dispose()


def test_db_connect_args_skips_non_pg_dsn():
    from backend.shared.persistence.base import db_connect_args

    assert db_connect_args(None) == {}
    assert db_connect_args("dm+dmPython://u:p@h/db") == {}
    assert "options" in db_connect_args("postgresql+psycopg2://u:p@h/db")


# ---- 3. 管道阶段日志 -----------------------------------------------------------
def test_pipeline_stage_logs_line(db, caplog):
    from backend.core.modules.knowledge import pipeline

    doc = db.execute(text(
        "INSERT INTO knowledge_document (public_id, title, doc_type, source, status, "
        "revision, created_at, created_by, updated_at, updated_by) "
        "VALUES (:p, 'TESTSA-log', 'MD', 'UPLOAD', 'ACTIVE', 1, now(), :o, now(), :o) "
        "RETURNING doc_id"), {"p": new_public_id(), "o": OWNER}).scalar_one()
    vid = db.execute(text(
        "INSERT INTO document_version (public_id, document_id, version, status, revision, "
        "created_at, created_by, updated_at, updated_by) "
        "VALUES (:p, :d, 1, 'UPLOADED', 1, now(), :o, now(), :o) RETURNING doc_version_id"),
        {"p": new_public_id(), "d": doc, "o": OWNER}).scalar_one()
    db.commit()

    with caplog.at_level(logging.INFO, logger=pipeline.__name__):
        assert pipeline._stage(int(vid), "PARSE", "PARSING") is True
    db.commit()
    assert any("knowledge.pipeline stage=PARSE" in r.getMessage() for r in caplog.records), \
        [r.getMessage() for r in caplog.records]
