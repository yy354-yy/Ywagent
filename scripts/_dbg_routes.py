# -*- coding: utf-8 -*-
from sqlalchemy import create_engine, text
import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401

eng = create_engine("kingbase+psycopg2://ywops:ywops-kingbase-2026@192.168.27.129:54321/yw_agent")
with eng.connect() as c:
    rows = c.execute(text(
        "SELECT route_id, route_key, enabled, capability, config_id "
        "FROM public.model_route WHERE route_id IN (1012, 935, 933) ORDER BY route_id")).all()
    for r in rows:
        print("route:", r)
        cfg = c.execute(text(
            "SELECT config_id, model_name, capability, enabled, provider_id "
            "FROM public.model_config WHERE config_id = :c"), {"c": r[4]}).mappings().first()
        print("  config:", dict(cfg) if cfg else None)
        if cfg:
            p = c.execute(text(
                "SELECT provider_id, name, enabled FROM public.model_provider "
                "WHERE provider_id = :p"), {"p": cfg["provider_id"]}).mappings().first()
            print("  provider:", dict(p) if p else None)
