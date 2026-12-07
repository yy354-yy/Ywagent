# -*- coding: utf-8 -*-
import httpx

BASE = "http://127.0.0.1:8000"
login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": f"Bearer {login['access_token']}"}
sets = httpx.get(f"{BASE}/api/v1/knowledge/sets", headers=H, timeout=30).json()["data"]
items = sets.get("items") if isinstance(sets, dict) else sets
for s in (items or []):
    name = str(s.get("name", ""))
    sid = s.get("ks_id")
    if not name.startswith("RCA演示手册") or sid == 435:
        continue
    mem = httpx.get(f"{BASE}/api/v1/knowledge/sets/{sid}/members", headers=H, timeout=30).json()["data"]
    mitems = mem.get("items") if isinstance(mem, dict) else mem
    for m in (mitems or []):
        if m.get("status") == "ACTIVE":
            dv = m.get("document_version_id")
            doc = httpx.post(f"{BASE}/api/v1/knowledge/documents/{m.get('doc_id')}/deprecate",
                             headers=H, timeout=30, json={"reason": "DEMO_CLEANUP"})
            rm = httpx.delete(f"{BASE}/api/v1/knowledge/sets/{sid}/members/{dv}",
                              headers=H, timeout=30)
            print(f"ks {sid}: deprecate doc {m.get('doc_id')} {doc.status_code}, "
                  f"remove member {dv} {rm.status_code}")
    d = httpx.delete(f"{BASE}/api/v1/knowledge/sets/{sid}", headers=H, timeout=30)
    print("delete ks", sid, d.status_code)
