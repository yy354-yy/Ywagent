# -*- coding: utf-8 -*-
"""清理 TESTM3DS 测试残留数据源（一次性运维脚本）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402
from backend.shared.persistence.base import _get_default_sessionmaker  # noqa: E402
sm = _get_default_sessionmaker()
with sm() as s, s.begin():
    a = s.execute(text(
        "DELETE FROM datasource_sync_state WHERE datasource_id IN "
        "(SELECT datasource_id FROM datasource WHERE created_by = 'pytest-m3ds')")).rowcount
    b = s.execute(text(
        "DELETE FROM datasource WHERE created_by = 'pytest-m3ds'")).rowcount
    print("sync_state deleted:", a, "| datasource deleted:", b)
    n = s.execute(text(
        "SELECT count(*) FROM datasource WHERE name LIKE 'TEST%'")).scalar()
    print("remaining TEST%:", n)
