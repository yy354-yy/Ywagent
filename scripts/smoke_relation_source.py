# -*- coding: utf-8 -*-
"""关系接入/调用统计 真实栈冒烟。"""
import httpx

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": f"Bearer {login['access_token']}"}

rs = httpx.get(f"{BASE}/api/v1/topology/relation-sources", headers=H, timeout=30)
print("relation-sources:", rs.status_code, rs.json().get("data"))

tables = httpx.get(f"{BASE}/api/v1/datasources", headers=H, timeout=30).json()["data"]
items = tables.get("items") if isinstance(tables, dict) else tables
table_ds = [d for d in (items or []) if d.get("type") == "TABLE" and d.get("status") == "ACTIVE"]
print("active TABLE datasources:", [d["name"] for d in table_ds])
if table_ds:
    t = httpx.get(f"{BASE}/api/v1/datasources/{table_ds[0]['datasource_id']}/tables",
                  headers=H, timeout=60)
    body = t.json().get("data") or {}
    print("tables:", t.status_code, "count:", len(body.get("tables") or []),
          "first:", (body.get("tables") or [{}])[0])

keys = httpx.get(f"{BASE}/api/v1/api-keys", headers=H, timeout=30).json()["data"]
items = keys.get("items") if isinstance(keys, dict) else keys
print("api-keys:", len(items or []))
if items:
    kid = items[0].get("apiKeyId") or items[0].get("id")
    u = httpx.get(f"{BASE}/api/v1/api-keys/{kid}/usage?days=7", headers=H, timeout=30)
    print("usage:", u.status_code, list((u.json().get("data") or {}).keys()))
