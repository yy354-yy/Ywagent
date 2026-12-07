# -*- coding: utf-8 -*-
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402
from backend.shared.persistence.base import _get_default_sessionmaker, current_session  # noqa: E402
from backend.shared.persistence.base import transactional  # noqa: E402
from backend.core.modules.topology.service import TopologyService  # noqa: E402
from backend.shared.security import perm_cache  # noqa: F401,E402

sm = _get_default_sessionmaker()
with sm() as s:
    pass

svc = TopologyService()


@transactional()
def _read():
    from backend.shared.persistence.base import current_session

    pointer = current_session().execute(text(
        "SELECT release_id FROM release_active_pointer WHERE object_type='GRAPH'")).scalar()
    bid = current_session().execute(text(
        "SELECT object_ref FROM release_record WHERE release_id = :r"),
        {"r": pointer}).scalar()
    print("active build:", bid)
    out = TopologyService().read_graph(int(bid))
    nodes = out.get("nodes") or []
    print("nodes:", len(nodes), "edges:", len(out.get("edges") or []))
    for n in nodes[:12]:
        print("  node:", {k: n.get(k) for k in ("asset_id", "asset_type", "name", "environment")})


_read()
