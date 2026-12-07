# -*- coding: utf-8 -*-
"""查指标定义与样本 schema。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402
from backend.shared.persistence.base import _get_default_sessionmaker  # noqa: E402

sm = _get_default_sessionmaker()
with sm() as s:
    cols = [c[0] for c in s.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='metric_definition' AND table_schema='public' "
        "ORDER BY ordinal_position")).all()]
    print("metric_definition cols:", cols)
    rows = s.execute(text("SELECT * FROM public.metric_definition ORDER BY metric_id")).all()
    for r in rows:
        print(" ", dict(r._mapping))
    scols = [c[0] for c in s.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='metric_sample' AND table_schema='public' "
        "ORDER BY ordinal_position")).all()]
    print("metric_sample cols:", scols)
    tables = [r[0] for r in s.execute(text(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public' "
        "AND table_name LIKE 'metric%'")).all()]
    print("metric tables:", tables)
