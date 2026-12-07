# -*- coding: utf-8 -*-
"""调试菜单 PATCH 422。"""
import httpx
import uuid

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}

r = httpx.get(f"{BASE}/api/v1/menus", headers=H, timeout=30).json()
d = r.get("data")
items = d.get("items") if isinstance(d, dict) else (d or [])
row = items[0]
print("row:", {k: row[k] for k in ("menu_id", "label", "sort_order", "required_permission", "visible", "revision") if k in row})

body = {
    "label": row.get("label"),
    "sort_order": (row.get("sort_order") or 1),
    "required_permission": row.get("required_permission"),
    "visible": row.get("visible", True),
    "expected_revision": (row.get("revision") or 1) + 5,
}
print("body:", body)
r2 = httpx.patch(f"{BASE}/api/v1/menus/{row.get('menu_id')}", headers=H, timeout=30, json=body)
print(r2.status_code, r2.text[:300])
