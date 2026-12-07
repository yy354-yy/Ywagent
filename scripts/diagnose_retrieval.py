# -*- coding: utf-8 -*-
"""检索质量诊断：多个场景查询，检查命中率和相关性。"""
import httpx

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}

queries = [
    "数据库连接数过高怎么办",
    "连接池耗尽处理",
    "慢查询排查",
    "磁盘满了",
    "CPU飙高原因",
    "网络丢包怎么排查",
    "内存泄漏",
    "服务重启后仍然报错",
]

for q in queries:
    r = httpx.post(f"{BASE}/api/v1/knowledge/search", headers=H,
                   json={"query": q, "top_k": 5, "knowledge_set_ids": [34, 435]},
                   timeout=60).json()["data"]
    total = r.get("total") or 0
    debug = r.get("debug") or {}
    hits = [c.get("doc_name", "?") for c in (r.get("citations") or [])[:2]]
    print(f"\nQ: {q}")
    print(f"  total={total} exact={len(debug.get('exact') or [])} "
          f"keyword={len(debug.get('keyword') or [])} vector={len(debug.get('vector') or [])}")
    if debug.get("filtered"):
        print(f"  filtered: {debug['filtered']}")
    for h in hits:
        print(f"  hit: {h}")
