# -*- coding: utf-8 -*-
"""修复后 RCA 验证：对既有事件 INC-20261205-000449 发起 PLAN_RCA 并检查证据命中。"""
import json
import time
import uuid

import httpx

BASE = "http://127.0.0.1:8000"
TAG = time.strftime("%H%M%S") + uuid.uuid4().hex[:4]
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}
msg = httpx.post(f"{BASE}/api/v1/assistants/default/messages", headers=H, timeout=60, json={
    "message": "分析一下事件 INC-20261205-000449 的根因，结合图谱影响面和历史案例给出报告",
    "client_message_id": f"verify-rca-{TAG}", "capability": "AUTO"})
run = msg.json()["data"]
run_id, sess = run["run_id"], run["conversation_id"]
print("run:", run_id)
d = {}
for _ in range(150):
    time.sleep(2)
    d = httpx.get(f"{BASE}/api/v1/runs/{run_id}", headers=H, timeout=30).json()["data"]
    if d["status"] != "RUNNING":
        break
print("status:", d["status"], "nodes:", [(n["node_id"], n["status"]) for n in d["nodes"]])
hist = httpx.get(f"{BASE}/api/v1/conversations/{sess}/messages?limit=2",
                 headers=H, timeout=30).json()["data"]
last = hist[0]
content = last.get("content")
if isinstance(content, str):
    try:
        content = json.loads(content)
    except Exception:
        content = {"text": content}
print("citations:", len(content.get("citations") or []))
print("violations:", content.get("validationViolations") or content.get("validation_violations"))
print("decision:", content.get("decision"))
print("--- text ---")
print((content.get("text") or "")[:600])
