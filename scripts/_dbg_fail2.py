# -*- coding: utf-8 -*-
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text
import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401

eng = create_engine("kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")
with eng.connect() as c:
    ev = c.execute(text(
        "SELECT evidence_code, kind, required_flag, supporting_flag "
        "FROM public.evidence WHERE run_id = 1178 ORDER BY evidence_id")).all()
    for e in ev:
        print("evidence:", e)
    tickets = c.execute(text(
        "SELECT public_id, status, title FROM public.work_order "
        "ORDER BY work_order_id DESC LIMIT 5")).all()
    for t in tickets:
        print("ticket:", t)
