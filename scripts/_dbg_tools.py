# -*- coding: utf-8 -*-
from sqlalchemy import text
from backend.shared.persistence.base import _get_default_sessionmaker
sm = _get_default_sessionmaker()
with sm() as s:
    tools = s.execute(text(
        "SELECT tool_name, status, error_code, summary_text, response_json::text "
        "FROM tool_invocation WHERE run_id="
        "(SELECT run_id FROM agent_run WHERE public_id='01M93FFQWX5WVPSW6KVPKDYM1E') "
        "ORDER BY invocation_id")).all()
    for t in tools:
        print(t[0], "|", t[1], "|", t[2], "|", (t[3] or "")[:60])
        if t[0] == "graph.query":
            print("   resp:", (t[4] or "")[:400])
