# -*- coding: utf-8 -*-
"""模拟业务场景一键铺底：指标定义+越线样本 → 诊断规则发布 → 告警→事件 →
诊断编排（规则评估+建单意图）→ 风险预测 → 事件复核（报表数据）。
跑完后各页面都有真实数据可看。"""
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import psycopg2  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401

BASE = "http://127.0.0.1:8000"
TAG = "DEMO" + time.strftime("%m%d%H%M")
eng = create_engine("kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")

login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}


def call(method, path, **kw):
    r = httpx.request(method, BASE + path, headers=H, timeout=120, **kw)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"raw": r.text[:200]}


print("== 1. 业务指标定义 + 越线样本（order-db / order-api）==")
with eng.begin() as c:
    c.execute(text(
        "INSERT INTO public.metric_definition (name, display_name, unit, "
        "sample_period_s, source_type, aggregation, missing_policy, enabled, "
        "created_by, updated_by) "
        "VALUES ('db.connection_usage', '数据库连接数使用率', 'percent', 60, "
        "'CONNECTOR', 'AVG', 'UNKNOWN', true, 'demo', 'demo') "
        "ON CONFLICT DO NOTHING"))
    c.execute(text(
        "INSERT INTO public.metric_definition (name, display_name, unit, "
        "sample_period_s, source_type, aggregation, missing_policy, enabled, "
        "created_by, updated_by) "
        "VALUES ('http.5xx_rate', 'HTTP 5xx 错误率', 'percent', 60, "
        "'CONNECTOR', 'AVG', 'UNKNOWN', true, 'demo', 'demo') "
        "ON CONFLICT DO NOTHING"))
    mid_db = c.execute(text(
        "SELECT metric_id FROM public.metric_definition WHERE name='db.connection_usage'")).scalar()
    mid_api = c.execute(text(
        "SELECT metric_id FROM public.metric_definition WHERE name='http.5xx_rate'")).scalar()
print("metric ids:", mid_db, mid_api)

import datetime as dt  # noqa: E402

now = dt.datetime.now(dt.timezone.utc)
rows = []
# order-db 连接使用率：60 分钟内从 72% 爬到 96%（最后 10 分钟持续 ≥90%）
for i in range(60, -1, -1):
    ts = now - dt.timedelta(minutes=i)
    v = 72 + (96 - 72) * (60 - i) / 60.0
    rows.append({"metric_id": mid_db, "asset_id": 1403, "ts": ts,
                 "value_num": round(v, 1), "source_batch": TAG,
                 "quality": "GOOD", "created_by": "demo"})
# order-api 5xx 错误率：最后 15 分钟尖峰
for i in range(15, -1, -1):
    ts = now - dt.timedelta(minutes=i)
    v = 0.5 + 8.0 * (15 - i) / 15.0
    rows.append({"metric_id": mid_api, "asset_id": 1402, "ts": ts,
                 "value_num": round(v, 2), "source_batch": TAG,
                 "quality": "GOOD", "created_by": "demo"})
with eng.begin() as c:
    c.execute(text(
        "INSERT INTO public.metric_sample (metric_id, asset_id, ts, value_num, "
        "source_batch, quality, created_by) "
        "VALUES (:metric_id, :asset_id, :ts, :value_num, :source_batch, :quality, :created_by)"),
        [{"metric_id": r["metric_id"], "asset_id": r["asset_id"], "ts": r["ts"],
          "value_num": r["value_num"], "source_batch": r["source_batch"],
          "quality": r["quality"], "created_by": "demo"} for r in rows])
print("samples inserted:", len(rows))

print("\n== 2. 发布诊断规则（连接压力 + 建单动作）==")
RULE_BODY = {
    "code": f"DEMO_CONN_PRESSURE_{TAG}",
    "version": 1,
    "enabled": True,
    "scope": {"environment": "production"},
    "trigger": {"event_type": "http_502"},
    "conditions": {"all": [
        {"metric": "db.connection_usage", "operator": "gte", "value": 90,
         "unit": "percent", "duration_s": 300, "min_coverage_ratio": 0.8,
         "max_sample_gap_s": 120}]},
    "time": {"basis": "occurred_at", "min_delay_s": 0, "max_delay_s": 3600},
    "topology": {"relationship": "DEPENDS_ON", "direction": "reverse", "max_depth": 2},
    "exclusions": [],
    "evidence": {"required": ["anchor_alert"], "supporting": []},
    "conclusion": {"code": "suspected_connection_pressure", "severity": "high"},
    "actions": [{"type": "create_ticket", "policy": "once_per_incident"}],
}
def data_of(b):
    d = b.get("data")
    return d if d is not None else b


st, b = call("POST", "/api/v1/rules/drafts", json={"body": RULE_BODY})
if st != 200:
    # 编码冲突（重复运行）→ 换编码重试
    RULE_BODY["code"] = f"DEMO_CONN_PRESSURE_{TAG}B"
    st, b = call("POST", "/api/v1/rules/drafts", json={"body": RULE_BODY})
draft = data_of(b)
vid = draft.get("rule_version_id")
print("draft:", st, "version_id:", vid, "issues:", len(draft.get("validation_issues") or []))

detail = data_of(call("GET", f"/api/v1/rules/{vid}")[1])
st, b = call("POST", f"/api/v1/rules/{vid}/publish",
             json={"expected_revision": int(detail["revision"])})
print("publish:", st, json.dumps(b, ensure_ascii=False)[:300])

print("\n== 3. 模拟告警（促销夜 order-api 故障）==")
now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
alerts = [
    {"delivery_key": f"{TAG}-a1", "alert_type": "http_502", "occurred_at": now_iso,
     "environment": "production", "labels": {"service": "order-api", "error": "502"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}},
    {"delivery_key": f"{TAG}-a2", "alert_type": "pool_exhausted", "occurred_at": now_iso,
     "environment": "production", "labels": {"service": "order-api", "pool_usage": "96%"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}},
    {"delivery_key": f"{TAG}-a3", "alert_type": "db_slow_query", "occurred_at": now_iso,
     "environment": "production", "labels": {"service": "order-api", "downstream": "order-db"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}},
]
ing = httpx.post(f"{BASE}/api/v1/ingest/alerts", timeout=60,
                 headers={"Authorization": H["Authorization"]}, json={"items": alerts})
print("ingest:", ing.status_code, ing.json().get("data", {}).get("accepted"))

incident_ref = ""
deadline = time.time() + 90
while time.time() < deadline:
    time.sleep(3)
    st, b = call("GET", "/api/v1/incidents?page=1&pageSize=10")
    items = data = b.get("data")
    items = items.get("items") if isinstance(items, dict) else items
    row = next((r for r in (items or []) if str(r.get("title") or "") == "http_502 事件"), None)
    if row:
        incident_ref = str(row.get("bizNo") or row.get("biz_no") or row.get("publicId"))
        break
print("incident:", incident_ref)

print("\n== 4. 触发诊断编排（规则评估 → 事实卡 → 建单意图 → 自动工单）==")
st, b = call("GET", f"/api/v1/incidents/{incident_ref}")
iid = data_of_b = b.get("data", {}).get("incidentId") or b.get("data", {}).get("incident_id")

import sys  # noqa: E402
sys.path.insert(0, ".")
from backend.core.modules.diagnosis.service import DiagnosisService  # noqa: E402
from backend.shared.persistence.base import _get_default_sessionmaker  # noqa: E402

sm = _get_default_sessionmaker()
with sm() as s, s.begin():
    out = DiagnosisService().submit_diagnosis(
        s, incident_id=int(iid), rule_version_id=int(vid),
        window={"start": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=70)).isoformat(),
                "end": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=10)).isoformat()},
        trigger="MANUAL")
print("diagnosis submit:", json.dumps(out, ensure_ascii=False, default=str)[:300])

print("\n== 5. 风险预测（趋势外推）==")
st, b = call("POST", "/api/v1/risk-indicators", json={
    "name": f"演示-连接数使用率风险-{TAG}",
    "metric": "db.connection_usage",
    "scope": {"all": True},
    "window_s": 1800, "forecast_s": 600, "sample_s": 60,
    "recovery_threshold_s": 300, "enabled": True})
risk = data_of(b)
rid = (risk or {}).get("indicatorId") or (risk or {}).get("indicator_id") or (risk or {}).get("id")
print("indicator:", st, rid)
st, b = call("POST", f"/api/v1/risk-indicators/{rid}/run")
print("risk run:", st, json.dumps(data_of(b), ensure_ascii=False)[:200])

print("\n== 6. 事件复核（报表数据）==")
st, b = call("GET", f"/api/v1/incidents/{incident_ref}")
detail = data_of(b) or {}
rev = detail.get("revision")
st, b = call("POST", f"/api/v1/incidents/{incident_ref}/reviews", timeout=60, json={
    "actual_root_cause": "连接池配置不足 + order-db 慢查询叠加导致连接数打满（演示复盘）",
    "cause_code": "connection_pressure", "basis": "指标样本 + 拓扑影响面 + 历史案例（RCA手册）",
    "disposal_result": "连接池 20→50，慢查询加索引", "expected_revision": rev})
print("review:", st)

print("\n===== 完成。去这些页面看效果 =====")
print("事件中心：事件 INC-{ref} 详情（事实卡/复核记录/关联工单）".replace("{ref}", incident_ref))
print("工单列表：诊断编排自动建单（如规则评估产生建单意图）")
print("风险预测：预测结果表（含命中/预计触线时间）")
print("报表分析：时间窗选今天 → 六项口径有样本")
print("任务中心：diagnosis.execute 等后台任务执行记录")
