import backend.shared.persistence.dialects.kingbase.dialect  # noqa
from sqlalchemy import create_engine, text

eng = create_engine(
    "kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")
with eng.begin() as c:
    # 1. member 引用了不在 document_version 中的 version（孤儿）
    c.execute(text(
        "DELETE FROM knowledge_set_member WHERE document_version_id NOT IN "
        "(SELECT doc_version_id FROM public.document_version)"))
    # 2. chunk_term/chunk 引用了不在 document_version 中的 version（孤儿）
    c.execute(text(
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk "
        "WHERE document_version_id NOT IN "
        "(SELECT doc_version_id FROM public.document_version))"))
    c.execute(text(
        "DELETE FROM chunk WHERE document_version_id NOT IN "
        "(SELECT doc_version_id FROM public.document_version)"))
    # 3. DEBUGKN 的 member
    c.execute(text(
        "DELETE FROM knowledge_set_member WHERE ks_id IN "
        "(SELECT ks_id FROM knowledge_set WHERE name LIKE 'DEBUGKN%')"))
    # 4. DEBUGKN 的 chunk_term/chunk/document_version/document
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
    c.execute(text("DELETE FROM knowledge_set WHERE name LIKE 'DEBUGKN%'"))
    c.execute(text("DELETE FROM knowledge_document WHERE title LIKE 'DEBUGKN%'"))
print("orphan cleanup done")
