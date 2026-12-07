"""topology 域 ORM 模型（graph_build；映射 m1_0008_asset_release，06 §9.4、04 §7）。

status 只记构建生命周期（BUILDING/VALIDATING/READY/FAILED/ABORTED/PURGING/PURGED）；
ACTIVE/SUPERSEDED 是 release_active_pointer 的投影，不落本列（P1-11）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Integer, JSON, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class TopologyBase(DeclarativeBase):
    pass


class GraphBuild(TopologyBase):
    """graph_build（06 §9.4，04 §7 状态机）。"""

    __tablename__ = "graph_build"

    build_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    biz_no: Mapped[str | None] = mapped_column(String(32), unique=True)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    status: Mapped[str] = mapped_column(String(16), default="BUILDING")
    node_count: Mapped[int] = mapped_column(Integer, default=0)
    edge_count: Mapped[int] = mapped_column(Integer, default=0)
    validate_report_json: Mapped[dict | None] = mapped_column(JSON)
    orphan_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    source_snapshot_id: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime | None] = mapped_column()
    superseded_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class GraphRelationSource(TopologyBase):
    """graph_relation_source（M4-21）：库表/接口 → 图谱关系的可复用映射。

    config_json：取数配置（TABLE: table/sql_text/limit；HTTP: url/row_path）；
    mapping_json：字段映射（from_field/to_field/type|type_field/asset_type 等）。
    只存配置，不存业务数据行。
    """

    __tablename__ = "graph_relation_source"

    relation_source_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    datasource_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16))
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    mapping_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class GraphConnection(TopologyBase):
    """graph_connection（M4-14）：Neo4j 连接配置；密码只在 credential 表。"""

    __tablename__ = "graph_connection"

    connection_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    uri: Mapped[str] = mapped_column(String(256))
    username: Mapped[str] = mapped_column(String(128))
    credential_ref: Mapped[str] = mapped_column(String(128))
    database: Mapped[str | None] = mapped_column(String(64))
    default_build_id: Mapped[int | None] = mapped_column(BigInteger)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    last_test_at: Mapped[datetime | None] = mapped_column()
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_test_error: Mapped[str | None] = mapped_column(String(512))
    last_test_latency_ms: Mapped[int | None] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
