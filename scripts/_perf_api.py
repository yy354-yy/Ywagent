# -*- coding: utf-8 -*-
"""API 延迟测量：主要列表接口的响应时间。"""
import httpx
import time

BASE = "http://127.0.0.1:8000"
tok = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()["access_token"]
H = {"Authorization": "Bearer " + tok}

endpoints = [
    "/api/v1/jobs?page=1",
    "/api/v1/incidents?page=1",
    "/api/v1/datasources?page=1",
    "/api/v1/probes?page=1",
    "/api/v1/users?page=1",
    "/api/v1/roles",
    "/api/v1/knowledge/documents?page=1",
    "/api/v1/knowledge/sets",
    "/api/v1/knowledge/search",  # GET 会 405，跳过
    "/api/v1/conversations?page=1",
    "/api/v1/rules?page=1",
    "/api/v1/topology/builds?page=1",
    "/api/v1/model-configs",
    "/api/v1/audit/logs?page=1",
]

for ep in endpoints:
    if "search" in ep:
        continue
    t0 = time.time()
    try:
        r = httpx.get(BASE + ep, headers=H, timeout=30)
        dt = (time.time() - t0) * 1000
        print(f"{dt:7.0f} ms  {r.status_code}  {ep}")
    except Exception as e:
        print(f"    ERR  {ep}: {str(e)[:60]}")

# 二次请求（缓存对比）
print("--- 二次请求 ---")
for ep in ["/api/v1/jobs?page=1", "/api/v1/incidents?page=1"]:
    t0 = time.time()
    httpx.get(BASE + ep, headers=H, timeout=30)
    print(f"{(time.time()-t0)*1000:7.0f} ms  {ep}")
