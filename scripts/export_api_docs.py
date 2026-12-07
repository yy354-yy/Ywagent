"""从后端实际实现生成接口文档（Markdown + openapi.json）。

用法（仓库根目录）：
    python scripts/export_api_docs.py                 # 全量：含响应采样
    python scripts/export_api_docs.py --no-sample     # 只导出 schema，不调用接口
    python scripts/export_api_docs.py --out docs/api  # 指定输出目录

产出：
    <out>/openapi.json          机器可读契约（可喂给 openapi-typescript）
    <out>/后端接口文档.md       人读文档（路径/方法/权限/参数/请求体/响应结构/错误码）

设计要点：
- 路径与方法来自 create_app().openapi()，与运行时一致，不手写。
- 权限码由 AST 扫描路由装饰器函数体内的 require_permission 调用得到。
- 响应结构用 TestClient 进程内采样真实返回（仅 GET），保留字段名与类型，
  数组只取第一项，敏感键脱敏；采样失败则回退为「未采样」。
"""

from __future__ import annotations

import argparse
import ast
import glob
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 连接信息只从 OPS_* 环境变量读取。文档导出脚本不得内置现场地址或凭据；
# 未配置外部依赖时仍可使用 --no-sample 导出机器契约。

import logging  # noqa: E402

METHODS = ("get", "post", "put", "patch", "delete")
SENSITIVE = re.compile(r"(password|passwd|secret|token|api_key|key_hash|credential|cipher)", re.I)

MODULE_CN = {
    "auth": "认证与会话",
    "credential": "密钥库凭据",
    "credentials": "密钥库凭据",
    "incident": "事件",
    "incidents": "事件",
    "alert": "告警接入",
    "alert-ingest": "告警接入",
    "ingest": "告警接入",
    "analysis": "分析运行/证据/事实卡",
    "analyses": "分析运行/证据/事实卡",
    "ticket": "工单",
    "tickets": "工单",
    "rule": "规则",
    "rules": "规则",
    "job": "任务",
    "jobs": "任务",
    "outbox": "Outbox 对账",
    "metric": "指标",
    "metrics": "指标",
    "datasource": "数据源",
    "datasources": "数据源",
    "sql-template": "只读 SQL 模板",
    "sql-templates": "只读 SQL 模板",
    "probe": "探针",
    "probes": "探针",
    "asset": "资产",
    "assets": "资产",
    "asset-match-pending": "资产匹配",
    "topology": "拓扑/图谱",
    "knowledge": "知识库",
    "assistant": "智能体配置",
    "conversation": "会话与消息",
    "conversations": "会话与消息",
    "report": "报表",
    "reports": "报表",
    "risk": "风险预测",
    "risk-indicators": "风险预测",
    "risk-forecasts": "风险预测",
    "container": "容器发布",
    "container-projects": "容器发布",
    "deploy-environments": "容器发布",
    "deploy-templates": "容器发布",
    "deployments": "容器发布",
    "model": "模型配额与路由",
    "model-quotas": "模型配额与路由",
    "model-routes": "模型配额与路由",
    "model-usage": "模型配额与路由",
    "api-keys": "开放 API",
    "api_key": "开放 API",
    "embed": "开放 API",
    "openapi": "开放 API",
    "run": "智能体运行",
    "runs": "智能体运行",
    "agent": "智能体运行",
    "audit": "审计日志",
    "audit-logs": "审计日志",
    "identity": "用户与组织",
    "users": "用户与组织",
    "orgs": "用户与组织",
    "organizations": "用户与组织",
    "authorization": "角色与权限",
    "roles": "角色与权限",
    "permissions": "角色与权限",
    "menus": "菜单管理",
    "graph": "图谱管理",
    "graph-config": "图谱管理",
}


# 文档中模块的展示顺序（未列出的排在最后）
MODULE_ORDER = [
    "auth", "credential", "incident", "analysis", "analyses", "ticket", "job", "rule", "datasource",
    "knowledge", "assistant", "conversation", "topology", "report", "metric", "asset",
    "probe", "risk", "container", "model", "openapi", "api_key", "embed", "outbox",
    "alert-ingest", "agent", "identity", "authorization", "menus", "audit", "graph",
]


def tag_rank(tag: str) -> int:
    return MODULE_ORDER.index(tag) if tag in MODULE_ORDER else 999


def cn_summary(op: dict) -> str:
    """优先用中文 description 首句，回退到 FastAPI 生成的英文 summary。"""
    desc = (op.get("description") or "").strip().split("\n")[0]
    if desc and re.search(r"[\u4e00-\u9fff]", desc):
        return desc
    return op.get("summary") or ""


def param_type(sch: dict) -> str:
    t = sch.get("type")
    if not t:
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in sch.get(key, []):
                st = sub.get("type")
                if st and st != "null":
                    return st
    if t == "array":
        return f"array<{sch.get('items', {}).get('type', 'any')}>"
    return t or "any"


# --------------------------------------------------------------------------
# 权限码：AST 扫描
# --------------------------------------------------------------------------
def extract_permissions(root: Path) -> dict[tuple[str, str], str]:
    """返回 {(METHOD, full_path): permission} 或 'login'（仅登录）/''（公开）。"""
    out: dict[tuple[str, str], str] = {}
    files = (
        sorted(glob.glob(str(root / "backend/core/api/v1/*.py")))
        + sorted(glob.glob(str(root / "backend/core/api/ingest/*.py")))
        + sorted(glob.glob(str(root / "backend/agent/api/*.py")))
    )
    for fp in files:
        try:
            tree = ast.parse(Path(fp).read_text(encoding="utf-8-sig"))
        except SyntaxError:
            continue
        prefixes: dict[str, str] = {}
        constants: dict[str, str] = {}
        for node in tree.body:
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        constants[target.id] = node.value.value
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                fn = node.value.func
                name = getattr(fn, "id", None) or getattr(fn, "attr", None)
                if name != "APIRouter":
                    continue
                prefix = ""
                for kw in node.value.keywords:
                    if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                        prefix = str(kw.value.value)
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        prefixes[tgt.id] = prefix
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
                    continue
                router_name = getattr(dec.func.value, "id", None)
                method = dec.func.attr.lower()
                if router_name not in prefixes or method not in METHODS:
                    continue
                sub = ""
                if dec.args and isinstance(dec.args[0], ast.Constant):
                    sub = str(dec.args[0].value)
                full = (prefixes[router_name] + sub).replace("//", "/")
                if not full.startswith("/api/v1"):
                    full = "/api/v1" + full
                perm = ""
                has_login = False
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Name) and inner.id in ("current_user", "require_login"):
                        has_login = True
                    if isinstance(inner, ast.Call):
                        fname = getattr(inner.func, "id", None) or getattr(inner.func, "attr", None)
                        if fname in ("require_permission", "require_any_permission"):
                            vals = [a.value for a in inner.args
                                    if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                            vals += [constants[a.id] for a in inner.args
                                     if isinstance(a, ast.Name) and a.id in constants]
                            for a in inner.args:
                                if isinstance(a, (ast.List, ast.Tuple)):
                                    vals += [
                                        e.value
                                        for e in a.elts
                                        if isinstance(e, ast.Constant) and isinstance(e.value, str)
                                    ]
                            if vals:
                                perm = " / ".join(vals) if perm == "" else perm + " | " + " / ".join(vals)
                        if fname == "current_user":
                            has_login = True
                if not perm:
                    perm = "login" if has_login else ""
                out[(method.upper(), full.rstrip("/") or "/")] = perm
    return out


# --------------------------------------------------------------------------
# 响应采样
# --------------------------------------------------------------------------
def shape_of(value, depth: int = 0):
    if depth >= 4:
        return "…"
    if isinstance(value, dict):
        return {k: ("***" if SENSITIVE.search(k) else shape_of(v, depth + 1)) for k, v in list(value.items())[:40]}
    if isinstance(value, list):
        return [shape_of(value[0], depth + 1)] if value else []
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "string"


def sample_responses(app, tokens: dict[str, str], schema: dict) -> dict[str, dict]:
    from fastapi.testclient import TestClient

    client = TestClient(app, raise_server_exceptions=False)
    headers = {"X-Request-ID": "api-doc-export", "Accept": "application/json"}
    if tokens.get("token"):
        headers["Authorization"] = f"Bearer {tokens['token']}"

    result: dict[str, dict] = {}
    lists: dict[str, list] = {}

    def call(method: str, path: str) -> tuple[int, object]:
        try:
            resp = client.request(method, path, headers=headers, timeout=30)
            try:
                body = resp.json()
            except Exception:
                body = resp.text[:200]
            return resp.status_code, body
        except Exception as exc:  # noqa: BLE001
            return -1, f"{type(exc).__name__}: {exc}"

    # 1) 无路径参数的 GET
    for path, ops in schema["paths"].items():
        if "get" not in ops or re.search(r"\{[^}]+\}", path):
            continue
        status, body = call("GET", path)
        result[("GET", path)] = {"status": status, "shape": shape_of(body)}
        if status == 200 and isinstance(body, dict):
            data = body.get("data", body)
            if isinstance(data, list) and data:
                lists[path] = data

    # 2) 单参数 GET：用同资源列表首条记录的 id 填充
    for path, ops in schema["paths"].items():
        if "get" not in ops or not re.search(r"\{[^}]+\}", path):
            continue
        prefix = path.split("{")[0].rstrip("/")
        parent = None
        for lp, rows in lists.items():
            if lp.rstrip("/") == prefix:
                parent = rows
                break
        if not parent:
            result[("GET", path)] = {"status": None, "shape": None, "note": "需路径参数，未采样"}
            continue
        row = parent[0] if isinstance(parent[0], dict) else {}
        rid = None
        for k, v in row.items():
            if (k.endswith("_id") or k == "id") and isinstance(v, (str, int)):
                rid = v
                break
        if rid is None:
            result[("GET", path)] = {"status": None, "shape": None, "note": "列表元素无 id 字段"}
            continue
        filled = re.sub(r"\{[^}]+\}", str(rid), path, count=1)
        status, body = call("GET", filled)
        result[("GET", path)] = {"status": status, "shape": shape_of(body), "filled_as": filled}
    return result


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
def type_cn(t: str) -> str:
    return {"string": "string", "integer": "int", "number": "float", "boolean": "bool"}.get(t, t)


def render_shape(value, indent: int = 0) -> list[str]:
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                lines.append(f"{pad}{k}:")
                lines.extend(render_shape(v, indent + 1))
            else:
                lines.append(f"{pad}{k}: {v}")
    elif isinstance(value, list):
        if value and isinstance(value[0], (dict, list)):
            lines.append(f"{pad}- (array of):")
            lines.extend(render_shape(value[0], indent + 1))
        elif not value:
            lines.append(f"{pad}- []   # 当前无数据")
        else:
            lines.append(f"{pad}- {value[0]}")
    else:
        lines.append(f"{pad}{value}")
    return lines


def schema_fields(schema: dict, name: str, defs: dict, seen: set | None = None) -> list[str]:
    """把 $ref 展开为字段表（Markdown）。"""
    seen = seen or set()
    if name in seen or len(seen) > 12:
        return [f"| `{name}` | 递归引用 | |"]
    seen = seen | {name}
    node = defs.get(name)
    if not node:
        return [f"| `{name}` | 未找到定义 | |"]
    rows: list[str] = []
    props = node.get("properties", {})
    required = set(node.get("required", []))
    for pname, pnode in props.items():
        if "$ref" in pnode:
            ref = pnode["$ref"].split("/")[-1]
            rows.append(f"| `{pname}` | {ref} | {'是' if pname in required else '否'} |")
        elif pnode.get("type") == "array":
            item = pnode.get("items", {})
            if "$ref" in item:
                rows.append(f"| `{pname}` | array<{item['$ref'].split('/')[-1]}> | {'是' if pname in required else '否'} |")
            else:
                rows.append(f"| `{pname}` | array<{item.get('type', 'any')}> | {'是' if pname in required else '否'} |")
        else:
            t = param_type(pnode)
            extra = ""
            if pnode.get("enum"):
                extra = "枚举: " + ", ".join(str(e) for e in pnode["enum"][:8])
            elif isinstance(pnode.get("anyOf"), list):
                types = [x.get("type") for x in pnode["anyOf"] if isinstance(x, dict) and x.get("type")]
                if "null" in types:
                    extra = "可空"
            rows.append(f"| `{pname}` | {t} | {'是' if pname in required else '否'} | {extra} |")
    return rows


def build_markdown(schema: dict, perms: dict, samples: dict, generated_at: str) -> str:
    defs = schema.get("components", {}).get("schemas", {})
    ops_all = []
    for path, ops in schema["paths"].items():
        for m in METHODS:
            if m in ops:
                ops_all.append((path, m, ops[m]))
    ops_all.sort(key=lambda x: (x[0], x[1]))

    groups: dict[str, list] = {}
    for path, m, op in ops_all:
        tag = (op.get("tags") or ["other"])[0]
        groups.setdefault(tag, []).append((path, m, op))

    lines: list[str] = []
    w = lines.append
    w("# 智能运维助手 · 后端接口文档")
    w("")
    w(f"> 由 `scripts/export_api_docs.py` 从**运行中的后端实现**自动生成，生成时间 `{generated_at}`。")
    w(f"> 共 {len(ops_all)} 个操作 / {len(schema['paths'])} 条路径 / {len(groups)} 个模块。")
    w("> 修改后端代码后请重新执行该脚本，不要手工编辑本文件。")
    w("")
    w("## 0. 给前端的三条硬约定")
    w("")
    w("1. **成功响应信封**：除 `identity /auth/*` 与 `/healthz`、`/metrics` 外，所有接口返回 `{\"data\": ...}`；")
    w("   分页接口为 `{\"data\": [...], \"page\": 1, \"page_size\": 20, \"total\": 100}`。")
    w("2. **命名**：请求与响应均为 `snake_case`；前端 `api/client.ts` 已在边界做 camelCase 转换。")
    w("3. **认证**：`Authorization: Bearer <access_token>`；登录响应顶层直接是 `access_token`（无 data 包裹）。")
    w("")
    sampled_ok = sum(1 for s in samples.values() if s.get("status") is not None)
    w("### 如何使用本文档")
    w("")
    w("- 找接口：先看「1. 端点总表」按模块定位，再看第 2 节对应明细（参数 / 请求体字段 / 响应结构 / 权限）。")
    w("- **响应结构**：标「实际响应结构」的是生成时对运行实例**真实调用**得到的字段树（数组只保留一项，敏感值脱敏）；")
    w(f"  当前覆盖率 {sampled_ok}/{len(ops_all)}，标「未采样」的多为需要路径参数的详情接口，"
      "说明生成时库中该资源为空——字段结构参考同资源列表接口的 `data` 元素。")
    w("- **机器可读**：同目录 `openapi.json` 可直接喂给 `openapi-typescript` 生成请求/响应类型。")
    w("- 文档与代码同步：后端改动后重新执行 `python scripts/export_api_docs.py`，不要手工改本文件。")
    w("")
    w("### 错误信封")
    w("")
    w("```json")
    w('{"code": "INC-1004", "message": "事件已合并，只读", "details": {}, "request_id": "…"}')
    w("```")
    w("")
    w("错误码唯一来源：`contracts/schemas/errors.yaml`（`scripts/check_contracts.py` 校验）。")
    w("常见：`COMMON-0401` 未登录、`COMMON-0403` 无权限、`COMMON-1404` 不存在、")
    w("`COMMON-1409` 版本冲突（乐观锁）、`COMMON-0429` 限流。")
    w("")
    w("---")
    w("")
    w("## 1. 端点总表")
    w("")
    w("| 模块 | 方法 | 路径 | 说明 | 权限 |")
    w("|---|---|---|---|---|")
    for tag in sorted(groups, key=tag_rank):
        cn = MODULE_CN.get(tag, tag)
        for path, m, op in groups[tag]:
            perm = perms.get((m.upper(), path.rstrip("/") or "/"), "")
            perm_s = "公开" if perm == "" else ("登录即可" if perm == "login" else perm)
            summary = cn_summary(op).replace("|", "/")
            w(f"| {cn} | `{m.upper()}` | `{path}` | {summary} | {perm_s} |")
    w("")
    w("---")
    w("")

    idx = 0
    for sec, tag in enumerate(sorted(groups, key=tag_rank), start=1):
        cn = MODULE_CN.get(tag, tag)
        w(f"## 2.{sec} {cn}（tag: `{tag}`）")
        w("")
        for path, m, op in groups[tag]:
            idx += 1
            perm = perms.get((m.upper(), path.rstrip("/") or "/"), "")
            perm_s = "公开" if perm == "" else ("登录即可" if perm == "login" else f"`{perm}`")
            w(f"### {idx}. `{m.upper()} {path}`")
            w("")
            desc = cn_summary(op)
            if desc:
                w(f"**说明**：{desc}")
                w("")
            w(f"**权限**：{perm_s}")
            w("")
            params = op.get("parameters") or []
            if params:
                w("**参数**")
                w("")
                w("| 位置 | 名称 | 类型 | 必填 | 说明 |")
                w("|---|---|---|---|---|")
                for p in params:
                    sch = p.get("schema", {})
                    t = param_type(sch)
                    w(
                        f"| {p.get('in')} | `{p.get('name')}` | {t} | "
                        f"{'是' if p.get('required') else '否'} | {(p.get('description') or '').replace('|', '/')} |"
                    )
                w("")
            rb = op.get("requestBody")
            if rb:
                ref = (
                    rb.get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                    .get("$ref", "")
                )
                if ref:
                    name = ref.split("/")[-1]
                    w(f"**请求体** `{name}`")
                    w("")
                    w("| 字段 | 类型 | 必填 | 备注 |")
                    w("|---|---|---|---|")
                    lines.extend(schema_fields(schema, name, defs))
                    w("")
                else:
                    w("**请求体**：自由 JSON（见实现）")
                    w("")
            sample = samples.get((m.upper(), path))
            resp = op.get("responses", {})
            codes = ", ".join(sorted(c for c in resp if c.isdigit()))
            w(f"**响应码**：{codes}")
            w("")
            if sample and sample.get("status") is not None:
                note = f"（采样 `{sample.get('filled_as')}`）" if sample.get("filled_as") else ""
                w(f"**实际响应结构**{note} · HTTP {sample['status']}")
                w("")
                w("```yaml")
                lines.extend(render_shape(sample["shape"]))
                w("```")
            elif sample:
                note = sample.get("note") or "未采样"
                hint = "；字段结构可参考同资源列表接口 `data` 元素" if "需路径参数" in note else ""
                w(f"**实际响应结构**：{note}{hint}")
            else:
                ref = (
                    resp.get("200", {})
                    .get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                )
                if ref.get("$ref"):
                    name = ref["$ref"].split("/")[-1]
                    w(f"**响应体** `{name}`")
                    w("")
                    w("| 字段 | 类型 | 必填 |")
                    w("|---|---|---|")
                    lines.extend(schema_fields(schema, name, defs))
                elif ref.get("type") == "object" and ref.get("additionalProperties"):
                    w("**响应体**：`{\"data\": ...}`（结构未声明，参考同类 GET）")
                else:
                    w("**响应体**：未声明")
            w("")
    w("---")
    w("")
    w("## 3. 附：请求体模型定义")
    w("")
    for name in sorted(defs):
        w(f"### `{name}`")
        w("")
        w("| 字段 | 类型 | 必填 | 备注 |")
        w("|---|---|---|---|")
        lines.extend(schema_fields(schema, name, defs))
        w("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/api")
    parser.add_argument("--no-sample", action="store_true")
    parser.add_argument("--username", default=os.getenv("OPS_DOC_USERNAME", "admin"))
    parser.add_argument("--password", default=os.getenv("OPS_DOC_PASSWORD"))
    args = parser.parse_args()

    from backend.app import create_app

    app = create_app()
    logging.disable(logging.CRITICAL)
    schema = app.openapi()

    out_dir = ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "openapi.json").write_text(
        json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    tokens: dict[str, str] = {}
    if not args.no_sample and args.password:
        from fastapi.testclient import TestClient

        c = TestClient(app, raise_server_exceptions=False)
        r = c.post("/api/v1/auth/login", json={"username": args.username, "password": args.password})
        if r.status_code == 200:
            tokens["token"] = r.json().get("access_token", "")
        else:
            print(f"[warn] 登录失败 {r.status_code}，响应采样将多为 401", file=sys.stderr)
    elif not args.no_sample:
        print("[warn] 未提供 OPS_DOC_PASSWORD/--password，按未登录身份采样", file=sys.stderr)

    perms = extract_permissions(ROOT)
    samples = {} if args.no_sample else sample_responses(app, tokens, schema)

    md = build_markdown(schema, perms, samples, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    (out_dir / "后端接口文档.md").write_text(md, encoding="utf-8")

    print(f"openapi.json  : {len(schema['paths'])} paths")
    print(f"文档          : {len(md.splitlines())} 行 -> {out_dir / '后端接口文档.md'}")
    print(f"权限解析      : {len(perms)} 条路由命中")
    print(f"响应采样      : {sum(1 for s in samples.values() if s.get('status') is not None)} 条成功")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
