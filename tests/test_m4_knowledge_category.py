"""M4-64 知识库分类字典（金仓实库；前缀 TESTKC / 操作者 pytest-kc）。

背景：用户要求去掉知识库「分级」，并把「分类」从自由文本改成字典项
（先建分类，再在新建/编辑知识库时下拉选择），避免随手输入产生不可维护的分类。

覆盖：
1. 新建分类 + 名称重复被拒（COMMON-0409）；
2. 知识库按 category_id 引用分类，并在 category 快照列写入名称；
3. 引用不存在的分类 404、引用停用分类 422；
4. 分类改名同步刷新知识库快照；
5. 删除被引用分类被拒（in_use），解除引用后可删；
6. 知识库列表返回 category_id（前端据此回填下拉）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from backend.shared.common.errors import ApiError

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OP = "pytest-kc"


def _sfx() -> str:
    return uuid.uuid4().hex[:8]


def test_category_crud_and_reference(kingbase_engine, sessionmaker_) -> None:  # noqa: ANN001
    from backend.core.modules.knowledge.service import KnowledgeService

    svc = KnowledgeService()
    sfx = _sfx()
    cat_name = f"TESTKC-分类-{sfx}"
    ks_name = f"TESTKC-知识库-{sfx}"

    session = sessionmaker_()
    try:
        cat = svc.create_category(session, name=cat_name, created_by=OP)
        cat_id = int(cat["category_id"])
        assert cat["name"] == cat_name
        assert cat["ks_count"] == 0
        session.commit()
    finally:
        session.close()

    # 1. 重名被拒
    session = sessionmaker_()
    try:
        with pytest.raises(ApiError) as ei:
            svc.create_category(session, name=cat_name, created_by=OP)
        assert ei.value.code == "COMMON-0409"
        session.rollback()
    finally:
        session.close()

    # 2. 知识库引用分类 + 名称快照
    session = sessionmaker_()
    try:
        ks = svc.create_knowledge_set(
            session, name=ks_name, category_id=cat_id, created_by=OP)
        ks_id = int(ks["ks_id"])
        assert ks["category_id"] == cat_id
        assert ks["category"] == cat_name
        assert "grade" not in ks
        session.commit()
    finally:
        session.close()

    # 3. 分类列表带引用数；知识库列表带 category_id
    session = sessionmaker_()
    try:
        rows = {c["category_id"]: c for c in svc.list_categories(session)}
        assert rows[cat_id]["ks_count"] == 1
        sets = {int(s["ks_id"]): s for s in svc.list_knowledge_sets(
            session, status=None, include_disabled=True)}
        assert sets[ks_id]["category_id"] == cat_id
    finally:
        session.close()

    # 4. 删除被引用分类被拒
    session = sessionmaker_()
    try:
        with pytest.raises(ApiError) as ei:
            svc.delete_category(session, cat_id, deleted_by=OP)
        assert ei.value.code == "COMMON-0409"
        assert ei.value.details.get("reason") == "in_use"
        session.rollback()
    finally:
        session.close()

    # 5. 改名同步刷新知识库快照
    new_name = f"{cat_name}-改名"
    session = sessionmaker_()
    try:
        svc.update_category(session, cat_id, {"name": new_name}, updated_by=OP)
        session.commit()
    finally:
        session.close()
    session = sessionmaker_()
    try:
        view = svc.get_knowledge_set(session, ks_id)
        assert view["category"] == new_name
        assert view["category_id"] == cat_id
    finally:
        session.close()

    # 6. 解除引用后可删除分类
    session = sessionmaker_()
    try:
        svc.update_knowledge_set(session, ks_id, {"category_id": None}, updated_by=OP)
        session.commit()
    finally:
        session.close()
    session = sessionmaker_()
    try:
        out = svc.delete_category(session, cat_id, deleted_by=OP)
        assert out["deleted"] is True
        session.commit()
    finally:
        session.close()


def test_category_reference_validation(kingbase_engine, sessionmaker_) -> None:  # noqa: ANN001
    from backend.core.modules.knowledge.service import KnowledgeService

    svc = KnowledgeService()
    sfx = _sfx()

    # 不存在的分类 → 404
    session = sessionmaker_()
    try:
        with pytest.raises(ApiError) as ei:
            svc.create_knowledge_set(
                session, name=f"TESTKC-无分类-{sfx}", category_id=999_999_999,
                created_by=OP)
        assert ei.value.code == "COMMON-0404"
        session.rollback()
    finally:
        session.close()

    # 停用分类不能被新知识库选用 → 422
    session = sessionmaker_()
    try:
        cat = svc.create_category(session, name=f"TESTKC-停用-{sfx}", created_by=OP)
        cat_id = int(cat["category_id"])
        svc.update_category(session, cat_id, {"status": "DISABLED"}, updated_by=OP)
        session.commit()
    finally:
        session.close()
    session = sessionmaker_()
    try:
        with pytest.raises(ApiError) as ei:
            svc.create_knowledge_set(
                session, name=f"TESTKC-停用引用-{sfx}", category_id=cat_id,
                created_by=OP)
        assert ei.value.code == "COMMON-0422"
        assert ei.value.details.get("reason") == "category_disabled"
        session.rollback()
    finally:
        session.close()

    # 清理停用分类（无引用可删）
    session = sessionmaker_()
    try:
        svc.delete_category(session, cat_id, deleted_by=OP)
        session.commit()
    finally:
        session.close()
    with kingbase_engine.connect() as conn:
        left = conn.execute(text(
            "SELECT count(*) FROM public.knowledge_category WHERE category_id = :i"),
            {"i": cat_id}).scalar()
    assert int(left or 0) == 0
