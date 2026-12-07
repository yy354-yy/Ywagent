# -*- coding: utf-8 -*-
"""阶段1 系统配置 API 用例（修正版：路径/字段按 openapi.json 实测）。"""
import json
import uuid

import httpx

BASE = "http://127.0.0.1:8000"
TAG = "TESTTCD" + uuid.uuid4().hex[:6]

login = httpx.post(f"{BASE}/api/v1/auth/login", json={
    "username": "admin", "password": "Admin@12345"}, timeout=30).json()
H = {"Authorization": "Bearer " + login["access_token"]}
me_id = login.get("user_id") or login.get("userId")


def call(method, path, **kw):
    r = httpx.request(method, BASE + path, headers=H, timeout=60, **kw)
    try:
        body = r.json()
    except Exception:
        body = {"raw": r.text[:200]}
    return r.status_code, body


def data_of(b):
    d = b.get("data")
    return d if d is not None else b


results = []


def check(ok, case_id, detail=""):
    results.append((case_id, "PASS" if ok else "FAIL", detail))
    print(("PASS" if ok else "FAIL"), case_id, "|", detail)


# 1.1 用户
st, b = call("POST", "/api/v1/users", json={
    "username": TAG + "-u1", "password": "Passw0rd!123",
    "displayName": "TCD 用户", "orgId": None, "roleIds": []})
uid = data_of(b).get("user_id")
check(st == 200 and uid, "1.1-7 新建用户", f"id={uid}")

st, b = call("POST", "/api/v1/users", json={
    "username": TAG + "-u1", "password": "Passw0rd!123",
    "displayName": "重复", "orgId": None, "roleIds": []})
check(st in (400, 409, 422), "1.1-重复用户名", f"status={st}")

st, b = call("DELETE", f"/api/v1/users/{uid}")
check(st == 200, "1.1-11 删除用户", f"status={uid} status={st}")

st, b = call("DELETE", f"/api/v1/users/{me_id}")
ok = st in (400, 403, 409) and ("当前登录" in json.dumps(b, ensure_ascii=False) or st in (403, 409))
check(ok, "1.1-10 删除自身护栏", f"status={st} code={b.get('code')}")

# 1.2 组织
st, b = call("POST", "/api/v1/orgs", json={
    "code": TAG + "-root", "name": TAG + "-根组织", "parentId": None})
root_org = data_of(b).get("org_id")
check(st == 200 and root_org, "1.2-5 新建根组织", f"id={root_org}")

st, b = call("POST", "/api/v1/orgs", json={
    "code": TAG + "-child", "name": TAG + "-子组织", "parentId": root_org})
child_org = data_of(b).get("org_id")
check(st == 200, "1.2-5 新建子组织", f"id={child_org}")

st, b = call("DELETE", f"/api/v1/orgs/{child_org}")
check(st == 200, "1.2-9 删除空子组织", f"status={st}")
st, b = call("DELETE", f"/api/v1/orgs/{root_org}")
check(st in (200, 409), "1.2-9 删根组织", f"status={st}")

st, b = call("POST", "/api/v1/orgs", json={"code": "", "name": TAG + "-坏", "parentId": None})
check(st in (400, 422), "1.2-4 编码空校验", f"status={st}")

# 1.4 菜单 CAS
st, b = call("GET", "/api/v1/menus")
menus = data_of(b)
mitems = menus.get("items") if isinstance(menus, dict) else []
mrow = (mitems or [{}])[0]
mid = mrow.get("menuId") or mrow.get("menu_id")
mrev = mrow.get("revision")
st2, b2 = call("PATCH", f"/api/v1/menus/{mid}", json={
    "label": mrow.get("label"), "sort_order": mrow.get("sort_order") or 1,
    "required_permission": mrow.get("required_permission"),
    "visible": mrow.get("visible", True), "expected_revision": (mrev or 1) + 5})
check(st2 == 409, "1.4-3 菜单 CAS 冲突", f"status={st2} code={b2.get('code')} resp={json.dumps(b2, ensure_ascii=False)[:200]} body_sent={json.dumps({'label': mrow.get('label'), 'sort_order': mrow.get('sort_order') or 1, 'required_permission': mrow.get('required_permission'), 'visible': mrow.get('visible', True), 'expected_revision': (mrev or 1) + 5}, ensure_ascii=False)}")

# 1.5 日志
st, b = call("GET", "/api/v1/audit-logs?page=1&pageSize=5")
check(st == 200, "1.5-1 日志查询", f"status={st}")

# ---- 汇总 ----
print("\n===== 阶段1 汇总 =====")
fails = [r for r in results if r[1] == "FAIL"]
for cid, st, detail in results:
    print(f"[{st}] {cid} {('— ' + detail) if detail else ''}")
print(f"TOTAL: {len(results)} | PASS: {len(results) - len(fails)} | FAIL: {len(fails)}")
