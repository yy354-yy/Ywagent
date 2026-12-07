# -*- coding: utf-8 -*-
"""模拟故障：告警→事件→诊断编排（规则评估+建单）→ 验证工单自动创建。"""
import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import psycopg2
from sqlalchemy import text as _t
from backend.core.modules.diagnosis.service import DiagnosisService
from backend.shared.persistence.base import _get_default_sessionmaker

BASE = "http://127.0.0.1:8000"
TAG = time.strftime("%H%M%S") + uuid.uuid4().hex[:4]

login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}

# 找最新已发布的 DEMO 规则
r = httpx.get(f"{BASE}/api/v1/rules?status=PUBLISHED", headers=H, timeout=30).json()["data"]
items = r.get("items") if isinstance(r, dict) else r
row = sorted((items or []), key=lambda x: x.get("ruleVersionId") or x.get("rule_version_id") or 0)[-1]
vid = row.get("ruleVersionId") or row.get("rule_version_id")
print("published rule version:", vid)

# 造告警来源（ingest 需要来源 token 而非管理员 JWT）
conn = psycopg2.connect(host="192.168.27.129", port=54321, dbname="yw_agent",
                        user="ywops", password="ywops-kingbase-2026", connect_timeout=8)
conn.autocommit = True
cur = conn.cursor()
src_code = f"DEMO-{TAG}-src"
src_token = f"DEMO-{TAG}-token"
cur.execute("SELECT 1 FROM public.alert_source WHERE code = %s", (src_code,))
if not cur.fetchone():
    cur.execute(
        "INSERT INTO public.alert_source (public_id, code, name, source_type, "
        "auth_type, status, source_token, rate_limit_per_min, bp_concurrency, "
        "bp_batch_max, circuit_state, revision, created_at, created_by, "
        "updated_at, updated_by) VALUES (%s, %s, %s, 'PUSH', 'TOKEN', 'ACTIVE', "
        "%s, 6000, 8, 500, 'CLOSED', 1, now(), 'demo', now(), 'demo')",
        (uuid.uuid4().hex[:26].upper(), src_code, f"DEMO {TAG} 来源", src_token))
conn.close()

now_iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
alerts = [
    {"delivery_key": f"{TAG}-a{i}", "alert_type": "http_502",
     "occurred_at": now_iso, "environment": "production",
     "labels": {"service": "order-api", "error": "502", "pool_usage": "96%"},
     "asset_ref": {"source_type": "relation_source", "external_key": "order-api"}}
    for i in range(1, 4)
]
ig = httpx.post(f"{BASE}/api/v1/ingest/alerts", timeout=60,
                headers={"Authorization": f"Bearer {src_token}"},
                json={"items": alerts})
print("ingest:", ig.status_code, ig.json().get("data", {}).get("accepted"))

# 等事件生成
incident_ref = ""
deadline = time.time() + 120
while time.time() < deadline:
    time.sleep(3)
    r = httpx.get(f"{BASE}/api/v1/incidents?page=1&pageSize=10",
                  headers=H, timeout=30).json()["data"]
    items = r.get("items") if isinstance(r, dict) else (r or [])
    row = next((x for x in (items or []) if str(x.get("title") or "") == "http_502 事件"), None)
    if row:
        incident_ref = str(row.get("bizNo") or row.get("biz_no") or row.get("publicId"))
        break
print("incident:", incident_ref)

# 触发诊断编排（直调 service 层，等价 API 语义）
sm = _get_default_sessionmaker()
with sm() as s, s.begin():
    iid = s.execute(_t(
        "SELECT incident_id FROM public.incident WHERE biz_no = :b"),
        {"b": incident_ref}).scalar()
    out = DiagnosisService().submit_diagnosis(
        s, incident_id=int(iid), rule_version_id=int(vid),
        window={"start": "2026-12-06T00:00:00+08:00",
                "end": "2026-12-07T23:59:59+08:00"},
        trigger="MANUAL")
print("diagnosis:", json.dumps(out, ensure_ascii=False, default=str)[:300])

# 等诊断 worker 完成（factcard 事实卡 + 建单意图）
analysis_run = out.get("analysisRunId") or out.get("analysis_run_id") or out.get("run_id")
print("waiting diagnosis worker...")
for _ in range(90):
    time.sleep(2)
    jobs = httpx.get(f"{BASE}/api/v1/jobs?page=1&pageSize=20",
                     headers=H, timeout=30).json()["data"]
    jitems = jobs.get("items") if isinstance(jobs, dict) else (jobs or [])
    dj = next((j for j in (jitems or [])
               if j.get("type") == "diagnosis.execute"
               and j.get("status") in ("RUNNING", "PENDING")), None)
    if not dj:
        break
fc = httpx.get(f"{BASE}/api/v1/analyses/{out.get('analysisRunId', out.get('analysis_run_id', ''))}/factcard",
               headers=H, timeout=30)
print("factcard:", fc.status_code, fc.text[:400])

# 工单验证
tk = httpx.get(f"{BASE}/api/v1/tickets", headers=H, timeout=30).json()["data"]
titems = tk.get("items") if isinstance(tk, dict) else (tk or [])
print("tickets:", [(t.get("publicId") or t.get("public_id"), t.get("status"))
                   for t in (titems or [])[:5]])
