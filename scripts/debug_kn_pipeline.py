"""调试 KN 管道失败：复刻 test_pipeline_md_publish 流程，打印失败阶段与堆栈。"""
import os
import traceback

os.environ.setdefault("OPS_MINIO_ENDPOINT", "http://192.168.27.129:19000"); os.environ.setdefault("OPS_MINIO_ACCESS_KEY", "ywops"); os.environ.setdefault("OPS_MINIO_SECRET_KEY", "ywops-minio-2026"); os.environ.setdefault("OPS_MILVUS_URI", "http://192.168.27.129:19530"); os.environ.setdefault(
    "OPS_DB_DSN",
    "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent",
)

import backend.shared.persistence.dialects.kingbase.dialect  # noqa
from backend.shared.common.ids import new_public_id
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import backend.core.modules.knowledge.pipeline as pipeline

eng = create_engine(
    "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")
SM = sessionmaker(bind=eng, autoflush=True, expire_on_commit=False)
COLLECTION_NAME = "embed_DEBUG_a1"

orig_mark_failed = pipeline._mark_failed


def traced_mark_failed(doc_version_id, step, code, detail):
    print(f"!!! _mark_failed step={step} code={code}")
    traceback.print_stack()
    print("detail:", detail[:300])
    return orig_mark_failed(doc_version_id, step, code, detail)


pipeline._mark_failed = traced_mark_failed


def _cleanup(eng):
    with eng.begin() as c:
        c.execute(text(
            "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk "
            "WHERE document_version_id IN (SELECT doc_version_id FROM document_version "
            "WHERE document_id IN (SELECT doc_id FROM knowledge_document "
            "WHERE title LIKE 'DEBUGKN%')))"))
        c.execute(text(
            "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id "
            "FROM document_version WHERE document_id IN (SELECT doc_id "
            "FROM knowledge_document WHERE title LIKE 'DEBUGKN%'))"))
        c.execute(text(
            "DELETE FROM document_version WHERE document_id IN (SELECT doc_id "
            "FROM knowledge_document WHERE title LIKE 'DEBUGKN%')"))
        c.execute(text(
            "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id "
            "FROM knowledge_set WHERE name LIKE 'DEBUGKN%')"))
        c.execute(text("DELETE FROM knowledge_set WHERE name LIKE 'DEBUGKN%'"))
        c.execute(text("DELETE FROM knowledge_document WHERE title LIKE 'DEBUGKN%'"))


_cleanup(eng)

MD_DOC = "# 标题\n\n内容段落一 DEBUGKN 内容。\n\n## 小节\n\n更多内容。错误码 ERR-1234。\n"

vid = None
ks_id = None
doc_id = None
with SM() as s:
    pid = new_public_id()
    ks_id = s.execute(text(
        "INSERT INTO knowledge_set(public_id, name, retriever_config_json, created_by, updated_by) "
        "VALUES(:p,'DEBUGKN-set','{}','dbg','dbg') RETURNING ks_id"), {"p": pid}).scalar_one()
    dp = new_public_id()
    doc_id = s.execute(text(
        "INSERT INTO knowledge_document(public_id, doc_type, title, source, created_by, updated_by) "
        "VALUES(:p,'MD','DEBUGKN-doc','UPLOAD','dbg','dbg') RETURNING doc_id"), {"p": dp}).scalar_one()
    vp = new_public_id()
    vid = s.execute(text(
        "INSERT INTO document_version(public_id, document_id, version, minio_key, "
        "status, created_by, updated_by) "
        "VALUES(:p,:d,1,'','UPLOADED','dbg','dbg') RETURNING doc_version_id"),
        {"p": vp, "d": doc_id}).scalar_one()
    mp = new_public_id()
    s.execute(text(
        "INSERT INTO knowledge_set_member(ks_id, document_version_id, status, "
        "created_by, updated_by) VALUES(:k,:v,'ACTIVE','dbg','dbg')"),
        {"k": ks_id, "v": vid})
    s.commit()

status = pipeline.process_document(
    vid, embed_fn=lambda texts: [[1.0] * 8 for _ in texts],
    collection=COLLECTION_NAME,
)
print("status:", status)

with eng.connect() as c:
    row = c.execute(text(
        "SELECT status, process_step, error_summary FROM public.document_version "
        "WHERE doc_version_id = :i"), {"i": vid}).first()
    print("row:", row)

_cleanup(eng)
