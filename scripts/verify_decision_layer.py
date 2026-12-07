# -*- coding: utf-8 -*-
import json
import time

import httpx

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": f"Bearer {login['access_token']}"}
sess = None
turns = ["你好", "你是谁啊？", "我刚才问你什么", "数据库连接数过高怎么办？", "刚才这个问题的一般处理步骤是什么"]
tag = time.strftime("%H%M%S")
for i, msg in enumerate(turns, 1):
    body = {"message": msg, "client_message_id": f"{tag}-t{i}", "capability": "AUTO"}
    if sess:
        body["conversation_id"] = sess
    r = httpx.post(f"{BASE}/api/v1/assistants/default/messages",
                   json=body, headers=H, timeout=30).json()["data"]
    sess = r.get("conversation_id") or sess
    run_id = r["run_id"]
    status = ""
    for _ in range(90):
        time.sleep(1)
        d = httpx.get(f"{BASE}/api/v1/runs/{run_id}", headers=H, timeout=30).json()["data"]
        status = d["status"]
        if status != "RUNNING":
            break
    hist = httpx.get(f"{BASE}/api/v1/conversations/{sess}/messages?limit=2",
                     headers=H, timeout=30).json()["data"]
    print(f"=== turn{i}: {msg} | sess={sess} status={status} nodes={[n['node_id'] for n in d['nodes']]}")
    for m in hist:
        print(f"  [{m['role']}] cite={len(m.get('citations') or [])} :: {(m.get('content') or '')[:60]}")
