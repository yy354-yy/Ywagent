# -*- coding: utf-8 -*-
"""按 code 精确发布最新的演示规则草稿。"""
import httpx
import time

BASE = "http://127.0.0.1:8000"
TAG = time.strftime("%m%d%H%M")
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}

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
st, b = httpx.post(f"{BASE}/api/v1/rules/drafts", headers=H, timeout=60,
                   json={"body": RULE_BODY}).json()["data"], None
resp = httpx.post(f"{BASE}/api/v1/rules/drafts", headers=H, timeout=60,
                  json={"body": RULE_BODY})
print("draft:", resp.status_code, resp.text[:150])
draft = resp.json()["data"]
vid = draft.get("ruleVersionId") or draft.get("rule_version_id")
rev = draft.get("revision")

p = httpx.post(f"{BASE}/api/v1/rules/{vid}/publish", headers=H, timeout=60,
               json={"expected_revision": rev})
print("publish:", p.status_code, p.text[:300])
