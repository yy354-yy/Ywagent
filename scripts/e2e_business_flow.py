"""业务流程 E2E：按 docs/业务配置与使用指南.md 的主链路做真实 HTTP 验证。

用法（服务需在 8000 运行）：
    python scripts/e2e_business_flow.py --phase all
    python scripts/e2e_business_flow.py --phase system,model,datasource,knowledge
    python scripts/e2e_business_flow.py --phase knowledge --keep   # 保留测试数据便于排查

约定：
- 所有测试数据以 TESTE2E 开头（组织/用户/角色/数据源/SQL/知识集/文档/资产/规则/拓扑）。
- 默认结束时清理；--keep 跳过清理。
- 断言失败不中断，最后汇总 FAIL 并以非零退出码结束，便于逐项修复。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
import uuid

import httpx

# 以脚本方式运行时 sys.path[0] 是 scripts/，补上仓库根以便导入 backend.*（测试夹具用）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8000")
ADMIN_USER = os.environ.get("E2E_USER", "admin")
ADMIN_PASS = os.environ.get("E2E_PASS", "Admin@12345")
PFX = "TESTE2E"
RUN = f"{PFX}{uuid.uuid4().hex[:6].upper()}"
DB_SECRET = os.environ.get("E2E_DB_SECRET", "ywops-kingbase-2026")
DB_DSN = os.environ.get(
    "E2E_DB_DSN",
    f"kingbase+psycopg2://ywops:{DB_SECRET}@192.168.27.129:54321/yw_agent")

_ENGINE = None


def _engine():
    """测试夹具用的直连引擎（仅用于造 alert_source 等无管理接口的底层数据）。"""
    global _ENGINE
    if _ENGINE is None:
        import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401
        from sqlalchemy import create_engine

        _ENGINE = create_engine(DB_DSN)
    return _ENGINE


class Ctx:
    def __init__(self) -> None:
        self.client = httpx.Client(base_url=BASE, timeout=httpx.Timeout(120.0, read=120.0))
        self.token = ""
        self.user_id = 0
        self.results: list[tuple[str, bool, str]] = []
        self.cleanup: list[tuple[str, str, int | str]] = []
        self.ids: dict[str, object] = {}

    # -- 基础 --
    def hdr(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def call(self, method: str, path: str, *, expect: int | tuple = 200,
             raw: bool = False, **kw) -> object:
        resp = self.client.request(method, path, headers=self.hdr(), **kw)
        if isinstance(expect, int):
            expect = (expect,)
        if resp.status_code not in expect:
            raise AssertionError(
                f"{method} {path} -> {resp.status_code}: {resp.text[:600]}")
        if raw:
            return resp
        body = resp.json()
        if isinstance(body, dict) and "data" in body and set(body) <= {"data"}:
            return body["data"]
        return body

    def step(self, name: str, fn) -> None:
        try:
            detail = fn()
            self.results.append((name, True, str(detail or "")[:200]))
            print(f"  PASS {name} {detail or ''}")
        except AssertionError as exc:
            self.results.append((name, False, str(exc)[:400]))
            print(f"  FAIL {name}\n       {str(exc)[:600]}")
        except Exception as exc:  # noqa: BLE001
            self.results.append((name, False, f"{type(exc).__name__}: {exc}"[:400]))
            print(f"  ERROR {name}\n       {type(exc).__name__}: {str(exc)[:600]}")
            traceback.print_exc(limit=3)

    def track(self, kind: str, ident: int | str, path: str) -> None:
        self.cleanup.append((kind, path, ident))


def login(ctx: Ctx) -> None:
    body = ctx.client.post("/api/v1/auth/login", json={
        "username": ADMIN_USER, "password": ADMIN_PASS}).json()
    data = body.get("data") or body
    ctx.token = data["access_token"]
    me = ctx.call("GET", "/api/v1/auth/me")
    ctx.user_id = int(me.get("user_id") or me.get("id") or 0)
    print(f"login ok user_id={ctx.user_id}")


# ---------------------------------------------------------------- 1. 系统配置
def phase_system(ctx: Ctx) -> None:
    print("\n== 系统配置 ==")
    org_id: int = 0
    role_id: int = 0
    user_id: int = 0

    def _org():
        nonlocal org_id
        got = ctx.call("POST", "/api/v1/orgs", json={
            "code": f"{RUN}-ORG", "name": f"{RUN} 测试组织"})
        org_id = int(got.get("org_id") or got.get("id"))
        ctx.track("org", org_id, f"/api/v1/orgs/{org_id}")
        return f"org_id={org_id}"

    def _role():
        nonlocal role_id
        got = ctx.call("POST", "/api/v1/roles", json={
            "code": f"{RUN}_ROLE", "name": f"{RUN} 测试角色",
            "description": "E2E 自动创建"})
        role_id = int(got.get("role_id") or got.get("id"))
        ctx.track("role", role_id, f"/api/v1/roles/{role_id}")
        return f"role_id={role_id}"

    def _perms():
        catalog = ctx.call("GET", "/api/v1/permissions")
        rows = catalog.get("items") if isinstance(catalog, dict) else catalog
        all_codes = {r["code"] for r in rows if r.get("code")}
        wanted = [c for c in ("incident:read", "ticket:read", "knowledge:read")
                  if c in all_codes]
        codes = wanted or sorted(all_codes)[:3]
        assert codes, f"权限目录为空: {str(catalog)[:200]}"
        got = ctx.call("PUT", f"/api/v1/roles/{role_id}/permissions",
                       json={"codes": codes})
        return f"codes={codes} -> {got}"

    def _user():
        nonlocal user_id
        got = ctx.call("POST", "/api/v1/users", json={
            "username": f"{RUN.lower()}", "password": "Test@12345",
            "display_name": f"{PFX} 测试用户", "org_id": org_id,
            "role_ids": [role_id]})
        user_id = int(got.get("user_id") or got.get("id"))
        ctx.track("user", user_id, f"/api/v1/users/{user_id}")
        return f"user_id={user_id}"

    def _user_roles():
        got = ctx.call("PUT", f"/api/v1/users/{user_id}/roles",
                       json={"role_ids": [role_id]})
        listed = ctx.call("GET", f"/api/v1/users/{user_id}/roles")
        rows = listed.get("items") if isinstance(listed, dict) else listed
        ids = [int(r) if isinstance(r, int) else int(r.get("role_id", 0)) for r in rows]
        assert role_id in ids, ids
        return f"role_ids={ids}"

    def _login_new_user():
        resp = ctx.client.post("/api/v1/auth/login", json={
            "username": f"{RUN.lower()}", "password": "Test@12345"})
        assert resp.status_code == 200, resp.text[:300]
        token = (resp.json().get("data") or resp.json())["access_token"]
        hdr = {"Authorization": f"Bearer {token}"}
        me = ctx.client.get("/api/v1/auth/me", headers=hdr)
        me_body = me.json().get("data") or me.json()
        assert me.status_code == 200 and int(me_body["user_id"]) == user_id
        # 只读了 3 个权限：访问未授权页面应 403
        denied = ctx.client.get("/api/v1/model-providers", headers=hdr)
        assert denied.status_code == 403, denied.text[:200]
        nav = ctx.client.get("/api/v1/menus/nav", headers=hdr)
        assert nav.status_code == 200
        return "新用户登录 + 越权 403 + 导航可用"

    def _rows(got):
        if isinstance(got, dict):
            return got.get("items") or got.get("data") or []
        return got or []

    def _audit():
        got = ctx.call("GET", "/api/v1/audit-logs?page_size=20")
        rows = _rows(got)
        assert rows, got
        codes = [str(r.get("event_code", "")).lower() for r in rows]
        assert any(("login" in c) or ("user_changed" in c) or ("role" in c)
                   or ("org" in c) for c in codes), codes[:10]
        return f"{len(rows)} 条，最近={rows[0].get('event_code')}"

    def _audit_filter():
        got = ctx.call("GET", "/api/v1/audit-logs?object_type=sys_user&page_size=5")
        rows = _rows(got)
        assert all(str(r.get("object_type", "")).lower() == "sys_user" for r in rows), \
            [r.get("object_type") for r in rows]
        return f"{len(rows)} 条 sys_user"

    def _prefs():
        ctx.call("PUT", f"/api/v1/preferences/{PFX.lower()}_ui", json={
            "value": {"theme": "dark", "e2e": True}})
        got = ctx.call("GET", f"/api/v1/preferences/{PFX.lower()}_ui")
        assert got.get("value", {}).get("theme") == "dark", got
        ctx.call("DELETE", f"/api/v1/preferences/{PFX.lower()}_ui")
        return "写入/读取/删除 OK"

    def _menus():
        nav = ctx.call("GET", "/api/v1/menus/nav")
        items = nav.get("items") if isinstance(nav, dict) else nav
        assert items, nav
        return f"{len(items)} 个菜单"

    ctx.step("组织：创建", _org)
    ctx.step("角色：创建", _role)
    ctx.step("角色：配置权限（前 3 个权限码）", _perms)
    ctx.step("用户：创建并绑定组织/角色", _user)
    ctx.step("用户：重设角色并回读", _user_roles)
    ctx.step("新用户：登录 + 越权 403 + 导航", _login_new_user)
    ctx.step("审计：最近事件可见", _audit)
    ctx.step("审计：按 object_type 过滤（大小写不敏感）", _audit_filter)
    ctx.step("长期偏好：写/读/删", _prefs)
    ctx.step("菜单：导航树", _menus)


# ---------------------------------------------------------------- 2. 模型
def phase_model(ctx: Ctx) -> None:
    print("\n== 模型 ==")

    def _providers():
        got = ctx.call("GET", "/api/v1/model-providers")
        rows = got.get("items") if isinstance(got, dict) else got
        assert rows, "没有供应商"
        qwen = next((p for p in rows if p["name"] == "Qwen"), rows[0])
        ctx.ids["provider"] = qwen
        return f"{len(rows)} 个，使用 {qwen['name']}"

    def _remote_models():
        pid = ctx.ids["provider"]["provider_id"]
        got = ctx.call("GET", f"/api/v1/model-providers/{pid}/models")
        assert got.get("ok") is True, got
        assert got.get("count", 0) > 0, got
        return f"count={got['count']} latency={got['latency_ms']}ms"

    def _provider_test():
        pid = ctx.ids["provider"]["provider_id"]
        got = ctx.call("POST", f"/api/v1/model-providers/{pid}/test")
        assert got.get("ok") is True, got
        return f"ok latency={got['latency_ms']}ms"

    def _configs_routes():
        cfgs = ctx.call("GET", "/api/v1/model-configs")
        rows = cfgs.get("items") if isinstance(cfgs, dict) else cfgs
        caps = {r["capability"] for r in rows if r.get("enabled")}
        assert {"CHAT", "EMBEDDING"} <= caps, caps
        routes = ctx.call("GET", "/api/v1/model-routes")
        rr = routes.get("items") if isinstance(routes, dict) else routes
        enabled = [r for r in rr if r.get("enabled")]
        assert any(r["capability"] == "CHAT" for r in enabled), enabled
        return f"模型={len(rows)} 路由={len(rr)} 启用={len(enabled)}"

    def _usage():
        got = ctx.call(
            "GET", "/api/v1/model-usage?subject_type=USER"
            f"&subject_ref={ctx.user_id}&start=2026-12-01&end=2026-12-31")
        assert isinstance(got, (dict, list)), got
        return "用量可读"

    def _quotas():
        got = ctx.call("GET", "/api/v1/model-quotas")
        assert isinstance(got, (dict, list)), got
        return "配额列表可读"

    ctx.step("供应商：列表", _providers)
    ctx.step("供应商：模型清单（自动识别）", _remote_models)
    ctx.step("供应商：连接测试", _provider_test)
    ctx.step("模型/路由：CHAT+EMBEDDING 有启用项", _configs_routes)
    ctx.step("用量：按日期窗汇总", _usage)
    ctx.step("配额：列表", _quotas)


# ---------------------------------------------------------------- 3. 数据源 / SQL
def phase_datasource(ctx: Ctx) -> None:
    print("\n== 数据源 / SQL 模板 ==")
    cred_id: int = 0
    ds_id: int = 0
    http_id: int = 0

    def _cred():
        nonlocal cred_id
        got = ctx.call("POST", "/api/v1/credentials", json={
            "name": f"{RUN}-dbcred", "secret": DB_SECRET,
            "cred_type": "DB_PASSWORD", "owner_module": "datasource"})
        cred_id = int(got.get("credential_id") or got.get("id"))
        ctx.track("credential", cred_id, f"/api/v1/credentials/{cred_id}")
        assert "secret" not in json.dumps(got), "密钥回显"
        return f"credential_id={cred_id}（密钥不回显）"

    def _test_before_save():
        got = ctx.call("POST", "/api/v1/datasources/test", json={
            "type": "TABLE",
            "params_json": {"driver": "kingbase", "host": "192.168.27.129",
                            "port": 54321, "database": "test", "user": "ywops"},
            "credential_ref": cred_id, "egress_purpose": "DATASOURCE"})
        assert got.get("ok") is True or got.get("connected") is True, got
        return str(got)[:160]

    def _create():
        nonlocal ds_id
        got = ctx.call("POST", "/api/v1/datasources", json={
            "name": f"{RUN}-kingbase-test", "type": "TABLE",
            "params_json": {"driver": "kingbase", "host": "192.168.27.129",
                            "port": 54321, "database": "test", "user": "ywops"},
            "credential_ref": cred_id, "egress_purpose": "DATASOURCE"})
        ds_id = int(got.get("datasource_id") or got.get("id"))
        ctx.track("datasource", ds_id, f"/api/v1/datasources/{ds_id}")
        return f"datasource_id={ds_id}"

    def _test_saved():
        got = ctx.call("POST", f"/api/v1/datasources/{ds_id}/test_connection")
        assert got.get("result") == "OK" or got.get("ok") is True or \
            got.get("connected") is True, got
        return str(got)[:160]

    def _preview_table_gap():
        # TABLE 预览当前明确未实现（COMMON-0501）：验证错误可读，不伪装成功
        resp = ctx.client.post(f"/api/v1/datasources/{ds_id}/preview",
                               headers=ctx.hdr(), json={})
        assert resp.status_code == 501, f"{resp.status_code} {resp.text[:200]}"
        assert resp.json()["code"] == "COMMON-0501"
        return "TABLE 预览返回 501（已知缺口）"

    def _http_ds():
        nonlocal http_id
        got = ctx.call("POST", "/api/v1/datasources", json={
            "name": f"{RUN}-http-json", "type": "HTTP",
            "params_json": {"url": "https://httpbin.org/json", "row_path": "slideshow.slides"},
            "egress_purpose": "DATASOURCE"})
        http_id = int(got.get("datasource_id") or got.get("id"))
        ctx.track("datasource", http_id, f"/api/v1/datasources/{http_id}")
        return f"http_id={http_id}"

    def _http_preview():
        try:
            got = ctx.call("POST", f"/api/v1/datasources/{http_id}/preview", json={})
        except AssertionError as exc:
            if "DS-1002" in str(exc) or "COMMON-0503" in str(exc):
                return f"跳过（公网不可达）: {str(exc)[:80]}"
            raise
        assert got.get("row_count", 0) >= 1, got
        return f"rows={got['row_count']} cols={got['columns']}"

    def _sql_template():
        got = ctx.call("POST", "/api/v1/sql-templates", json={
            "code": f"{RUN}_PING", "datasource_id": ds_id,
            "sql_text": "select 1 as ok",
            "params_schema_json": {"type": "object", "properties": {}},
            "max_rows": 10, "timeout_s": 5, "status": "ENABLED"})
        ctx.track("sql_template", f"{RUN}_PING", f"/api/v1/sql-templates/{RUN}_PING")
        detail = ctx.call("GET", f"/api/v1/sql-templates/{RUN}_PING")
        assert detail.get("sql_text", "").lower().startswith("select"), detail
        return f"template={detail.get('code')} status={detail.get('status')}"

    def _sql_guard():
        resp = ctx.client.post("/api/v1/sql-templates", headers=ctx.hdr(), json={
            "code": f"{RUN}_BAD", "datasource_id": ds_id,
            "sql_text": "delete from sys_user",
            "params_schema_json": {"type": "object", "properties": {}}})
        assert resp.status_code == 422, f"{resp.status_code} {resp.text[:300]}"
        return "非 SELECT 被拒（422）"

    ctx.step("凭据：新建（加密、不回显）", _cred)
    ctx.step("数据源：保存前连接测试", _test_before_save)
    ctx.step("数据源：创建（金仓 test 库）", _create)
    ctx.step("数据源：已保存连接测试", _test_saved)
    ctx.step("数据源：TABLE 预览缺口行为", _preview_table_gap)
    ctx.step("数据源：HTTP 类型创建", _http_ds)
    ctx.step("数据源：HTTP JSON 取样/脱敏", _http_preview)
    ctx.step("SQL 模板：创建 + 回读", _sql_template)
    ctx.step("SQL 模板：拒绝非 SELECT", _sql_guard)


# ---------------------------------------------------------------- 4. 知识库
def phase_knowledge(ctx: Ctx) -> None:
    print("\n== 知识库（分段→上传→切片→发布→检索）==")
    ks_id: int = 0
    doc_version_id: int = 0
    doc_id: int = 0

    DOC = f"""# {RUN} 数据库连接压力处置手册

## 现象
数据库连接数持续超过 90%，应用侧出现获取连接超时。告警类型为 db_connections_high。

## 排查步骤
1. 查询 pg_stat_activity，确认活跃会话数与空闲事务。
2. 检查连接池配置的最大连接数与等待队列。
3. 排查是否存在长事务或未提交事务。

## 处置
先扩容连接池并重启异常应用实例；必要时限流非核心业务，并在 30 分钟内复核连接数。

## 升级
若 15 分钟内未恢复，升级到 DBA 值班并创建工单。
"""

    def _opts():
        got = ctx.call("GET", "/api/v1/knowledge/chunk-options")
        modes = [m["value"] for m in got["modes"]]
        assert modes == ["GENERAL", "PARENT_CHILD"], modes
        return f"modes={modes}"

    def _create_set():
        nonlocal ks_id
        got = ctx.call("POST", "/api/v1/knowledge/sets", json={
            "name": f"{RUN}-知识集",
            "retriever_config": {"vector_top_k": 6, "keyword_top_k": 6,
                                 "rerank_enabled": False, "parent_expand": True,
                                 "budget_tokens": 2000}})
        ks_id = int(got.get("ks_id") or got.get("knowledge_set_id") or got.get("id"))
        ctx.track("knowledge_set", ks_id, f"/api/v1/knowledge/sets/{ks_id}")
        return f"ks_id={ks_id}"

    def _upload():
        nonlocal doc_version_id, doc_id
        # chunk_size 是字符口径上限（管线按 CJK 字符≈token 估算），
        # 取 40 才能让本文档的章节切出子段，从而验证父子双写。
        chunk = {"mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
                 "chunk_size": 40, "overlap": 0, "parent_size": 200}
        files = {"file": (f"{RUN}.md", DOC.encode("utf-8"), "text/markdown")}
        data = {"title": f"{RUN} 数据库连接压力处置手册",
                "knowledge_set_ids": str(ks_id),
                "chunk_config": json.dumps(chunk)}
        got = ctx.call("POST", "/api/v1/knowledge/documents",
                       files=files, data=data)
        doc_version_id = int(got.get("doc_version_id") or got.get("version_id"))
        doc_id = int(got.get("doc_id") or got.get("document_id") or 0)
        ctx.track("knowledge_doc", doc_version_id, "/api/v1/knowledge/documents")
        return f"doc_version_id={doc_version_id} status={got.get('status')}"

    def _wait_publish():
        deadline = time.time() + 180
        last = ""
        while time.time() < deadline:
            got = ctx.call("GET", "/api/v1/knowledge/documents?page_size=50")
            rows = got.get("items") or got.get("data") or []
            row = next((r for r in rows
                        if int(r.get("doc_version_id") or 0) == doc_version_id), None)
            if row:
                # 列表字段名是 version_status（旧脚本读 status 会永远拿不到值）
                status = row.get("version_status") or row.get("status")
                last = f"{status} {row.get('error_summary') or ''}"
                if status == "PUBLISHED":
                    return last
                if status in ("FAILED", "MANUAL_REVIEW"):
                    raise AssertionError(f"入库失败: {last}")
            time.sleep(3)
        raise AssertionError(f"等待发布超时: {last}")

    def _chunk_cfg():
        got = ctx.call("GET", f"/api/v1/knowledge/documents/{doc_version_id}/chunk-config")
        cfg = got.get("chunk_config") or got.get("config") or got
        assert cfg.get("mode") == "PARENT_CHILD", cfg
        parent = int(got.get("parent_chunks") or 0)
        child = int(got.get("child_chunks") or 0)
        total = int(got.get("chunk_total") or 0)
        assert parent > 0 and child > 0, got
        assert total in (parent + child, child), (total, parent, child)
        return f"mode={cfg['mode']} parent={parent} child={child} total={total}"

    def _members():
        got = ctx.call("GET", f"/api/v1/knowledge/sets/{ks_id}/members")
        rows = got if isinstance(got, list) else (got.get("items") or got.get("data") or [])
        assert rows, got
        return f"{len(rows)} 个成员"

    def _search():
        got = ctx.call("POST", "/api/v1/knowledge/search", json={
            "knowledge_set_ids": [ks_id],
            "query": "数据库连接数超过 90% 时先做什么", "top_k": 5})
        items = got.get("items") if isinstance(got, dict) else got
        assert items, got
        text = json.dumps(items, ensure_ascii=False)
        assert "连接" in text or "pg_stat_activity" in text, text[:300]
        return f"{len(items)} 条命中，首条={str(items[0])[:90]}"

    def _reprocess():
        # 已发布文档不允许改分段配置；重切应被拒绝并给出可读原因
        resp = ctx.client.put(
            f"/api/v1/knowledge/documents/{doc_version_id}/chunk-config",
            headers=ctx.hdr(), json={"mode": "GENERAL", "chunk_size": 128})
        assert resp.status_code in (409, 422), f"{resp.status_code} {resp.text[:300]}"
        return f"{resp.status_code} {resp.json().get('code')}"

    def _deprecate():
        if not doc_id:
            return "跳过（响应未返回 doc_id）"
        got = ctx.call("POST", f"/api/v1/knowledge/documents/{doc_id}/deprecate")
        return str(got)[:100]

    ctx.step("分段选项：中文枚举 + 默认值", _opts)
    ctx.step("知识集：创建 + 检索策略", _create_set)
    ctx.step("文档：上传（父子分段 + 挂知识集）", _upload)
    ctx.step("文档：等待切片/索引/发布", _wait_publish)
    ctx.step("分段：父子数量回读", _chunk_cfg)
    ctx.step("知识集：成员挂载", _members)
    ctx.step("检索：命中正文", _search)
    ctx.step("分段：已发布文档拒绝改配置", _reprocess)
    ctx.step("文档：废弃接口", _deprecate)


# ---------------------------------------------------------------- 5. 智能体配置
def phase_agent(ctx: Ctx) -> None:
    print("\n== 智能体（工具集 / 资产范围 / 草稿 / 发布 / 回滚）==")
    tool_set_id: int = 0
    scope_id: int = 0
    config_id: int = 0
    releases: list[dict] = []

    def _tool_set():
        nonlocal tool_set_id
        got = ctx.call("POST", "/api/v1/assistant/tool-sets", json={
            "name": f"{RUN}-工具集",
            "tools": ["knowledge.search", "incident.search"]})
        tool_set_id = int(got["tool_set_id"])
        ctx.ids["tool_set_id"] = tool_set_id
        assert got["status"] == "ACTIVE" and int(got["revision"]) == 1, got
        rows = ctx.call("GET", "/api/v1/assistant/tool-sets")
        assert any(int(r["tool_set_id"]) == tool_set_id for r in rows), rows
        return f"tool_set_id={tool_set_id} tools={got['tools']}"

    def _tool_set_update():
        got = ctx.call("PUT", f"/api/v1/assistant/tool-sets/{tool_set_id}", json={
            "tools": ["knowledge.search", "metric.query"], "expected_revision": 1})
        assert "metric.query" in got["tools"] and int(got["revision"]) == 2, got
        return f"revision={got['revision']} tools={got['tools']}"

    def _scope():
        nonlocal scope_id
        got = ctx.call("POST", "/api/v1/assistant/asset-scopes", json={
            "name": f"{RUN}-资产范围", "environments": ["production"],
            "asset_ids": [7]})
        scope_id = int(got["scope_id"])
        assert got["status"] == "ACTIVE" and got["asset_ids"] == [7], got
        return f"scope_id={scope_id}"

    def _draft():
        nonlocal config_id
        got = ctx.call("PUT", "/api/v1/assistant/config", json={
            "name": f"{RUN}-助手", "capability_routes": {},
            "knowledge_set_ids": [], "asset_scope_id": scope_id,
            "tool_set_id": tool_set_id,
            "tool_enabled": {"knowledge.search": True},
            "conversation_policy": {}})
        config_id = int(got["config_id"])
        ctx.ids["assistant_config_id"] = config_id
        assert got["status"] == "DRAFT" and int(got["revision"]) == 1, got
        return f"config_id={config_id}"

    def _publish_v1():
        got = ctx.call("POST", "/api/v1/assistant/publish", json={"config_id": config_id})
        assert got.get("status") == "PUBLISHED", got
        active = ctx.call("GET", "/api/v1/assistant/active")
        assert active and int(active["config_id"]) == config_id, active
        return f"release_version={active.get('release_version')} active={active['name']}"

    def _publish_v2_and_rollback():
        # 改一处内容 → 发布第 2 版 → 回滚到第 1 版，验证指针切回旧快照
        view = next(c for c in ctx.call("GET", "/api/v1/assistant/configs")
                    if int(c["config_id"]) == config_id)
        ctx.call("PUT", "/api/v1/assistant/config", json={
            "config_id": config_id, "name": f"{RUN}-助手", "capability_routes": {},
            "knowledge_set_ids": [], "asset_scope_id": scope_id,
            "tool_set_id": tool_set_id,
            "tool_enabled": {"knowledge.search": True, "metric.query": True},
            "conversation_policy": {}, "expected_revision": int(view["revision"])})
        ctx.call("POST", "/api/v1/assistant/publish", json={"config_id": config_id})
        rows = ctx.call("GET", f"/api/v1/assistant/configs/{config_id}/releases")
        assert len(rows) >= 2, rows
        first = sorted(rows, key=lambda r: int(r["version"]))[0]
        ctx.call("POST", f"/api/v1/assistant/configs/{config_id}/rollback",
                 json={"release_id": int(first["release_id"])})
        active = ctx.call("GET", "/api/v1/assistant/active")
        enabled = (active.get("tool_enabled") or {})
        assert "metric.query" not in enabled, enabled
        return f"releases={len(rows)} rolled_back_to_v{first['version']}"

    def _bad_reference():
        resp = ctx.client.put(
            "/api/v1/assistant/config", headers=ctx.hdr(), json={
                "name": f"{RUN}-坏引用", "capability_routes": {},
                "knowledge_set_ids": [], "tool_set_id": 99999999,
                "conversation_policy": {}})
        assert resp.status_code == 422, f"{resp.status_code} {resp.text[:200]}"
        body = resp.json()
        assert body.get("code") == "REL-1001", body
        return f"{resp.status_code} {body['code']}"

    ctx.step("工具集：创建 + 列表回读", _tool_set)
    ctx.step("工具集：更新（CAS）", _tool_set_update)
    ctx.step("资产范围：创建", _scope)
    ctx.step("助手配置：保存草稿", _draft)
    ctx.step("助手配置：发布 + 活动快照", _publish_v1)
    ctx.step("助手配置：二次发布 + 回滚", _publish_v2_and_rollback)
    ctx.step("助手配置：非法引用被拒（REL-1001）", _bad_reference)


# ---------------------------------------------------------------- 6. 服务授权
def phase_authz(ctx: Ctx) -> None:
    print("\n== 服务授权（角色 × 知识集 / 工具集 / 智能体）==")
    role_id: int = 0
    ks_id: int = 0

    def _role():
        nonlocal role_id
        got = ctx.call("POST", "/api/v1/roles", json={
            "code": f"{RUN}_AUTHZ", "name": f"{RUN}-授权角色"})
        role_id = int(got["role_id"])
        ctx.track("role", role_id, f"/api/v1/roles/{role_id}")
        return f"role_id={role_id}"

    def _ks():
        nonlocal ks_id
        got = ctx.call("POST", "/api/v1/knowledge/sets", json={
            "name": f"{RUN}-授权知识集", "retriever_config": {}})
        ks_id = int(got["ks_id"])
        ctx.track("knowledge_set", ks_id, f"/api/v1/knowledge/sets/{ks_id}")
        return f"ks_id={ks_id}"

    def _catalog():
        got = ctx.call("GET", "/api/v1/service-authorizations/catalog")
        assert any(int(k["ks_id"]) == ks_id for k in got["resources"]["knowledge_sets"])
        dims = {d["resource_type"]: d for d in got["dimensions"]}
        assert dims["KNOWLEDGE_SET"]["enforced"] is True
        assert dims["TOOL_SET"]["enforced"] is False
        tools = got["resources"]["tool_sets"]
        assistants = got["resources"]["assistants"]
        assert tools and assistants, "需要先有工具集/助手配置（跑 --phase agent 或全量）"
        ctx.ids.setdefault("tool_set_id", int(tools[0]["tool_set_id"]))
        ctx.ids.setdefault("assistant_config_id", int(assistants[0]["config_id"]))
        return f"dims={sorted(dims)} tools={len(tools)} assistants={len(assistants)}"

    def _grant():
        got = ctx.call("PUT", f"/api/v1/service-authorizations/ROLE/{role_id}", json={
            "knowledge_set_ids": [ks_id],
            "tool_set_ids": [int(ctx.ids["tool_set_id"])] if ctx.ids.get("tool_set_id") else [],
            "assistant_ids": [int(ctx.ids["assistant_config_id"])]
            if ctx.ids.get("assistant_config_id") else [],
            "asset_scope_ids": []})
        detail = got["authorization"]
        assert [int(k["ks_id"]) for k in detail["knowledge_sets"]] == [ks_id], detail
        assert detail["tool_sets"] and detail["assistants"], detail
        return f"grants={detail['grant_count']} ks={detail['knowledge_sets'][0]['name']}"

    def _revoke_all():
        got = ctx.call("PUT", f"/api/v1/service-authorizations/ROLE/{role_id}", json={
            "knowledge_set_ids": [], "tool_set_ids": [],
            "assistant_ids": [], "asset_scope_ids": []})
        detail = got["authorization"]
        assert not detail["knowledge_sets"] and not detail["tool_sets"], detail
        subjects = ctx.call("GET", "/api/v1/service-authorizations")
        assert not any(
            r["subject_type"] == "ROLE" and int(r["subject_id"]) == role_id
            and int(r["grant_count"]) > 0 for r in subjects), subjects
        return f"cleared grants={detail['grant_count']}"

    ctx.step("授权：测试角色", _role)
    ctx.step("授权：测试知识集", _ks)
    ctx.step("授权目录：维度与资源", _catalog)
    ctx.step("授权：全量替换 + 回读", _grant)
    ctx.step("授权：清空（全量替换语义）", _revoke_all)


# ---------------------------------------------------------------- 7. 图谱
NEO4J_URI = os.environ.get("E2E_NEO4J_URI", "bolt://192.168.27.129:17687")
NEO4J_PWD = os.environ.get("E2E_NEO4J_PASSWORD", "ywops-neo4j-2026")


def _topology_yaml() -> str:
    u = uuid.uuid4().hex[:8].upper()
    return f"""
assets:
  - asset_type: DatabaseInstance
    name: {RUN}-db-{u}
    source_type: TESTE2E-cmdb
    external_key: {RUN}-dbkey-{u}
    environment: TESTE2E
  - asset_type: Service
    name: {RUN}-svc-{u}
    source_type: TESTE2E-cmdb
    external_key: {RUN}-svckey-{u}
    environment: TESTE2E
  - asset_type: Host
    name: {RUN}-host-{u}
    source_type: TESTE2E-cmdb
    external_key: {RUN}-hostkey-{u}
    environment: TESTE2E
relations:
  - type: DEPENDS_ON
    from: {RUN}-svckey-{u}
    to: {RUN}-dbkey-{u}
    environment: TESTE2E
  - type: DEPLOYED_ON
    from: {RUN}-svckey-{u}
    to: {RUN}-hostkey-{u}
    environment: TESTE2E
"""


def phase_graph(ctx: Ctx) -> None:
    print("\n== 图谱（Neo4j 连接 / 拓扑构建 / 浏览 / 中止）==")
    connection_id: int = 0
    build: dict = {}

    def _ensure_biz_seq():
        """测试夹具：历史数据被清理过但 biz_no_seq 未同步时，先对齐 BLD 序号。"""
        from sqlalchemy import text as _t

        with _engine().begin() as conn:
            top = conn.execute(_t(
                "SELECT coalesce(max(cast(split_part(biz_no, '-', 3) AS bigint)), 0) "
                "FROM public.graph_build WHERE biz_no LIKE 'BLD-%'")).scalar() or 0
            conn.execute(_t(
                "INSERT INTO public.biz_no_seq (prefix, seq) VALUES ('BLD', :s) "
                "ON CONFLICT (prefix) DO UPDATE "
                "SET seq = greatest(biz_no_seq.seq, :s)"), {"s": int(top)})
        return f"BLD seq={int(top)}"

    def _test_params():
        got = ctx.call("POST", "/api/v1/graph-connections/test", json={
            "uri": NEO4J_URI, "username": "neo4j", "password": NEO4J_PWD})
        assert got.get("ok") is True or got.get("result") == "OK", got
        return str(got)[:80]

    def _create_conn():
        nonlocal connection_id
        got = ctx.call("POST", "/api/v1/graph-connections", json={
            "name": f"{RUN}-neo4j", "uri": NEO4J_URI, "username": "neo4j",
            "password": NEO4J_PWD, "make_default": False})
        connection_id = int(got["connection_id"])
        ctx.track("graph_connection", connection_id,
                  f"/api/v1/graph-connections/{connection_id}")
        assert got["status"] == "ACTIVE", got
        return f"connection_id={connection_id}"

    def _test_saved():
        got = ctx.call("POST", f"/api/v1/graph-connections/{connection_id}/test")
        inner = got.get("test") or {}
        assert inner.get("ok") is True or got.get("last_test_ok") is True, got
        return f"latency={inner.get('latency_ms')}ms ok={inner.get('ok')}"

    def _preview():
        got = ctx.call("POST", "/api/v1/topology/preview", json={"yaml": _topology_yaml()})
        assert got.get("summary") or got.get("assets") is not None, got
        return f"preview keys={sorted(got)[:6]}"

    def _import():
        nonlocal build
        got = ctx.call("POST", "/api/v1/topology/import-yaml",
                       json={"yaml": _topology_yaml(), "publish": False})
        build = got
        assert got["status"] == "READY", got
        assert int(got["node_count"]) == 3 and int(got["edge_count"]) == 2, got
        return f"build_id={got['build_id']} nodes={got['node_count']} edges={got['edge_count']}"

    def _graph_read():
        got = ctx.call("GET", f"/api/v1/topology/graph?build_id={build['build_id']}")
        assert len(got["nodes"]) == 3 and len(got["edges"]) == 2, got
        return f"nodes={len(got['nodes'])} edges={len(got['edges'])}"

    def _builds_list():
        got = ctx.call("GET", "/api/v1/topology/builds?page_size=20")
        rows = got.get("data") or []
        assert any(int(r["build_id"]) == int(build["build_id"]) for r in rows), rows[:2]
        return f"{len(rows)} 条构建记录"

    def _abort():
        detail = ctx.call("GET", f"/api/v1/topology/builds/{build['build_id']}")
        got = ctx.call("POST", f"/api/v1/topology/builds/{build['build_id']}/abort",
                       json={"expected_revision": int(detail["revision"])})
        assert got["status"] == "ABORTED", got
        return f"aborted cleanup={got.get('cleanup')}"

    def _purge_build():
        """清理本次构建行（biz_no 唯一约束会与后续测试的序号重置冲突）。"""
        from sqlalchemy import text as _t

        bid = int(build["build_id"])
        with _engine().begin() as conn:
            conn.execute(_t(
                "DELETE FROM public.release_activation_history WHERE release_id IN ("
                "SELECT release_id FROM public.release_record "
                "WHERE object_type='GRAPH' AND object_ref=:r)"), {"r": str(bid)})
            conn.execute(_t(
                "DELETE FROM public.release_active_pointer "
                "WHERE object_type='GRAPH' AND object_ref=:r"), {"r": str(bid)})
            conn.execute(_t(
                "DELETE FROM public.release_record "
                "WHERE object_type='GRAPH' AND object_ref=:r"), {"r": str(bid)})
            conn.execute(_t("DELETE FROM public.graph_build WHERE build_id=:b"), {"b": bid})
        return f"purged build_id={bid}"

    ctx.step("图谱：业务编号序列对齐（测试夹具）", _ensure_biz_seq)
    ctx.step("Neo4j：存前试连", _test_params)
    ctx.step("Neo4j：保存连接", _create_conn)
    ctx.step("Neo4j：已保存连接测试", _test_saved)
    ctx.step("拓扑：YAML 预览（不落库）", _preview)
    ctx.step("拓扑：导入构建 → READY", _import)
    ctx.step("拓扑：按批次浏览节点/边", _graph_read)
    ctx.step("拓扑：构建列表", _builds_list)
    ctx.step("拓扑：中止并清理图批次", _abort)
    ctx.step("拓扑：清理构建行（避免 biz_no 冲突）", _purge_build)


# ---------------------------------------------------------------- 8. 规则
RULE_BODY = {
    "code": "TESTE2E_CONNECTION_PRESSURE",
    "version": 1,
    "enabled": True,
    "scope": {"environment": "TESTE2E"},
    "trigger": {"event_type": "TESTE2E_conn_high"},
    "conditions": {"all": [
        {"metric": "db.connection_usage", "operator": "gte", "value": 90,
         "unit": "percent", "duration_s": 300, "min_coverage_ratio": 0.8,
         "max_sample_gap_s": 90}]},
    "time": {"basis": "occurred_at", "min_delay_s": 0, "max_delay_s": 300},
    "topology": {"relationship": "DEPENDS_ON", "direction": "reverse", "max_depth": 2},
    "exclusions": ["maintenance_window"],
    "evidence": {"required": ["anchor_alert"], "supporting": []},
    "conclusion": {"code": "suspected_connection_pressure", "severity": "high"},
    "actions": [],
}


def phase_rule(ctx: Ctx) -> None:
    print("\n== 规则（草稿 / 校验 / 发布 / 启停 / 回放）==")
    version_id: int = 0

    def _schema():
        got = ctx.call("GET", "/api/v1/rules/dsl-schema")
        assert got, got
        return f"keys={sorted(got)[:6]}"

    def _draft():
        nonlocal version_id
        got = ctx.call("POST", "/api/v1/rules/drafts", json={"body": RULE_BODY})
        version_id = int(got["rule_version_id"])
        assert got["status"] == "DRAFT", got
        return f"rule_version_id={version_id} issues={got.get('validation_issues')}"

    def _update():
        body = dict(RULE_BODY)
        body["conclusion"] = {"code": "suspected_connection_pressure", "severity": "warning"}
        got = ctx.call("PATCH", f"/api/v1/rules/{version_id}/draft", json={"body": body})
        assert got.get("status") in ("DRAFT", "PUBLISHED"), got
        return f"revision={got.get('revision')}"

    def _publish():
        detail = ctx.call("GET", f"/api/v1/rules/{version_id}")
        got = ctx.call("POST", f"/api/v1/rules/{version_id}/publish",
                       json={"expected_revision": int(detail["revision"])})
        assert got.get("status") == "PUBLISHED", got
        return f"status={got['status']}"

    def _replay():
        got = ctx.call("POST", f"/api/v1/rules/{version_id}/replays", json={
            "start": "2026-12-01T00:00:00+08:00",
            "end": "2026-12-01T01:00:00+08:00"})
        assert got.get("verdict") in ("TRUE", "FALSE", "UNKNOWN"), got
        return f"verdict={got['verdict']} missing={len(got.get('missing_evidence') or [])}"

    def _disable():
        detail = ctx.call("GET", f"/api/v1/rules/{version_id}")
        got = ctx.call("POST", f"/api/v1/rules/{version_id}/disable",
                       json={"expected_revision": int(detail["revision"])})
        assert got.get("status") == "DISABLED", got
        return f"status={got['status']}"

    def _enable():
        detail = ctx.call("GET", f"/api/v1/rules/{version_id}")
        got = ctx.call("POST", f"/api/v1/rules/{version_id}/enable",
                       json={"expected_revision": int(detail["revision"])})
        assert got.get("status") == "PUBLISHED", got
        return f"status={got['status']}"

    def _bad_body():
        bad = dict(RULE_BODY)
        bad["code"] = "TESTE2E_BAD"
        bad["trigger"] = {}
        got = ctx.call("POST", "/api/v1/rules/drafts", json={"body": bad})
        issues = got.get("validation_issues") or []
        assert issues, got
        return f"issues={len(issues)}"

    ctx.step("规则：DSL Schema", _schema)
    ctx.step("规则：保存草稿", _draft)
    ctx.step("规则：更新草稿", _update)
    ctx.step("规则：发布", _publish)
    ctx.step("规则：回放窗口", _replay)
    ctx.step("规则：停用", _disable)
    ctx.step("规则：重新启用", _enable)
    ctx.step("规则：非法草稿返回校验问题", _bad_body)


# ---------------------------------------------------------------- 9. 告警→事件
def phase_incident(ctx: Ctx) -> None:
    print("\n== 告警接入 / 事件（入库 → 归并 → 详情 → 复核 → 合并）==")
    token = f"{RUN}-token"
    source_code = f"{RUN}-src"
    incident_ref = ""

    def _seed_source():
        # 产品缺口：暂无告警来源/接入凭据管理接口，测试用直连 SQL 造一个来源
        from sqlalchemy import text as _t

        eng = _engine()
        with eng.begin() as conn:
            conn.execute(_t(
                "INSERT INTO public.alert_source "
                "(public_id, code, name, source_type, auth_type, status, source_token, "
                " rate_limit_per_min, bp_concurrency, bp_batch_max, circuit_state, "
                " revision, created_at, created_by, updated_at, updated_by) "
                "VALUES (:pid, :code, :name, 'PUSH', 'TOKEN', 'ACTIVE', :tok, "
                " 6000, 8, 500, 'CLOSED', 1, now(), 'e2e', now(), 'e2e')"),
                {"pid": uuid.uuid4().hex[:26].upper(), "code": source_code,
                 "name": f"{RUN} 测试来源", "tok": token})
        return f"source={source_code}"

    def _ingest():
        now = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        items = [{
            "delivery_key": f"{RUN}-d1", "alert_type": f"{RUN}_conn_high",
            "occurred_at": now, "source_timezone": "Asia/Shanghai",
            "environment": "TESTE2E",
            "asset_ref": {"source_type": "TESTE2E-cmdb",
                          "external_key": f"{RUN}-dbkey"},
        }]
        resp = ctx.client.post("/api/v1/ingest/alerts", json={"items": items},
                               headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, f"{resp.status_code} {resp.text[:300]}"
        got = resp.json()["data"]
        assert got["accepted"] == 1, got
        return f"accepted={got['accepted']}"

    def _duplicate():
        now = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        resp = ctx.client.post("/api/v1/ingest/alerts", json={"items": [{
            "delivery_key": f"{RUN}-d1", "alert_type": f"{RUN}_conn_high",
            "occurred_at": now, "environment": "TESTE2E"}]},
            headers={"Authorization": f"Bearer {token}"})
        got = resp.json()["data"]
        assert got["duplicate"] == 1 and got["accepted"] == 0, got
        return f"duplicate={got['duplicate']}"

    def _wait_incident():
        nonlocal incident_ref
        deadline = time.time() + 90
        while time.time() < deadline:
            got = ctx.call("GET", "/api/v1/incidents?page_size=50")
            rows = got.get("data") or []
            row = next((r for r in rows
                        if str(r.get("title") or "").startswith(f"{RUN}_conn_high")), None)
            if row:
                incident_ref = str(row.get("biz_no") or row.get("public_id"))
                return f"incident={incident_ref} status={row.get('status')}"
            time.sleep(3)
        raise AssertionError("90s 内未生成事件（检查 worker 是否消费 q.episode）")

    def _detail():
        got = ctx.call("GET", f"/api/v1/incidents/{incident_ref}")
        assert got.get("biz_no") == incident_ref, got
        assert got.get("episodes") or got.get("incident_alerts"), sorted(got)
        return f"status={got.get('status')} revision={got.get('revision')}"

    def _review():
        got = ctx.call("GET", f"/api/v1/incidents/{incident_ref}")
        out = ctx.call("POST", f"/api/v1/incidents/{incident_ref}/reviews", json={
            "actual_root_cause": "连接池配置不足（E2E 复核）",
            "cause_code": "pool_exhausted", "basis": "E2E 自动复核",
            "disposal_result": "已扩容连接池", "expected_revision": int(got["revision"])})
        assert out.get("review_id"), out
        return f"review_id={out['review_id']}"

    def _second_incident_and_merge():
        # 换个资产指纹 → 第二个事件 → 合并到第一个（MERGED 只读）
        now = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        resp = ctx.client.post("/api/v1/ingest/alerts", json={"items": [{
            "delivery_key": f"{RUN}-d2", "alert_type": f"{RUN}_conn_high2",
            "occurred_at": now, "environment": "TESTE2E",
            "asset_ref": {"source_type": "TESTE2E-cmdb",
                          "external_key": f"{RUN}-dbkey2"}}]},
            headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        deadline = time.time() + 90
        target = ""
        while time.time() < deadline:
            rows = ctx.call("GET", "/api/v1/incidents?page_size=50").get("data") or []
            row = next((r for r in rows if str(r.get("title") or "").startswith(
                f"{RUN}_conn_high2")), None)
            if row:
                target = str(row.get("biz_no") or row.get("public_id"))
                break
            time.sleep(3)
        assert target, "第二事件未生成"
        src = ctx.call("GET", f"/api/v1/incidents/{target}")
        merged = ctx.call("POST", f"/api/v1/incidents/{target}/merge", json={
            "target_incident_id": incident_ref,
            "reason": "E2E 合并验证", "expected_revision": int(src["revision"])})
        assert merged.get("status") == "MERGED" or merged.get("merged_into"), merged
        return f"merged {target} -> {incident_ref}"

    ctx.step("告警：造来源（SQL 测试夹具）", _seed_source)
    ctx.step("告警：批量入库（PUSH 通道）", _ingest)
    ctx.step("告警：重复投递幂等", _duplicate)
    ctx.step("事件：worker 归并后生成", _wait_incident)
    ctx.step("事件：详情回读", _detail)
    ctx.step("事件：人工复核", _review)
    ctx.step("事件：第二事件并人工合并", _second_incident_and_merge)


# ---------------------------------------------------------------- 10. 对话问答
def phase_chat(ctx: Ctx) -> None:
    print("\n== 对话（知识集 → 助手发布 → SSE → 引用）==")
    ks_id: int = 0
    doc_version_id: int = 0
    config_id = int(ctx.ids.get("assistant_config_id") or 0)

    DOC = f"""# {RUN} 连接池排障手册

## 现象

数据库连接数超过 90%，应用获取连接超时，告警类型 TESTE2E_conn_high。

## 处置

先扩容连接池并重启异常应用实例，再限流非核心业务。
"""

    def _ks():
        nonlocal ks_id
        got = ctx.call("POST", "/api/v1/knowledge/sets", json={
            "name": f"{RUN}-问答知识集", "retriever_config": {"rerank_enabled": False}})
        ks_id = int(got["ks_id"])
        ctx.track("knowledge_set", ks_id, f"/api/v1/knowledge/sets/{ks_id}")
        return f"ks_id={ks_id}"

    def _doc():
        nonlocal doc_version_id
        got = ctx.call("POST", "/api/v1/knowledge/documents",
                       files={"file": (f"{RUN}-chat.md", DOC.encode("utf-8"),
                                       "text/markdown")},
                       data={"title": f"{RUN} 连接池排障手册",
                             "knowledge_set_ids": str(ks_id),
                             "chunk_config": json.dumps({
                                 "mode": "PARENT_CHILD", "separator_preset": "PARAGRAPH",
                                 "chunk_size": 40, "overlap": 0, "parent_size": 200})})
        doc_version_id = int(got["doc_version_id"])
        deadline = time.time() + 180
        status = ""
        while time.time() < deadline:
            rows = ctx.call("GET", "/api/v1/knowledge/documents?page_size=50").get("data") or []
            row = next((r for r in rows
                        if int(r.get("doc_version_id") or 0) == doc_version_id), None)
            if row:
                status = str(row.get("version_status") or "")
                if status == "PUBLISHED":
                    return f"doc_version_id={doc_version_id} PUBLISHED"
                if status in ("FAILED", "MANUAL_REVIEW"):
                    raise AssertionError(f"入库失败 {row.get('error_summary')}")
            time.sleep(3)
        raise AssertionError(f"发布超时 status={status}")

    def _publish_assistant():
        if not config_id:
            got = ctx.call("PUT", "/api/v1/assistant/config", json={
                "name": f"{RUN}-助手", "capability_routes": {},
                "knowledge_set_ids": [ks_id], "conversation_policy": {}})
            ctx.ids["assistant_config_id"] = int(got["config_id"])
        else:
            cur = ctx.call("GET", "/api/v1/assistant/configs")
            view = next(c for c in cur if int(c["config_id"]) == config_id)
            ctx.call("PUT", "/api/v1/assistant/config", json={
                "config_id": config_id, "name": view["name"],
                "capability_routes": {}, "knowledge_set_ids": [ks_id],
                "asset_scope_id": view.get("asset_scope_id"),
                "tool_set_id": view.get("tool_set_id"),
                "tool_enabled": view.get("tool_enabled") or {},
                "conversation_policy": {},
                "expected_revision": int(view["revision"])})
        ctx.call("POST", "/api/v1/assistant/publish",
                 json={"config_id": int(ctx.ids["assistant_config_id"])})
        active = ctx.call("GET", "/api/v1/assistant/active")
        assert int(ks_id) in [int(k) for k in (active.get("knowledge_set_ids") or [])], active
        return f"active={active['name']} ks={active['knowledge_set_ids']}"

    def _ask():
        msg = "数据库连接数超过 90% 时先做什么？"
        resp = ctx.client.post("/api/v1/assistants/default/messages", headers=ctx.hdr(),
                               json={"message": msg,
                                     "client_message_id": f"{RUN}-m-{uuid.uuid4().hex[:6]}",
                                     "capability": "QA"})
        assert resp.status_code in (200, 202), f"{resp.status_code} {resp.text[:300]}"
        data = resp.json().get("data") or resp.json()
        run_id = data["run_id"]
        conv_id = data["conversation_id"]
        ctx.ids["conversation_id"] = conv_id

        text_parts: list[str] = []
        citations: list[dict] = []
        terminal = ""
        deadline = time.time() + 240
        with ctx.client.stream("GET", f"/api/v1/runs/{run_id}/events",
                               headers=ctx.hdr()) as stream:
            event = ""
            for line in stream.iter_lines():
                if time.time() > deadline:
                    raise AssertionError("对话超时未结束")
                if line.startswith("event: "):
                    event = line[7:].strip()
                elif line.startswith("data: "):
                    payload = json.loads(line[6:])
                    if event == "text.delta":
                        text_parts.append(payload.get("text") or "")
                    elif event == "citations.ready":
                        citations.extend(payload.get("citations") or [])
                    elif event in ("run.completed", "run.failed", "run.canceled"):
                        terminal = event
                        break
        assert terminal == "run.completed", f"终态={terminal}"
        answer = "".join(text_parts).strip()
        assert answer, "回答为空"
        assert citations, "没有引用（知识集授权/成员/索引至少一环未通）"
        ctx.ids["answer_preview"] = answer[:80]
        return (f"run={run_id} 回答={len(answer)}字 引用={len(citations)} "
                f"首条={citations[0].get('doc_name')}")

    def _messages():
        conv = ctx.ids.get("conversation_id")
        got = ctx.call("GET", f"/api/v1/conversations/{conv}/messages")
        rows = got if isinstance(got, list) else (got.get("items") or got.get("data") or [])
        roles = [r.get("role") for r in rows]
        assert "user" in roles and "assistant" in roles, roles
        return f"{len(rows)} 条消息 roles={roles}"

    def _restore():
        # 收尾：清空知识集后发布，避免指向将被清理的测试知识集。
        # 若库里已有「默认智能体」（上一轮遗留），直接发布它，避免同名冲突。
        cfg_id = int(ctx.ids["assistant_config_id"])
        configs = ctx.call("GET", "/api/v1/assistant/configs")
        preset = next((c for c in configs if c.get("name") == "默认智能体"
                       and int(c["config_id"]) != cfg_id), None)
        if preset is not None:
            ctx.call("POST", "/api/v1/assistant/publish",
                     json={"config_id": int(preset["config_id"])})
        else:
            view = next(c for c in configs if int(c["config_id"]) == cfg_id)
            ctx.call("PUT", "/api/v1/assistant/config", json={
                "config_id": cfg_id, "name": "默认智能体", "capability_routes": {},
                "knowledge_set_ids": [], "asset_scope_id": view.get("asset_scope_id"),
                "tool_set_id": view.get("tool_set_id"),
                "tool_enabled": view.get("tool_enabled") or {},
                "conversation_policy": {}, "expected_revision": int(view["revision"])})
            ctx.call("POST", "/api/v1/assistant/publish", json={"config_id": cfg_id})
        active = ctx.call("GET", "/api/v1/assistant/active")
        assert not (active.get("knowledge_set_ids") or []), active
        return f"active={active.get('name')} ks={active.get('knowledge_set_ids')}"

    ctx.step("问答：知识集 + 已发布文档", _ks)
    ctx.step("问答：文档入库发布", _doc)
    ctx.step("问答：助手发布（挂知识集）", _publish_assistant)
    ctx.step("问答：SSE 全流程 + 引用", _ask)
    ctx.step("问答：会话消息回读", _messages)
    ctx.step("问答：恢复默认智能体（清空知识集）", _restore)


# ---------------------------------------------------------------- 11. 审计 / 任务 / 工单
def phase_audit(ctx: Ctx) -> None:
    print("\n== 审计 ==")

    def _codes():
        got = ctx.call("GET", "/api/v1/audit-logs/event-codes?limit=200")
        assert got, got
        return f"{len(got)} 个事件码"

    def _list():
        got = ctx.call("GET", "/api/v1/audit-logs?page_size=20")
        rows = got.get("data") or []
        assert rows, got
        assert all(r.get("event_code") for r in rows)
        return f"{len(rows)} 条（首条 {rows[0]['event_code']}）"

    def _filtered():
        got = ctx.call(
            "GET", "/api/v1/audit-logs?event_code=knowledge_set_created&page_size=5")
        rows = got.get("data") or []
        assert all(r["event_code"] == "knowledge_set_created" for r in rows), rows[:1]
        return f"{len(rows)} 条 knowledge_set_created"

    ctx.step("审计：事件码清单", _codes)
    ctx.step("审计：分页查询", _list)
    ctx.step("审计：按事件码过滤", _filtered)


def phase_jobs(ctx: Ctx) -> None:
    print("\n== 任务中心 ==")

    def _list():
        got = ctx.call("GET", "/api/v1/jobs?page_size=20")
        rows = got.get("data") or []
        assert rows, got
        ctx.ids["job_id"] = int(rows[0]["job_id"])
        kind = rows[0].get("type") or rows[0].get("job_type")
        return f"{len(rows)} 条（首条 {kind} {rows[0]['status']}）"

    def _detail():
        got = ctx.call("GET", f"/api/v1/jobs/{int(ctx.ids['job_id'])}")
        assert int(got["job_id"]) == int(ctx.ids["job_id"])
        return f"status={got['status']} revision={got['revision']}"

    def _cancel_pending():
        rows = ctx.call("GET", "/api/v1/jobs?status=PENDING&page_size=50").get("data") or []
        if not rows:
            return "跳过（无 PENDING 任务）"
        job_id = int(rows[0]["job_id"])
        got = ctx.call("POST", f"/api/v1/jobs/{job_id}/cancel",
                       json={"reason": "E2E 取消验证"}, expect=(200, 202))
        return f"job={job_id} -> {got.get('status')}"

    ctx.step("任务：列表", _list)
    ctx.step("任务：详情", _detail)
    ctx.step("任务：取消 PENDING", _cancel_pending)


def phase_ticket(ctx: Ctx) -> None:
    print("\n== 工单（只读 + 契约）==")

    def _list():
        got = ctx.call("GET", "/api/v1/tickets?page_size=10")
        rows = got.get("data") or []
        return f"{len(rows)} 条工单"

    def _missing():
        resp = ctx.client.get("/api/v1/tickets/TESTE2E-NOT-EXIST", headers=ctx.hdr())
        assert resp.status_code == 404, f"{resp.status_code} {resp.text[:200]}"
        return f"404 {resp.json().get('code')}"

    ctx.step("工单：列表", _list)
    ctx.step("工单：不存在返回 404", _missing)


PHASES = {
    "system": phase_system,
    "model": phase_model,
    "datasource": phase_datasource,
    "knowledge": phase_knowledge,
    "agent": phase_agent,
    "authz": phase_authz,
    "graph": phase_graph,
    "rule": phase_rule,
    "incident": phase_incident,
    "chat": phase_chat,
    "audit": phase_audit,
    "jobs": phase_jobs,
    "ticket": phase_ticket,
}


def cleanup_ctx(ctx: Ctx) -> None:
    print("\n== 清理 ==")
    for kind, path, ident in reversed(ctx.cleanup):
        try:
            if kind == "knowledge_doc":
                continue  # 文档无删除接口，按 TESTE2E 标题由 SQL 清理脚本处理
            ctx.call("DELETE", path, expect=(200, 204, 404, 409))
            print(f"  deleted {kind}={ident}")
        except Exception as exc:  # noqa: BLE001
            print(f"  cleanup {kind}={ident} skipped: {str(exc)[:120]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="all")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    names = list(PHASES) if args.phase == "all" else [p.strip() for p in args.phase.split(",")]
    ctx = Ctx()
    login(ctx)
    for name in names:
        if name not in PHASES:
            print(f"unknown phase {name}")
            return 2
        PHASES[name](ctx)
    if not args.keep:
        cleanup_ctx(ctx)

    ok = sum(1 for _n, passed, _d in ctx.results if passed)
    bad = [(n, d) for n, passed, d in ctx.results if not passed]
    print(f"\n== 汇总: {ok}/{len(ctx.results)} PASS, {len(bad)} FAIL ==")
    for n, d in bad:
        print(f"  FAIL {n}: {d[:300]}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
