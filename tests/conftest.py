"""pytest 共享夹具：金仓实库连接、迁移基线、测试数据清理。

DSN 取 OPS_DB_DSN；不可达时相关测试 skip（本地无库不阻塞单测）。
"""

from __future__ import annotations

import os

import pytest

# 环境默认值（ENV-05：套件自足）：必须在任何 get_settings() 首次调用前设好，
# 否则 lru_cache 快照缺 MinIO/Milvus/Redis 导致后续知识域用例假失败。
os.environ.setdefault("OPS_DB_DSN",
                      "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")
os.environ.setdefault("OPS_REDIS_URL", "redis://192.168.27.129:16379/0")
os.environ.setdefault("OPS_MINIO_ENDPOINT", "http://192.168.27.129:19000")
os.environ.setdefault("OPS_MINIO_ACCESS_KEY", "ywops")
os.environ.setdefault("OPS_MINIO_SECRET_KEY", "ywops-minio-2026")
os.environ.setdefault("OPS_MILVUS_URI", "http://192.168.27.129:19530")
os.environ.setdefault("OPS_NEO4J_URI", "bolt://192.168.27.129:17687")
os.environ.setdefault("OPS_NEO4J_PASSWORD", "ywops-neo4j-2026")

DSN = os.environ.get(
    "OPS_DB_DSN",
    "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent",
)

# Neo4j 实测环境默认值（get_settings 进程级缓存，须在任何用例前注入）
os.environ.setdefault("OPS_NEO4J_URI", "bolt://192.168.27.129:17687")
os.environ.setdefault("OPS_NEO4J_PASSWORD", "ywops-neo4j-2026")


def _alembic_upgrade(revision: str = "head") -> None:
    from alembic import command
    from alembic.config import Config

    os.environ["OPS_DB_DSN"] = DSN
    cfg = Config("alembic.ini")
    command.upgrade(cfg, revision)


@pytest.fixture(autouse=True)
def _no_external_rerank(monkeypatch):
    """测试套件不访问外部重排服务（M4-61）：默认关闭，专项用例自行注入假重排器。

    生产默认开启；这里只是让检索用例保持离线、确定、快速。
    """
    from backend.settings import get_settings

    monkeypatch.setattr(get_settings(), "retrieval_rerank_enabled", False)
    yield


@pytest.fixture(scope="session")
def kingbase_engine():
    from sqlalchemy import create_engine, text

    import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401

    try:
        engine = create_engine(DSN, pool_size=24, max_overflow=8, pool_pre_ping=True)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"金仓实库不可达，跳过持久层集成测试: {exc}")
    _alembic_upgrade("head")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def sessionmaker_(kingbase_engine):
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=kingbase_engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _default_sessionmaker_binding(sessionmaker_):
    """让 @transactional 使用测试 sessionmaker（session 级，仅金仓用例生效）。"""
    from backend.shared.persistence import base as persistence_base

    persistence_base.set_default_sessionmaker(sessionmaker_)
    yield
    persistence_base.set_default_sessionmaker(None)


@pytest.fixture(scope="session", autouse=True)
def _neo4j_stale_batch_purge(kingbase_engine):
    """会话启动清理：删除业务库已无 graph_build 行引用的 Neo4j 残留批次节点。

    背景：conftest 每例清理 biz_no_seq(BLD) → build_id 跨会话复用，历史中断
    会话遗留的同 build_id 节点会造成 count_mismatch 串扰（E2E 验收发现）。
    """
    try:
        from neo4j import GraphDatabase
        from sqlalchemy import text

        from backend.settings import get_settings

        with kingbase_engine.connect() as conn:
            live = {
                str(r[0]) for r in conn.execute(
                    text("SELECT build_id FROM public.graph_build")
                ).fetchall()
            }
        cfg = get_settings()
        driver = GraphDatabase.driver(
            cfg.neo4j_uri, auth=(cfg.neo4j_user, cfg.neo4j_password))
        try:
            driver.execute_query(
                "MATCH (n) WHERE NOT toString(n.build_id) IN $live DETACH DELETE n",
                live=sorted(live),
            )
        finally:
            driver.close()
    except Exception:  # noqa: BLE001, S110 —— Neo4j 不可达时跳过（相关用例自行 skip）
        pass
    yield


@pytest.fixture(autouse=True)
def _no_broker_dispatch(monkeypatch):
    """单测不向真实 broker 投递任务。

    背景：事务 after_commit 钩子与 ingest 唤醒都会 send_task；本地若同时跑着
    worker，测试数据会被 worker 并发处理（状态/时序不确定）。单测一律直接调用
    任务函数（如 document_process/episode_merge）验证行为，不依赖队列。
    """
    try:
        from backend.core.workers.celery_app import celery_app
    except Exception:  # noqa: BLE001 —— 环境缺 celery 时不影响其它用例
        yield
        return
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: None, raising=False)
    try:
        import backend.core.workers.tasks.alerts as alerts
    except Exception:  # noqa: BLE001
        yield
        return
    monkeypatch.setattr(alerts, "_wake_episode_merge", lambda: None)
    yield


@pytest.fixture(autouse=True)
def _cleanup_test_rows(kingbase_engine):
    """用例后清理本测试写入的数据行（按测试标识前缀）；表缺失时静默跳过。"""
    yield
    from sqlalchemy import text

    stmts = [
        "DELETE FROM public.sys_user_role WHERE user_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTID%' OR created_by = 'pytest-m0id')",
        "DELETE FROM public.sys_role_permission WHERE role_id IN (SELECT role_id FROM public.sys_role WHERE code LIKE 'TESTID%' OR created_by = 'pytest-m0id')",
        "DELETE FROM public.resource_grant WHERE created_by = 'pytest-m0id' OR scope_json::text LIKE '%TESTID%'",
        "DELETE FROM public.sys_session WHERE user_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTID%' OR created_by = 'pytest-m0id')",
        "DELETE FROM public.credential WHERE ref_key LIKE 'TESTID%' OR created_by = 'pytest-m0id'",
        # 数据源连接器补齐（TESTDS / pytest-dsconn）：凭据与试连审计
        "DELETE FROM public.credential WHERE name LIKE 'TESTDS%' OR created_by = 'pytest-dsconn'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-dsconn'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-audit'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-menu'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-m0id' OR subject_id LIKE 'TESTID%' OR object_id LIKE 'TESTID%'",
        "DELETE FROM public.sys_user WHERE username LIKE 'TESTID%' OR created_by = 'pytest-m0id'",
        "DELETE FROM public.sys_role WHERE code LIKE 'TESTID%' OR created_by = 'pytest-m0id'",
        "DELETE FROM public.sys_org WHERE code LIKE 'TESTID%' OR created_by = 'pytest-m0id'",
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE public_id LIKE 'TESTTK%' OR created_by = 'pytest-m0db')",
        "DELETE FROM outbox WHERE public_id LIKE 'TESTOBX%' OR operation_key LIKE 'TESTTK%' OR created_by = 'pytest-m0db'",
        "DELETE FROM message WHERE public_id LIKE 'TESTMSG%' OR created_by = 'pytest-m0db'",
        "DELETE FROM session_state WHERE public_id LIKE 'TESTSES%' OR created_by = 'pytest-m0db'",
        "DELETE FROM job WHERE public_id LIKE 'TESTJOB%' OR public_id LIKE 'TESTTK%' OR created_by = 'pytest-m0db'",
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE idempotency_key LIKE 'retry-%')",
        "DELETE FROM job WHERE idempotency_key LIKE 'retry-%'",
        "DELETE FROM job WHERE type = 'unit.test'",
        "DELETE FROM reconciliation_record WHERE reconciled_by LIKE 'TESTTKAPI%' OR created_by LIKE 'TESTTKAPI%'",
        "DELETE FROM public.sys_user WHERE username LIKE 'test_user_%' OR created_by = 'pytest-m0db'",
        "DELETE FROM biz_no_seq WHERE prefix LIKE 'T%'",
        # M0-MG 模型网关（TESTMG / pytest-m0mg）
        "DELETE FROM public.usage_log WHERE created_by = 'pytest-m0mg' OR request_id LIKE 'TESTMG%' OR config_id IN (SELECT config_id FROM public.model_config WHERE created_by = 'pytest-m0mg')",
        "DELETE FROM public.model_route WHERE created_by = 'pytest-m0mg' OR config_id IN (SELECT config_id FROM public.model_config WHERE created_by = 'pytest-m0mg')",
        "DELETE FROM public.model_config WHERE created_by = 'pytest-m0mg' OR model_name LIKE 'TESTMG%'",
        "DELETE FROM public.model_provider WHERE created_by = 'pytest-m0mg' OR name LIKE 'TESTMG%'",
        "DELETE FROM public.prompt_version WHERE created_by = 'pytest-m0mg' OR name LIKE 'TESTMG%'",
        # M1-AL 告警域（TESTAL / pytest-m1al）
        "DELETE FROM incident_alert WHERE alert_episode_id IN (SELECT episode_id FROM alert_episode WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTAL%') OR created_by = 'pytest-m1al')",
        "DELETE FROM delivery_processing WHERE delivery_id IN (SELECT delivery_id FROM alert_delivery WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTAL%'))",
        "DELETE FROM alert_receive_log WHERE request_id LIKE 'TESTAL%' OR created_by = 'pytest-m1al' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTAL%')",
        "DELETE FROM alert_episode WHERE public_id LIKE 'TESTAL%' OR created_by = 'pytest-m1al' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTAL%')",
        "DELETE FROM alert_delivery WHERE public_id LIKE 'TESTAL%' OR created_by = 'pytest-m1al' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTAL%')",
        "DELETE FROM alert_source_contract WHERE created_by = 'pytest-m1al' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTAL%')",
        "DELETE FROM alert_source WHERE code LIKE 'TESTAL%' OR created_by = 'pytest-m1al'",
        # M1-IN 事件域（TESTIN / pytest-m1in）
        "DELETE FROM review_record WHERE incident_id IN (SELECT incident_id FROM incident WHERE public_id LIKE 'TESTIN%' OR biz_no LIKE 'TESTIN%' OR created_by = 'pytest-m1in') OR created_by = 'pytest-m1in'",
        # 自动关联出来的事件 created_by='incident.associate'，按来源发作一并清理
        "DELETE FROM public.review_record WHERE incident_id IN (SELECT ia.incident_id FROM public.incident_alert ia JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id WHERE ae.created_by = 'pytest-m1in' OR ae.public_id LIKE 'TESTIN%' OR ae.source_id IN (SELECT source_id FROM public.alert_source WHERE code LIKE 'TESTIN%'))",
        "DELETE FROM public.analysis_run WHERE incident_id IN (SELECT ia.incident_id FROM public.incident_alert ia JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id WHERE ae.created_by = 'pytest-m1in' OR ae.public_id LIKE 'TESTIN%' OR ae.source_id IN (SELECT source_id FROM public.alert_source WHERE code LIKE 'TESTIN%'))",
        "DELETE FROM public.incident WHERE incident_id IN (SELECT ia.incident_id FROM public.incident_alert ia JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id WHERE ae.created_by = 'pytest-m1in' OR ae.public_id LIKE 'TESTIN%' OR ae.source_id IN (SELECT source_id FROM public.alert_source WHERE code LIKE 'TESTIN%'))",
        "DELETE FROM incident_alert WHERE alert_episode_id IN (SELECT episode_id FROM alert_episode WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTIN%') OR created_by = 'pytest-m1in' OR public_id LIKE 'TESTIN%') OR incident_id IN (SELECT incident_id FROM incident WHERE public_id LIKE 'TESTIN%' OR biz_no LIKE 'TESTIN%' OR created_by = 'pytest-m1in')",
        "DELETE FROM public.incident WHERE parent_incident_id IN (SELECT incident_id FROM public.incident WHERE public_id LIKE 'TESTIN%' OR biz_no LIKE 'TESTIN%' OR created_by = 'pytest-m1in')",
        "DELETE FROM incident WHERE public_id LIKE 'TESTIN%' OR biz_no LIKE 'TESTIN%' OR created_by = 'pytest-m1in'",
        "DELETE FROM alert_episode WHERE public_id LIKE 'TESTIN%' OR created_by = 'pytest-m1in' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTIN%')",
        "DELETE FROM delivery_processing WHERE delivery_id IN (SELECT delivery_id FROM alert_delivery WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTIN%'))",
        "DELETE FROM alert_receive_log WHERE request_id LIKE 'TESTIN%' OR created_by = 'pytest-m1in' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTIN%')",
        "DELETE FROM alert_delivery WHERE public_id LIKE 'TESTIN%' OR created_by = 'pytest-m1in' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTIN%')",
        "DELETE FROM alert_source_contract WHERE created_by = 'pytest-m1in' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'TESTIN%')",
        "DELETE FROM alert_source WHERE code LIKE 'TESTIN%' OR created_by = 'pytest-m1in'",
        # M1-MT/DS 指标与数据源（TESTMT/TESTDS / pytest-m1mt）
        "DELETE FROM metric_sample WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'TESTMT%' OR created_by = 'pytest-m1mt') OR created_by = 'pytest-m1mt'",
        "DELETE FROM metric_aggregate WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'TESTMT%' OR created_by = 'pytest-m1mt') OR created_by = 'pytest-m1mt'",
        "DELETE FROM metric_definition WHERE name LIKE 'TESTMT%' OR created_by = 'pytest-m1mt'",
        # M2-AG-06 SQL 模板（TESTSQL / pytest-m2sql）：先删模板再删数据源（FK RESTRICT）
        "DELETE FROM sql_query_template WHERE code LIKE 'TESTSQL%' OR created_by = 'pytest-m2sql'",
        "DELETE FROM datasource WHERE name LIKE 'TESTDS%' OR created_by = 'pytest-m1mt' OR created_by = 'pytest-m2sql'",
        # M4-29 智能体自主查询（TESTFQ / pytest-fq）
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-fq'",
        "DELETE FROM datasource WHERE name LIKE 'TESTFQ%' OR created_by = 'pytest-fq'",
        # M1-RU 规则域（TESTRU / pytest-m1ru）
        "DELETE FROM metric_sample WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'testmt.%' AND created_by = 'pytest-m1ru')",
        "DELETE FROM metric_aggregate WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'testmt.%' AND created_by = 'pytest-m1ru')",
        "DELETE FROM metric_definition WHERE name LIKE 'testmt.%' AND created_by = 'pytest-m1ru'",
        "DELETE FROM rule_rule_deps WHERE rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTRU%' OR created_by = 'pytest-m1ru') OR depends_on_rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTRU%' OR created_by = 'pytest-m1ru')",
        "DELETE FROM rule_version WHERE code LIKE 'TESTRU%' OR created_by = 'pytest-m1ru'",
        "DELETE FROM rule_set WHERE name LIKE 'TESTRU%' OR created_by = 'pytest-m1ru'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m1ru' OR event_code LIKE 'RULE_%'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m1mt' OR event_code LIKE 'DATASOURCE_%'",
        # M3-02 规则工作台（TESTRW / pytest-m3rw）：每条用例新建规则集+版本+指标，原先无清理规则，长期累积 350+
        "DELETE FROM absence_state WHERE rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTRW%' OR created_by = 'pytest-m3rw')",
        "DELETE FROM rule_rule_deps WHERE rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTRW%' OR created_by = 'pytest-m3rw') OR depends_on_rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTRW%' OR created_by = 'pytest-m3rw')",
        "DELETE FROM rule_version WHERE code LIKE 'TESTRW%' OR created_by = 'pytest-m3rw'",
        "DELETE FROM rule_set WHERE name LIKE 'TESTRW%' OR created_by = 'pytest-m3rw'",
        "DELETE FROM metric_sample WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE (name LIKE 'testrw.%' OR name LIKE 'TESTRW%') AND created_by = 'pytest-m3rw')",
        "DELETE FROM metric_aggregate WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE (name LIKE 'testrw.%' OR name LIKE 'TESTRW%') AND created_by = 'pytest-m3rw')",
        "DELETE FROM metric_definition WHERE (name LIKE 'testrw.%' OR name LIKE 'TESTRW%') AND created_by = 'pytest-m3rw'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m3rw'",
        # M1-DG 诊断域（TESTDG / pytest-m1dg）
        "DELETE FROM public.evidence WHERE run_id IN (SELECT run_id FROM public.analysis_run WHERE public_id LIKE 'TESTDG%' OR created_by = 'pytest-m1dg' OR incident_id IN (SELECT incident_id FROM public.incident WHERE biz_no LIKE 'TESTDG%' OR created_by = 'pytest-m1dg'))",
        "DELETE FROM public.analysis_run WHERE public_id LIKE 'TESTDG%' OR created_by = 'pytest-m1dg' OR incident_id IN (SELECT incident_id FROM public.incident WHERE biz_no LIKE 'TESTDG%' OR created_by = 'pytest-m1dg')",
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE business_key LIKE 'diagnosis:TESTDG%' OR created_by = 'pytest-m1dg')",
        "DELETE FROM job WHERE business_key LIKE 'diagnosis:TESTDG%' OR created_by = 'pytest-m1dg'",
        "DELETE FROM metric_sample WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'TESTDG%')",
        "DELETE FROM metric_aggregate WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'TESTDG%')",
        "DELETE FROM metric_definition WHERE name LIKE 'TESTDG%'",
        "DELETE FROM rule_rule_deps WHERE rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTDG%') OR depends_on_rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTDG%')",
        "DELETE FROM rule_version WHERE code LIKE 'TESTDG%' OR created_by = 'pytest-m1dg'",
        "DELETE FROM rule_set WHERE name LIKE 'TESTDG%' OR created_by = 'pytest-m1dg'",
        "DELETE FROM public.incident WHERE biz_no LIKE 'TESTDG%' OR public_id LIKE 'TESTDG%' OR created_by = 'pytest-m1dg'",
        # M4-55 工单域已下线（TESTWO / pytest-m1wo）：仅清理历史 outbox 记录
        "DELETE FROM outbox WHERE operation_key LIKE '%TESTWO-%' OR operation_key LIKE 'TESTWO%' OR public_id LIKE 'TESTWO%' OR created_by = 'pytest-m1wo'",
        # M1-PRB 探针域（TESTPRB / pytest-m1prb）
        # 注意：probe.public_id 是 ULID（01M9…），TESTPRB- 只出现在 name 上，
        # 只按 public_id 匹配会导致每次跑测试都残留探针（2026-12-11 实测）。
        "DELETE FROM probe_report WHERE probe_id IN (SELECT probe_id FROM probe WHERE public_id LIKE 'TESTPRB%' OR name LIKE 'TESTPRB%' OR created_by = 'pytest-m1prb') OR created_by LIKE 'probe:TESTPRB%'",
        "DELETE FROM probe_credential WHERE probe_id IN (SELECT probe_id FROM probe WHERE public_id LIKE 'TESTPRB%' OR name LIKE 'TESTPRB%' OR created_by = 'pytest-m1prb') OR created_by = 'pytest-m1prb'",
        "DELETE FROM probe_upgrade_history WHERE probe_id IN (SELECT probe_id FROM probe WHERE public_id LIKE 'TESTPRB%' OR name LIKE 'TESTPRB%' OR created_by = 'pytest-m1prb')",
        "DELETE FROM incident_alert WHERE alert_episode_id IN (SELECT episode_id FROM alert_episode WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'probe:TESTPRB%') OR created_by = 'pytest-m1prb')",
        "DELETE FROM delivery_processing WHERE delivery_id IN (SELECT delivery_id FROM alert_delivery WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'probe:TESTPRB%'))",
        "DELETE FROM alert_receive_log WHERE request_id LIKE 'probe-TESTPRB%' OR source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'probe:TESTPRB%')",
        "DELETE FROM alert_episode WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'probe:TESTPRB%')",
        "DELETE FROM alert_delivery WHERE source_id IN (SELECT source_id FROM alert_source WHERE code LIKE 'probe:TESTPRB%')",
        "DELETE FROM alert_source WHERE code LIKE 'probe:TESTPRB%' OR created_by = 'pytest-m1prb' OR name LIKE '%TESTPRB%'",
        "DELETE FROM audit_log WHERE event_code LIKE 'probe_%' AND subject_id LIKE 'TESTPRB%'",
        "DELETE FROM probe WHERE public_id LIKE 'TESTPRB%' OR name LIKE 'TESTPRB%' OR created_by = 'pytest-m1prb'",
        "DELETE FROM biz_no_seq WHERE prefix = 'PRB'",
        # M1-AS/RL 资产/图谱/发布域（TESTAS / pytest-m1as；先删子表与指针/历史）
        "DELETE FROM asset_alias WHERE asset_id IN (SELECT asset_id FROM asset WHERE public_id LIKE 'TESTAS%' OR created_by = 'pytest-m1as')",
        "DELETE FROM asset_match_pending WHERE resolved_asset_id IN (SELECT asset_id FROM asset WHERE public_id LIKE 'TESTAS%' OR created_by = 'pytest-m1as') OR source_type LIKE 'TESTAS%' OR created_by = 'pytest-m1as'",
        "DELETE FROM asset WHERE public_id LIKE 'TESTAS%' OR source_type LIKE 'TESTAS%' OR created_by = 'pytest-m1as'",
        # M4-27 资产自动发现：探针/数据源用例会写入真实资产表（origin=PROBE/DATASOURCE），
        # 按资产采集属性里的探针/数据源标识与创建者兜底清理，避免测试脏行堆积。
        "DELETE FROM asset_alias WHERE asset_id IN (SELECT asset_id FROM asset WHERE external_key LIKE 'TESTPRB%' OR external_key LIKE 'TESTAD%' OR attrs_json::text LIKE '%TESTPRB%' OR attrs_json::text LIKE '%TESTAD%' OR created_by = 'datasource.pytest-dsconn') OR alias LIKE 'TESTPRB%' OR alias LIKE 'TESTAD%'",
        "DELETE FROM asset_match_pending WHERE resolved_asset_id IN (SELECT asset_id FROM asset WHERE external_key LIKE 'TESTPRB%' OR external_key LIKE 'TESTAD%' OR attrs_json::text LIKE '%TESTPRB%' OR attrs_json::text LIKE '%TESTAD%' OR created_by = 'datasource.pytest-dsconn') OR external_key LIKE 'TESTPRB%' OR external_key LIKE 'TESTAD%' OR created_by IN ('pytest-m4ad', 'datasource.pytest-dsconn', 'probe.register')",
        "DELETE FROM asset WHERE external_key LIKE 'TESTPRB%' OR external_key LIKE 'TESTAD%' OR name LIKE 'TESTPRB%' OR name LIKE 'TESTAD%' OR attrs_json::text LIKE '%TESTPRB%' OR attrs_json::text LIKE '%TESTAD%' OR created_by = 'datasource.pytest-dsconn' OR created_by = 'pytest-m4ad'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m4ad'",
        "DELETE FROM release_activation_history WHERE release_id IN (SELECT release_id FROM release_record WHERE object_type = 'GRAPH' AND object_ref IN (SELECT CAST(build_id AS VARCHAR) FROM graph_build WHERE public_id LIKE 'TESTAS%' OR created_by = 'pytest-m1as')) OR created_by = 'pytest-m1as' OR object_type = 'TESTAS'",
        "DELETE FROM release_active_pointer WHERE release_id IN (SELECT release_id FROM release_record WHERE object_type = 'GRAPH' AND object_ref IN (SELECT CAST(build_id AS VARCHAR) FROM graph_build WHERE public_id LIKE 'TESTAS%' OR created_by = 'pytest-m1as')) OR created_by = 'pytest-m1as' OR object_type = 'TESTAS'",
        "DELETE FROM release_record WHERE object_type = 'GRAPH' AND object_ref IN (SELECT CAST(build_id AS VARCHAR) FROM graph_build WHERE public_id LIKE 'TESTAS%' OR created_by = 'pytest-m1as') OR created_by = 'pytest-m1as' OR object_type = 'TESTAS'",
        "DELETE FROM graph_build WHERE public_id LIKE 'TESTAS%' OR created_by = 'pytest-m1as'",
        "INSERT INTO biz_no_seq (prefix, seq) SELECT 'BLD', coalesce(max(cast(split_part(biz_no, '-', 3) AS bigint)), 0) FROM graph_build WHERE biz_no LIKE 'BLD-%' ON CONFLICT (prefix) DO UPDATE SET seq = greatest(biz_no_seq.seq, excluded.seq)",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m1as' OR event_code IN ('release_activated', 'release_rolled_back', 'graph_build_ready', 'graph_build_failed') AND subject_id LIKE 'TESTAS%'",
        # M3-03 图谱工作台（TESTGW / pytest-m3gw）
        "DELETE FROM public.incident WHERE created_by = 'pytest-m3gw' OR biz_no LIKE 'TESTGW%'",
        "DELETE FROM release_activation_history WHERE created_by = 'pytest-m3gw'",
        "DELETE FROM release_active_pointer WHERE created_by = 'pytest-m3gw'",
        "DELETE FROM release_record WHERE created_by = 'pytest-m3gw'",
        "DELETE FROM graph_build WHERE created_by = 'pytest-m3gw'",
        "DELETE FROM asset_alias WHERE asset_id IN (SELECT asset_id FROM asset WHERE source_type LIKE 'TESTGW%' OR created_by = 'pytest-m3gw')",
        "DELETE FROM asset WHERE source_type LIKE 'TESTGW%' OR created_by = 'pytest-m3gw'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m3gw'",
        "INSERT INTO biz_no_seq (prefix, seq) SELECT 'BLD', coalesce(max(cast(split_part(biz_no, '-', 3) AS bigint)), 0) FROM graph_build WHERE biz_no LIKE 'BLD-%' ON CONFLICT (prefix) DO UPDATE SET seq = greatest(biz_no_seq.seq, excluded.seq)",
        # M3-04 知识库/案例（TESTM3KB / pytest-m3kb）
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE name LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb') OR document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-m3kb' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb'))",
        "DELETE FROM outbox WHERE purpose = 'VECTOR_PURGE' AND operation_key IN (SELECT 'VECTOR_PURGE:' || doc_version_id::text FROM document_version WHERE created_by = 'pytest-m3kb')",
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-m3kb' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb')))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-m3kb' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb'))",
        "DELETE FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id::text FROM document_version WHERE created_by = 'pytest-m3kb' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb'))",
        "DELETE FROM document_version WHERE created_by = 'pytest-m3kb' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb')",
        "DELETE FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb'",
        "DELETE FROM knowledge_set WHERE name LIKE 'TESTM3KB%' OR created_by = 'pytest-m3kb'",
        "DELETE FROM review_record WHERE incident_id IN (SELECT incident_id FROM incident WHERE biz_no LIKE 'TESTM3KB%' OR public_id LIKE 'TESTM3KB%')",
        "DELETE FROM incident WHERE biz_no LIKE 'TESTM3KB%' OR public_id LIKE 'TESTM3KB%'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m3kb'",
        # 知识集 CRUD（TESTKSC / pytest-ksc）
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE name LIKE 'TESTKSC%' OR created_by = 'pytest-ksc') OR document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-ksc')",
        "DELETE FROM document_version WHERE created_by = 'pytest-ksc'",
        "DELETE FROM knowledge_document WHERE title LIKE 'TESTKSC%' OR created_by = 'pytest-ksc'",
        "DELETE FROM knowledge_set WHERE name LIKE 'TESTKSC%' OR created_by = 'pytest-ksc'",
        "DELETE FROM assistant_config WHERE name LIKE 'TESTKSC%' OR created_by = 'pytest-ksc'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-ksc'",
        # M2-AC 智能体配置与检索（TESTASST / pytest-m2ac）
        "DELETE FROM release_activation_history WHERE created_by = 'pytest-m2ac' OR release_id IN (SELECT release_id FROM release_record WHERE snapshot_json::text LIKE '%TESTASST%')",
        "DELETE FROM release_active_pointer WHERE created_by = 'pytest-m2ac' OR release_id IN (SELECT release_id FROM release_record WHERE snapshot_json::text LIKE '%TESTASST%')",
        "DELETE FROM release_record WHERE created_by = 'pytest-m2ac' OR snapshot_json::text LIKE '%TESTASST%'",
        "DELETE FROM assistant_config WHERE name LIKE 'TESTASST%' OR created_by = 'pytest-m2ac'",
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE name LIKE 'TESTASST%' OR created_by = 'pytest-m2ac')",
        "DELETE FROM knowledge_set WHERE name LIKE 'TESTASST%' OR created_by = 'pytest-m2ac'",
        # 服务授权管理面（TESTSA / pytest-sa）
        "DELETE FROM resource_grant WHERE created_by = 'pytest-sa' OR (subject_type = 'USER' AND subject_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTSA-%')) OR (subject_type = 'ROLE' AND subject_id IN (SELECT role_id FROM public.sys_role WHERE code LIKE 'TESTSA_%'))",
        "DELETE FROM audit_log WHERE created_by = 'pytest-sa'",
        "DELETE FROM assistant_config WHERE name LIKE 'TESTSA-%' OR created_by = 'pytest-sa'",
        "DELETE FROM asset_scope WHERE name LIKE 'TESTSA-%' OR created_by = 'pytest-sa'",
        "DELETE FROM tool_set WHERE name LIKE 'TESTSA-%' OR created_by = 'pytest-sa'",
        "DELETE FROM knowledge_set WHERE name LIKE 'TESTSA-%' OR created_by = 'pytest-sa'",
        "DELETE FROM asset WHERE source_type = 'TESTSA' OR created_by = 'pytest-sa'",
        "DELETE FROM public.sys_user WHERE username LIKE 'TESTSA-%' OR created_by = 'pytest-sa'",
        "DELETE FROM public.sys_role WHERE code LIKE 'TESTSA_%' OR created_by = 'pytest-sa'",
        # E2E 修复回归（TESTFX / pytest-e2efx；owner 授权用假 user_id 999001）
        "DELETE FROM public.resource_grant WHERE created_by = 'pytest-e2efx' OR (subject_type = 'USER' AND subject_id = 999001)",
        "DELETE FROM public.knowledge_set WHERE name LIKE 'TESTFX%' OR created_by = 'pytest-e2efx'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-e2efx'",
        # M4-64 知识库分类字典（TESTKC / pytest-kc）
        "DELETE FROM public.knowledge_set WHERE name LIKE 'TESTKC%' OR created_by = 'pytest-kc'",
        "DELETE FROM public.knowledge_category WHERE name LIKE 'TESTKC%' OR created_by = 'pytest-kc'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-kc'",
        # M4-14 Neo4j 连接管理（TESTGCN / pytest-gcn）
        "DELETE FROM public.graph_connection WHERE name LIKE 'TESTGCN%' OR created_by = 'pytest-gcn'",
        "DELETE FROM public.graph_build WHERE public_id LIKE 'TESTGCN%' OR created_by = 'pytest-gcn'",
        "DELETE FROM public.credential WHERE created_by = 'pytest-gcn'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-gcn'",
        # M4-13 对话策略（TESTCVP / pytest-cvp）
        "DELETE FROM public.message WHERE session_id IN (SELECT session_id FROM public.session_state WHERE public_id LIKE 'TESTCVP%' OR created_by = 'pytest-cvp') OR created_by = 'pytest-cvp'",
        "DELETE FROM public.session_state WHERE public_id LIKE 'TESTCVP%' OR created_by = 'pytest-cvp' OR user_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTCVP%' OR created_by = 'pytest-cvp')",
        "DELETE FROM public.release_activation_history WHERE created_by = 'pytest-cvp'",
        "DELETE FROM public.release_active_pointer WHERE created_by = 'pytest-cvp'",
        "DELETE FROM public.release_record WHERE created_by = 'pytest-cvp'",
        "DELETE FROM public.assistant_config WHERE name LIKE 'TESTCVP%' OR created_by = 'pytest-cvp'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-cvp' OR object_id LIKE 'TESTCVP%'",
        "DELETE FROM public.sys_user WHERE username LIKE 'TESTCVP%' OR created_by = 'pytest-cvp'",
        # M3-06 缺席规则（TESTABS / pytest-m3abs）
        "DELETE FROM absence_state WHERE created_by = 'pytest-m3abs' OR rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTABS%' OR created_by = 'pytest-m3abs')",
        "DELETE FROM rule_rule_deps WHERE rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTABS%' OR created_by = 'pytest-m3abs')",
        "DELETE FROM rule_version WHERE code LIKE 'TESTABS%' OR created_by = 'pytest-m3abs'",
        "DELETE FROM rule_set WHERE name LIKE 'TESTABS%' OR created_by = 'pytest-m3abs'",
        "DELETE FROM asset WHERE source_type = 'TESTABS' OR created_by = 'pytest-m3abs'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m3abs'",
        # M3-05 配置拆六类对象（TESTCFG / pytest-m3cfg）
        "DELETE FROM release_activation_history WHERE created_by = 'pytest-m3cfg'",
        "DELETE FROM release_active_pointer WHERE created_by = 'pytest-m3cfg'",
        "DELETE FROM release_record WHERE created_by = 'pytest-m3cfg'",
        "DELETE FROM assistant_config WHERE name LIKE 'TESTCFG%' OR created_by = 'pytest-m3cfg'",
        "DELETE FROM asset_scope WHERE name LIKE 'TESTCFG%' OR created_by = 'pytest-m3cfg'",
        "DELETE FROM tool_set WHERE name LIKE 'TESTCFG%' OR created_by = 'pytest-m3cfg'",
        "DELETE FROM rule_set WHERE name LIKE 'TESTCFG%' OR created_by = 'pytest-m3cfg'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m3cfg'",
        # M3-09 报表六项口径（TESTRPT / pytest-m3rpt）
        "DELETE FROM public.review_record WHERE created_by = 'pytest-m3rpt' OR incident_id IN (SELECT incident_id FROM public.incident WHERE public_id LIKE 'TESTRPT%' OR biz_no LIKE 'TESTRPT%' OR created_by = 'pytest-m3rpt')",
        "DELETE FROM public.analysis_run WHERE created_by = 'pytest-m3rpt' OR incident_id IN (SELECT incident_id FROM public.incident WHERE public_id LIKE 'TESTRPT%' OR biz_no LIKE 'TESTRPT%' OR created_by = 'pytest-m3rpt')",
        "DELETE FROM public.incident WHERE public_id LIKE 'TESTRPT%' OR biz_no LIKE 'TESTRPT%' OR created_by = 'pytest-m3rpt'",
        "DELETE FROM public.alert_episode WHERE public_id LIKE 'TESTRPT%' OR created_by = 'pytest-m3rpt'",
        "DELETE FROM public.asset WHERE created_by = 'pytest-m3rpt' OR external_key LIKE 'TESTRPT%' OR source_type = 'TESTRPT'",
        "DELETE FROM public.rule_version WHERE code LIKE 'TESTRPT%' OR created_by = 'pytest-m3rpt'",
        "DELETE FROM public.rule_set WHERE name LIKE 'TESTRPT%' OR created_by = 'pytest-m3rpt'",
        # M4-01 探针批量部署/升级回滚（TESTPRU / pytest-m4pru）
        "DELETE FROM public.probe_upgrade_history WHERE probe_id IN (SELECT probe_id FROM public.probe WHERE public_id LIKE 'TESTPRU%' OR name LIKE 'TESTPRU%' OR created_by = 'pytest-m4pru')",
        "DELETE FROM public.probe_report WHERE probe_id IN (SELECT probe_id FROM public.probe WHERE public_id LIKE 'TESTPRU%' OR name LIKE 'TESTPRU%' OR created_by = 'pytest-m4pru')",
        "DELETE FROM public.probe_credential WHERE probe_id IN (SELECT probe_id FROM public.probe WHERE public_id LIKE 'TESTPRU%' OR name LIKE 'TESTPRU%' OR created_by = 'pytest-m4pru')",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-m4pru' OR (subject_id LIKE 'TESTPRU%' AND event_code LIKE 'probe_%')",
        "DELETE FROM public.probe WHERE public_id LIKE 'TESTPRU%' OR name LIKE 'TESTPRU%' OR created_by = 'pytest-m4pru'",
        # M4-05 风险预测（TESTRSK / pytest-m4rsk）
        "DELETE FROM public.risk_forecast WHERE created_by = 'pytest-m4rsk' OR indicator_config_id IN (SELECT indicator_id FROM public.risk_indicator_config WHERE name LIKE 'TESTRSK%' OR created_by = 'pytest-m4rsk')",
        "DELETE FROM public.risk_indicator_config WHERE name LIKE 'TESTRSK%' OR created_by = 'pytest-m4rsk'",
        "DELETE FROM public.metric_sample WHERE created_by = 'pytest-m4rsk' OR metric_id IN (SELECT metric_id FROM public.metric_definition WHERE name LIKE 'TESTRSK%' OR created_by = 'pytest-m4rsk')",
        "DELETE FROM public.metric_aggregate WHERE metric_id IN (SELECT metric_id FROM public.metric_definition WHERE name LIKE 'TESTRSK%' OR created_by = 'pytest-m4rsk')",
        "DELETE FROM public.metric_definition WHERE name LIKE 'TESTRSK%' OR created_by = 'pytest-m4rsk'",
        "DELETE FROM public.asset WHERE source_type = 'TESTRSK' OR created_by = 'pytest-m4rsk'",
        # M4-02 容器发布（TESTCTR / pytest-m4ctr）
        "DELETE FROM public.approval_record WHERE applicant_id LIKE 'pytest-m4ctr%' OR approver_id LIKE 'pytest-m4ctr%' OR created_by LIKE 'pytest-m4ctr%'",
        "DELETE FROM public.deployment WHERE created_by LIKE 'pytest-m4ctr%' OR updated_by LIKE 'pytest-m4ctr%' OR project_id IN (SELECT project_id FROM public.container_project WHERE code LIKE 'TESTCTR%' OR created_by = 'pytest-m4ctr')",
        "DELETE FROM public.deploy_template WHERE code LIKE 'TESTCTR%' OR created_by = 'pytest-m4ctr'",
        "DELETE FROM public.deploy_environment WHERE code LIKE 'TESTCTR%' OR created_by = 'pytest-m4ctr'",
        "DELETE FROM public.container_version WHERE project_id IN (SELECT project_id FROM public.container_project WHERE code LIKE 'TESTCTR%' OR created_by = 'pytest-m4ctr') OR created_by = 'pytest-m4ctr'",
        "DELETE FROM public.container_project WHERE code LIKE 'TESTCTR%' OR created_by = 'pytest-m4ctr'",
        "DELETE FROM public.audit_log WHERE created_by LIKE 'pytest-m4ctr%' OR (subject_id LIKE 'TESTCTR%' AND event_code LIKE 'deployment_%')",
        "DELETE FROM public.asset WHERE source_type = 'TESTCTR' OR created_by = 'pytest-m4ctr'",
        # M4-04 用量配额与高级路由（TESTMDL / pytest-m4mdl）
        "DELETE FROM public.usage_log WHERE created_by = 'pytest-m4mdl' OR app_ref LIKE 'TESTMDL%' OR config_id IN (SELECT config_id FROM public.model_config WHERE model_name LIKE 'TESTMDL%' OR created_by = 'pytest-m4mdl')",
        "DELETE FROM public.model_quota WHERE subject_ref LIKE 'TESTMDL%' OR created_by = 'pytest-m4mdl'",
        "DELETE FROM public.model_route WHERE route_key LIKE 'TESTMDL%' OR config_id IN (SELECT config_id FROM public.model_config WHERE model_name LIKE 'TESTMDL%' OR created_by = 'pytest-m4mdl')",
        "DELETE FROM public.model_config WHERE model_name LIKE 'TESTMDL%' OR created_by = 'pytest-m4mdl'",
        "DELETE FROM public.model_provider WHERE name LIKE 'TESTMDL%' OR created_by = 'pytest-m4mdl'",
        # M4-19 模型接入目录（TESTMDL2 / pytest-cat）
        "DELETE FROM public.model_route WHERE created_by = 'pytest-cat' OR config_id IN (SELECT config_id FROM public.model_config WHERE model_name LIKE 'TESTMDL2%' OR created_by = 'pytest-cat') OR fallback_config_id IN (SELECT config_id FROM public.model_config WHERE model_name LIKE 'TESTMDL2%' OR created_by = 'pytest-cat')",
        "DELETE FROM public.model_config WHERE model_name LIKE 'TESTMDL2%' OR created_by = 'pytest-cat'",
        "DELETE FROM public.model_provider WHERE name LIKE 'TESTMDL2%' OR created_by = 'pytest-cat'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-cat'",
        # M4-43 模型能力规格（TESTCAP / pytest-caps）
        "DELETE FROM public.model_route WHERE created_by = 'pytest-caps' OR config_id IN (SELECT config_id FROM public.model_config WHERE model_name LIKE 'TESTCAP%' OR created_by = 'pytest-caps')",
        "DELETE FROM public.model_config WHERE model_name LIKE 'TESTCAP%' OR created_by = 'pytest-caps'",
        "DELETE FROM public.model_provider WHERE name LIKE 'TESTCAP%' OR created_by = 'pytest-caps'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-caps'",
        # M4-03 开放 API / 内嵌令牌（TESTEMB / pytest-m4emb）
        "DELETE FROM public.usage_log WHERE created_by = 'pytest-m4emb' OR app_ref LIKE 'TESTEMB%' OR api_key_id IN (SELECT api_key_id FROM public.sys_api_key WHERE name LIKE 'TESTEMB%' OR owner_app LIKE 'TESTEMB%' OR created_by = 'pytest-m4emb')",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-m4emb' OR (subject_id LIKE 'TESTEMB%' AND event_code LIKE 'openapi_%')",
        "DELETE FROM public.embed_token WHERE assistant_ref LIKE 'TESTEMB%' OR created_by = 'pytest-m4emb'",
        "DELETE FROM public.sys_api_key WHERE name LIKE 'TESTEMB%' OR owner_app LIKE 'TESTEMB%' OR created_by = 'pytest-m4emb'",
        "DELETE FROM public.release_activation_history WHERE created_by = 'pytest-m4emb'",
        "DELETE FROM public.release_active_pointer WHERE created_by = 'pytest-m4emb'",
        "DELETE FROM public.release_record WHERE created_by = 'pytest-m4emb'",
        "DELETE FROM public.assistant_config WHERE name LIKE 'TESTEMB%' OR created_by = 'pytest-m4emb'",
        "DELETE FROM public.model_quota WHERE subject_ref LIKE 'TESTEMB%' OR created_by = 'pytest-m4emb'",
        # M4-06 外部工单 HTTP 已随 M4-55 下线（TESTTKT / pytest-m4tkt）：仅清理事件与审计
        "DELETE FROM public.incident WHERE biz_no LIKE 'TESTTKT%' OR public_id LIKE 'TESTTKT%' OR created_by = 'pytest-m4tkt'",
        "DELETE FROM public.audit_log WHERE created_by = 'pytest-m4tkt' OR subject_id LIKE 'TESTTKT%'",
        "DELETE FROM public.evidence WHERE run_id IN (SELECT run_id FROM public.analysis_run WHERE public_id LIKE 'TESTWO%' OR created_by = 'pytest-m1wo' OR incident_id IN (SELECT incident_id FROM public.incident WHERE biz_no LIKE 'TESTWO%' OR created_by = 'pytest-m1wo'))",
        "DELETE FROM public.analysis_run WHERE public_id LIKE 'TESTWO%' OR created_by = 'pytest-m1wo' OR incident_id IN (SELECT incident_id FROM public.incident WHERE biz_no LIKE 'TESTWO%' OR created_by = 'pytest-m1wo')",
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE business_key LIKE 'diagnosis:TESTWO%' OR created_by = 'pytest-m1wo')",
        "DELETE FROM job WHERE business_key LIKE 'diagnosis:TESTWO%' OR created_by = 'pytest-m1wo'",
        "DELETE FROM metric_sample WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'TESTWO%')",
        "DELETE FROM metric_aggregate WHERE metric_id IN (SELECT metric_id FROM metric_definition WHERE name LIKE 'TESTWO%')",
        "DELETE FROM metric_definition WHERE name LIKE 'TESTWO%'",
        "DELETE FROM rule_rule_deps WHERE rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTWO%') OR depends_on_rule_version_id IN (SELECT rule_version_id FROM rule_version WHERE code LIKE 'TESTWO%')",
        "DELETE FROM rule_version WHERE code LIKE 'TESTWO%' OR created_by = 'pytest-m1wo'",
        "DELETE FROM rule_set WHERE name LIKE 'TESTWO%' OR created_by = 'pytest-m1wo'",
        "DELETE FROM public.incident WHERE biz_no LIKE 'TESTWO%' OR public_id LIKE 'TESTWO%' OR created_by = 'pytest-m1wo'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m1wo' OR event_code = 'work_order_transition'",
        "DELETE FROM biz_no_seq WHERE prefix = 'TCK'",
        # M4-39 知识加工清洗策略（TESTSCC / pytest-clean）
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-clean'))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-clean')",
        "DELETE FROM knowledge_set_member WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-clean')",
        "DELETE FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id FROM document_version WHERE created_by = 'pytest-clean')",
        "DELETE FROM document_version WHERE created_by = 'pytest-clean'",
        "DELETE FROM knowledge_document WHERE created_by = 'pytest-clean'",
        "DELETE FROM knowledge_clean_strategy WHERE name LIKE 'TESTSCC%' OR created_by = 'pytest-clean'",
        "DELETE FROM audit_log WHERE created_by = 'pytest-clean'",
        # 兜底：来源已被删除的孤儿发作（episode.merge 自动建行，无来源即无效）
        "DELETE FROM public.incident_alert WHERE alert_episode_id IN (SELECT episode_id FROM public.alert_episode WHERE source_id IS NOT NULL AND source_id NOT IN (SELECT source_id FROM public.alert_source))",
        # 兜底：没有任何告警成员的自动关联事件（测试fixture先删发作导致孤儿）
        "DELETE FROM public.review_record WHERE incident_id IN (SELECT incident_id FROM public.incident WHERE created_by = 'incident.associate' AND incident_id NOT IN (SELECT incident_id FROM public.incident_alert))",
        "DELETE FROM public.analysis_run WHERE incident_id IN (SELECT incident_id FROM public.incident WHERE created_by = 'incident.associate' AND incident_id NOT IN (SELECT incident_id FROM public.incident_alert))",
        "DELETE FROM public.incident WHERE created_by = 'incident.associate' AND incident_id NOT IN (SELECT incident_id FROM public.incident_alert)",
        "DELETE FROM public.alert_episode WHERE source_id IS NOT NULL AND source_id NOT IN (SELECT source_id FROM public.alert_source)",
    ]
    with kingbase_engine.begin() as conn:
        for stmt in stmts:
            table = stmt.split("FROM")[1].split("WHERE")[0].strip().split(".", 1)[-1]
            exists = conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = :t"
                ),
                {"t": table},
            ).scalar()
            if exists:
                conn.execute(text(stmt))
