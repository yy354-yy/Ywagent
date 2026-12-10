"""M1 E2E 共享前置与清理（TESTE2E 前缀；每个用例独立可重跑）。

- build_e2e_env：一次搭建最小闭环前置——资产拓扑 YAML 导入并发布、
  metric_definition 登记 connection_usage（可选造样本）、alert_source 登记、
  §4.4 裁剪版 DB_CONNECTION_PRESSURE 规则 YAML 导入 + 发布、内置工单目标。
- cleanup_e2e：按 TESTE2E / pytest-e2e 标记全量清理本前缀写入的行
  （先子表后主表；incident 经发作反查；job 经 analysis_run.job_id 反查）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from backend.core.modules.alert.models import (
    AlertSource,
    AlertSourceContract,
)
from backend.core.modules.metric.models import MetricDefinition

OP = "pytest-e2e"
ENV = "TESTE2E"
CMDB = "TESTE2E-cmdb"

# 贯穿样例时间（05 §1 主链路，Asia/Shanghai 22:00:14 / 22:01:02）
TZ_CN = timedelta(hours=8)
ANCHOR_AT = datetime(2026, 12, 1, 22, 0, 14, tzinfo=UTC) - TZ_CN  # UTC 14:00:14
SYMPTOM_AT = datetime(2026, 12, 1, 22, 1, 2, tzinfo=UTC) - TZ_CN  # UTC 14:01:02


def uid() -> str:
    return uuid.uuid4().hex[:10]


def _in(ids: list[int]) -> str:
    return ",".join(str(int(i)) for i in ids) or "NULL"


# ------------------------------------------------------------------ 拓扑

TOPO_YAML_TMPL = """
assets:
  - asset_type: BusinessSystem
    name: TESTE2E-sys-{u}
    source_type: TESTE2E-cmdb
    external_key: TESTE2E-syskey-{u}
    environment: TESTE2E
  - asset_type: DatabaseInstance
    name: TESTE2E-db-{u}
    source_type: TESTE2E-cmdb
    external_key: TESTE2E-dbkey-{u}
    environment: TESTE2E
  - asset_type: Application
    name: TESTE2E-app-{u}
    source_type: TESTE2E-cmdb
    external_key: TESTE2E-appkey-{u}
    environment: TESTE2E
relations:
  - type: DEPENDS_ON
    from: TESTE2E-appkey-{u}
    to: TESTE2E-dbkey-{u}
    environment: TESTE2E
  - type: CONTAINS
    from: TESTE2E-syskey-{u}
    to: TESTE2E-appkey-{u}
    environment: TESTE2E
"""


def import_topology(builds: list[int]) -> dict:
    """BusinessSystem→Application→DatabaseInstance 链：导入 + 发布（active_build_id）。"""
    from backend.core.modules.topology.service import TopologyService

    u = uid()
    built = TopologyService().import_assets_yaml(
        TOPO_YAML_TMPL.format(u=u), publish=True, operator=OP)
    builds.append(int(built["build_id"]))
    return {
        "build_id": int(built["build_id"]),
        "release_id": built["release_id"],
        "db_external_key": f"TESTE2E-dbkey-{u}",
        "sys_external_key": f"TESTE2E-syskey-{u}",
        "app_external_key": f"TESTE2E-appkey-{u}",
    }


def db_asset_id(db, external_key: str) -> int:
    """M4-56：资产表已下线，对象标识按外部键哈希计算。"""
    from backend.shared.identity.object_key import object_id

    return object_id(external_key, source_type="TESTE2E-cmdb")


# ------------------------------------------------------------------ 指标

METRIC_BASE = datetime(2026, 12, 1, 13, 55, 14, tzinfo=UTC)  # UTC，覆盖 21:55:14+08 起


def register_metric(db, name: str | None = None):
    md = MetricDefinition(
        name=name or f"db.connection_usage.teste2e.{uid()}",
        unit="percent", sample_period_s=60, source_type="CONNECTOR",
        aggregation="AVG", missing_policy="UNKNOWN", created_by=OP,
    )
    db.add(md)
    db.commit()
    return md


def ingest_usage_samples(db, metric_id: int, asset_id: int, *, count: int = 6,
                         value: float = 96.4) -> datetime:
    """真实 metric_sample 行：60s 间隔、值超阈值；返回窗口基点（首点时间）。"""
    from backend.core.modules.metric.service import MetricService

    base = METRIC_BASE
    samples = [{
        "metric_id": metric_id, "asset_id": asset_id,
        "ts": base + timedelta(seconds=60 * i), "value": value,
        "source_batch": f"TESTE2E-b-{uid()}",
    } for i in range(count)]
    assert MetricService().ingest_samples(db, samples) == count
    db.commit()
    return base


# ------------------------------------------------------------------ 规则

RULE_YAML_TMPL = """
code: TESTE2E_RULE_{u2}
version: 1
enabled: true
scope:
  environment: TESTE2E
trigger:
  event_type: db_connections_high
conditions:
  all:
    - metric: {metric}
      operator: gte
      value: 90
      unit: percent
      duration_s: 300
      min_coverage_ratio: 0.8
      max_sample_gap_s: 90
time:
  basis: occurred_at
  min_delay_s: 0
  max_delay_s: 300
{topology_block}exclusions:
  - maintenance_window
  - asset_disabled
evidence:
  required: [anchor_alert, symptom_alert]
  supporting: []
conclusion:
  code: suspected_connection_pressure
  severity: high
actions:
  - type: notify
    policy: {policy}
"""

TOPOLOGY_BLOCK = """topology:
  relationship: DEPENDS_ON
  direction: reverse
  max_depth: 2
"""


def publish_rule(db, metric_name: str, policy: str, *, with_topology: bool = False):
    """§4.4 裁剪版规则：YAML 导入草稿 → 发布（PUBLISHED 不可变）。"""
    from backend.core.modules.rule_mgmt.models import RuleVersion
    from backend.core.modules.rule_mgmt.service import RuleService

    u = uid()
    yaml_text = RULE_YAML_TMPL.format(
        u=u, u2=u.upper(), metric=metric_name, policy=policy,
        topology_block=TOPOLOGY_BLOCK if with_topology else "",
    )
    svc = RuleService()
    draft = svc.import_yaml(db, yaml_text, user=OP)
    rv_row = db.get(RuleVersion, draft["rule_version_id"])
    db.refresh(rv_row)
    published = svc.publish(db, draft["rule_version_id"], user=OP,
                            expected_revision=int(rv_row.revision))
    db.commit()

    rv = db.get(RuleVersion, published["rule_version_id"])
    assert rv is not None and rv.status == "PUBLISHED"
    return rv


# ------------------------------------------------------------------ 告警来源

def make_source(db) -> AlertSource:
    src = AlertSource(
        public_id="TESTE2E" + uid(),
        code=f"TESTE2E{uid()}",
        name="TESTE2E 来源",
        source_type="WEBHOOK",
        auth_type="CREDENTIAL",
        source_token=f"TESTE2E-tok-{uid()}",
        status="ACTIVE",
        rate_limit_per_min=10000,
        created_by=OP,
    )
    db.add(src)
    db.flush()
    db.add(AlertSourceContract(
        source_id=src.source_id,
        supports_retry=True, supports_backfill=False,
        delivery_id_field="delivery_key", retry_window_s=300,
        max_batch_size=500, reconciliation_mode="DELIVERY_LOG",
        recovery_confirm_window_s=300, no_recovery_timeout_s=86400,
        created_by=OP,
    ))
    db.commit()
    return src


# ------------------------------------------------------------------ 环境组装

def build_e2e_env(db, *, with_metric_samples: bool = True,
                  with_topology: bool = False) -> dict:
    """一键前置：拓扑发布 + 指标登记(+样本) + 来源 + 规则发布。

    M4-55 起工单域下线：规则动作为 notify（无渠道时安全跳过，不产生外部副作用）。
    """
    builds: list[int] = []
    topo = import_topology(builds)
    asset_id = db_asset_id(db, topo["db_external_key"])
    md = register_metric(db)
    base = None
    if with_metric_samples:
        base = ingest_usage_samples(db, md.metric_id, asset_id)
    rv = publish_rule(db, md.name, "TESTE2E-notify", with_topology=with_topology)
    source = make_source(db)
    return {
        "topo": topo, "builds": builds, "asset_id": asset_id,
        "metric": md, "metric_base": base,
        "rule": rv, "source": source,
    }


def window_for(base: datetime, seconds: int = 300, asset_id: int | None = None) -> dict:
    w: dict = {"start": base.isoformat(),
               "end": (base + timedelta(seconds=seconds)).isoformat()}
    if asset_id is not None:
        w["asset_id"] = asset_id
    return w


# ------------------------------------------------------------------ 清理

def cleanup_e2e(engine) -> None:
    """按 TESTE2E / pytest-e2e 标记清理；先反查 id 集合，再按依赖序删除。"""
    def _ids(conn, sql: str) -> list[int]:
        return [int(r[0]) for r in conn.execute(text(sql))]

    with engine.begin() as conn:
        src_ids = _ids(conn, f"SELECT source_id FROM alert_source "
                             f"WHERE public_id LIKE 'TESTE2E%' OR created_by = '{OP}'")
        ep_sql = (f"SELECT episode_id FROM alert_episode WHERE source_id IN ({_in(src_ids)}) "
                  f"OR created_by = '{OP}'") if src_ids else "SELECT 0 WHERE 1=0"
        ep_ids = _ids(conn, ep_sql)
        inc_sql = (f"SELECT DISTINCT incident_id FROM incident WHERE incident_id IN "
                   f"(SELECT incident_id FROM incident_alert WHERE alert_episode_id "
                   f"IN ({_in(ep_ids)})) OR created_by = '{OP}'") \
            if ep_ids else "SELECT 0 WHERE 1=0"
        inc_ids = _ids(conn, inc_sql)
        run_sql = (f"SELECT run_id FROM analysis_run WHERE incident_id IN ({_in(inc_ids)}) "
                   f"OR created_by = '{OP}'") if inc_ids else "SELECT 0 WHERE 1=0"
        run_ids = _ids(conn, run_sql)
        job_ids = _ids(conn, f"SELECT job_id FROM job WHERE created_by = '{OP}'")
        if run_ids:  # 兜底：biz_no 为 INC 序列无法前缀匹配，经 run 反查 job
            job_ids += _ids(conn, f"SELECT job_id FROM job WHERE job_id IN "
                                  f"(SELECT job_id FROM analysis_run "
                                  f"WHERE run_id IN ({_in(run_ids)}))")
        inc_text = ",".join(f"'{i}'" for i in inc_ids)

        stmts = [
            f"DELETE FROM outbox WHERE operation_key LIKE '%TESTE2E%' "
            f"OR operation_key LIKE '%teste2e%' OR created_by = '{OP}'",
            f"DELETE FROM evidence WHERE run_id IN ({_in(run_ids)}) OR created_by = '{OP}'",
            f"DELETE FROM analysis_run WHERE run_id IN ({_in(run_ids)}) OR created_by = '{OP}'",
            f"DELETE FROM job_attempt WHERE job_id IN ({_in(job_ids)})",
            f"DELETE FROM job WHERE job_id IN ({_in(job_ids)})",
            f"DELETE FROM review_record WHERE incident_id IN ({_in(inc_ids)}) "
            f"OR created_by = '{OP}'",
            f"DELETE FROM audit_log WHERE created_by = '{OP}' "
            f"OR (event_code = 'incident_review' AND object_id IN ({inc_text or 'NULL'}))",
            f"DELETE FROM incident_alert WHERE incident_id IN ({_in(inc_ids)}) "
            f"OR alert_episode_id IN ({_in(ep_ids)}) OR created_by = '{OP}'",
            f"DELETE FROM incident WHERE incident_id IN ({_in(inc_ids)}) "
            f"OR created_by = '{OP}'",
            f"DELETE FROM alert_episode WHERE episode_id IN ({_in(ep_ids)})",
            f"DELETE FROM delivery_processing WHERE delivery_id IN (SELECT delivery_id "
            f"FROM alert_delivery WHERE source_id IN ({_in(src_ids)}))",
            f"DELETE FROM alert_receive_log WHERE source_id IN ({_in(src_ids)}) "
            f"OR request_id LIKE 'TESTE2E%' OR created_by = '{OP}'",
            f"DELETE FROM alert_delivery WHERE source_id IN ({_in(src_ids)})",
            f"DELETE FROM alert_source_contract WHERE source_id IN ({_in(src_ids)}) "
            f"OR created_by = '{OP}'",
            f"DELETE FROM alert_source WHERE source_id IN ({_in(src_ids)})",
            f"DELETE FROM metric_sample WHERE metric_id IN (SELECT metric_id "
            f"FROM metric_definition WHERE name LIKE 'TESTE2E%' "
            f"OR name LIKE '%teste2e%') OR created_by = '{OP}'",
            "DELETE FROM metric_aggregate WHERE metric_id IN (SELECT metric_id "
            "FROM metric_definition WHERE name LIKE 'TESTE2E%' "
            "OR name LIKE '%teste2e%')",
            f"DELETE FROM metric_definition WHERE name LIKE 'TESTE2E%' "
            f"OR name LIKE '%teste2e%' OR created_by = '{OP}'",
            "DELETE FROM rule_rule_deps WHERE rule_version_id IN (SELECT rule_version_id "
            "FROM rule_version WHERE code LIKE 'TESTE2E%')",
            f"DELETE FROM rule_version WHERE code LIKE 'TESTE2E%' OR created_by = '{OP}'",
            f"DELETE FROM rule_set WHERE name LIKE 'TESTE2E%' OR created_by = '{OP}'",
            f"DELETE FROM release_activation_history WHERE created_by = '{OP}'",
            f"DELETE FROM release_active_pointer WHERE created_by = '{OP}'",
            f"DELETE FROM release_record WHERE created_by = '{OP}'",
            f"DELETE FROM graph_build WHERE created_by = '{OP}' "
            f"OR public_id LIKE 'TESTE2E%'",
            f"DELETE FROM audit_log WHERE event_code IN ('release_activated', "
            f"'release_rolled_back', 'graph_build_ready', 'graph_build_failed') "
            f"AND created_by = '{OP}'",
        ]
        for stmt in stmts:
            conn.execute(text(stmt))


def cleanup_neo4j(builds: list[int]) -> None:
    if not builds:
        return
    try:
        from backend.core.infrastructure.neo4j.adapter import GraphAdapter

        adapter = GraphAdapter()
        for bid in builds:
            try:
                adapter.cleanup_build(int(bid))
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 — Neo4j 不可达时静默（业务库行已清）
        pass
