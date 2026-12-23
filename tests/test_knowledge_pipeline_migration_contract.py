"""m4_0033 迁移脚本静态契约（不依赖数据库，默认真实执行）。

核对：revision 链、只新增/删除两张新表（不 ALTER 既有表）、迁移列与 ORM 模型一致、
默认流水线种子幂等且 public_id 长度 26。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from backend.core.modules.knowledge.models import (
    KnowledgePipeline,
    KnowledgePipelineRun,
)

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "backend/core/migrations/versions/m4_0033_knowledge_pipeline.py"


def _tree() -> tuple[ast.Module, dict[str, ast.FunctionDef]]:
    source = VERSION_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    funcs = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in ("upgrade", "downgrade")
    }
    assert set(funcs) == {"upgrade", "downgrade"}
    return tree, funcs


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _calls(func: ast.FunctionDef) -> list[ast.Call]:
    return [node for node in ast.walk(func) if isinstance(node, ast.Call)]


def _module_constants(tree: ast.Module) -> dict[str, object]:
    out: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant):
                    out[target.id] = node.value.value
    return out


def test_migration_revision_chain_and_header():
    tree, _ = _tree()
    consts = _module_constants(tree)
    assert consts["revision"] == "m4_0033_knowledge_pipeline"
    assert consts["down_revision"] == "m4_0032_free_query_global_policy"
    prev = ROOT / "backend/core/migrations/versions/m4_0032_free_query_global_policy.py"
    prev_tree = ast.parse(prev.read_text(encoding="utf-8"))
    assert _module_constants(prev_tree)["revision"] == consts["down_revision"]


def test_upgrade_only_creates_new_tables_and_seed_is_idempotent():
    tree, funcs = _tree()
    upgrade = funcs["upgrade"]
    calls = _calls(upgrade)
    call_names = [name for name in (_call_name(c) for c in calls) if name]
    # 禁止修改既有表/数据（仅允许新表、索引、SET LOCAL、INSERT 种子）
    forbidden = (
        "op.alter_table", "op.batch_alter_table", "op.add_column",
        "op.drop_column", "op.rename_table", "op.drop_constraint",
        "op.create_foreign_key", "op.execute",
    )
    for name in call_names:
        assert name not in forbidden, f"m4_0033 不应调用 {name}"

    created: list[str] = []
    for call in calls:
        if _call_name(call) == "op.create_table":
            table_arg = call.args[0] if call.args else None
            assert isinstance(table_arg, ast.Constant)
            created.append(table_arg.value)
    assert created == ["knowledge_pipeline", "knowledge_pipeline_run"]

    indexes: set[str] = set()
    for call in calls:
        if _call_name(call) == "op.create_index":
            index_arg = call.args[0] if call.args else None
            table_arg = call.args[1] if len(call.args) > 1 else None
            assert isinstance(index_arg, ast.Constant) and isinstance(table_arg, ast.Constant)
            indexes.add(index_arg.value)
            assert table_arg.value in created
    source = VERSION_FILE.read_text(encoding="utf-8")
    assert {
        "ix_knowledge_pipeline_enabled",
        "ix_knowledge_pipeline_is_default",
        "ix_knowledge_pipeline_status",
        "ix_knowledge_pipeline_run_pipeline_id",
        "ix_knowledge_pipeline_run_document_id",
        "ix_knowledge_pipeline_run_doc_version_id",
        "ix_knowledge_pipeline_run_status",
        "ix_knowledge_pipeline_run_parent_run_id",
    } <= indexes
    # 冻结口径：不建任何物理外键（仅逻辑关联 + 普通索引）
    all_call_names = [_call_name(c) for c in calls]
    assert "op.create_foreign_key" not in all_call_names
    assert "sa.ForeignKey" not in [
        _call_name(c) for c in calls if _call_name(c)
    ]
    assert "sa.ForeignKeyConstraint" not in all_call_names
    assert "ForeignKey" not in source

    source = VERSION_FILE.read_text(encoding="utf-8")
    # 种子：默认流水线 + enabled true + ACTIVE + 幂等 ON CONFLICT DO NOTHING
    assert "默认知识流水线" in source
    assert "ON CONFLICT DO NOTHING" in source
    match = re.search(r"'(kp_default_[0-9]+)'", source)
    assert match is not None, "缺少默认流水线 public_id 种子"
    assert len(match.group(1)) == 26
    assert "INSERT INTO public.knowledge_pipeline" in source
    assert "TRUE" in source and "'ACTIVE'" in source

    # 幂等种子只插入新表，不更新/删除既有表；种子 SQL 内联字面量（无 :policy 绑定）
    executed_texts: list[str] = []
    for call in calls:
        if _call_name(call) != "sa.text" or not call.args:
            continue
        arg = call.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            executed_texts.append(arg.value)
        elif isinstance(arg, ast.JoinedStr):
            executed_texts.append("".join(
                value.value for value in arg.values
                if isinstance(value, ast.Constant) and isinstance(value.value, str)))
    assert any("SET LOCAL lock_timeout" in text_value for text_value in executed_texts)
    assert any("INSERT INTO public.knowledge_pipeline" in text_value
               for text_value in executed_texts)
    assert ":policy" not in source
    assert all("CAST(NULL" not in text_value for text_value in executed_texts)
    for text_value in executed_texts:
        upper = text_value.upper()
        assert "ALTER TABLE" not in upper
        assert "UPDATE " not in upper and "DELETE FROM" not in upper


def test_offline_alembic_sql_contains_full_seed_policy():
    """审计要求：alembic --sql 离线输出必须内联完整默认策略，不得渲染 CAST(NULL)。"""
    import contextlib
    import io
    import os

    from alembic import command
    from alembic.config import Config

    previous = os.environ.get("OPS_DB_DSN")
    os.environ["OPS_DB_DSN"] = ""
    try:
        # 不带 config_file_name：避免 env.py 的 fileConfig 关闭/重置全局 logger
        # （否则后续 caplog 用例 test_secret_config 在整套测试中受顺序影响失败）。
        cfg = Config()
        cfg.set_main_option("script_location", str(ROOT / "backend/core/migrations"))
        cfg.set_main_option("sqlalchemy.url", "postgresql://offline@localhost/offline")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            command.upgrade(
                cfg, "m4_0032_free_query_global_policy:m4_0033_knowledge_pipeline",
                sql=True)
    finally:
        if previous is None:
            os.environ.pop("OPS_DB_DSN", None)
        else:
            os.environ["OPS_DB_DSN"] = previous
    sql = buf.getvalue()
    assert "INSERT INTO public.knowledge_pipeline" in sql
    assert "CAST(NULL" not in sql
    assert "CREATE TABLE public.knowledge_pipeline" in sql
    assert "CREATE TABLE public.knowledge_pipeline_run" in sql
    # 完整默认策略（nested canonical）随种子内联
    for key in ("allowed_modes", "defaults", "bounds", "parent_size",
                "llm_failure_policy", "FALLBACK", "kp_default_000000000000001"):
        assert key in sql, f"离线 SQL 缺少种子字段 {key}"


def test_downgrade_drops_only_new_tables_in_reverse_order():
    _, funcs = _tree()
    dropped: list[str] = []
    source = VERSION_FILE.read_text(encoding="utf-8")
    assert "SET LOCAL lock_timeout" in source
    for call in _calls(funcs["downgrade"]):
        name = _call_name(call)
        assert name in (
            "op.get_bind", "op.drop_table", "op.drop_index",
            "sa.text", "db.execute", "execute",
        ), f"downgrade 非法调用 {name}"
        if name == "op.drop_table":
            assert isinstance(call.args[0], ast.Constant)
            dropped.append(call.args[0].value)
        if name in ("op.execute",):
            raise AssertionError("downgrade 不应使用 op.execute")
    assert dropped == ["knowledge_pipeline_run", "knowledge_pipeline"]
    # drop_table 不得带 CASCADE（仅删新表，不波及依赖对象）
    for call in _calls(funcs["downgrade"]):
        if _call_name(call) == "op.drop_table":
            for kw in call.keywords:
                assert kw.arg != "cascade"


def test_migration_columns_match_orm_models():
    _, funcs = _tree()
    by_table: dict[str, list[str]] = {}
    for call in _calls(funcs["upgrade"]):
        if _call_name(call) != "op.create_table":
            continue
        table = call.args[0].value
        columns: list[str] = []
        for node in call.args[1:]:
            if isinstance(node, ast.Call) and _call_name(node) == "sa.Column":
                assert isinstance(node.args[0], ast.Constant)
                columns.append(node.args[0].value)
        by_table[table] = columns
    # *_AUDIT_COLS 拼接在 Column 列表里，这里与 ORM 字段做包含核对（忽略 audit 4 列位置）
    audit = {"created_at", "created_by", "updated_at", "updated_by"}
    for model, table in ((KnowledgePipeline, "knowledge_pipeline"),
                         (KnowledgePipelineRun, "knowledge_pipeline_run")):
        orm_cols = {column.name for column in model.__table__.columns}
        assert orm_cols == set(by_table[table]) | audit, (
            f"{table} 迁移列与 ORM 不一致: {orm_cols ^ (set(by_table[table]) | audit)}")
