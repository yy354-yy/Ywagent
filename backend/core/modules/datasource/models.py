"""数据源域 ORM 模型（映射 m1_0003_metric_ds 的 datasource 表；任务卡 DS-01）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class DatasourceBase(DeclarativeBase):
    pass


class Datasource(DatasourceBase):
    """datasource（type TABLE/HTTP；TABLE 连接器 M1-DS-02 落地）。"""

    __tablename__ = "datasource"

    datasource_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    type: Mapped[str] = mapped_column(String(16))                 # TABLE/HTTP
    params_json: Mapped[dict] = mapped_column(JSON)
    credential_ref: Mapped[int | None] = mapped_column(BigInteger)  # 逻辑引用 credential
    egress_purpose: Mapped[str] = mapped_column(String(64), default="DATASOURCE")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    last_test_at: Mapped[datetime | None] = mapped_column()
    last_test_result: Mapped[str | None] = mapped_column(String(16))  # OK/FAILED
    sync_cursor_json: Mapped[dict | None] = mapped_column(JSON)   # 采集水位 + 降频登记
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class DatasourceSyncState(DatasourceBase):
    """datasource_sync_state（06 §2.1，M3-01）：每个同步流的复合游标水位。

    UX(datasource_id, stream_key)；成功拉取并确认后在同一事务推进 cursor_json，
    失败保留水位。`cursor_json` 结构：
    `{"cursor": {字段: 值}, "digest": "<全量对比摘要>", "last_row_count": n}`。
    """

    __tablename__ = "datasource_sync_state"

    sync_state_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    datasource_id: Mapped[int] = mapped_column(BigInteger)
    stream_key: Mapped[str] = mapped_column(String(64))
    cursor_json: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    last_success_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class SqlQueryTemplate(DatasourceBase):
    """sql_query_template（06 §12.15）：只读参数化查询模板，供智能体工具使用。"""

    __tablename__ = "sql_query_template"

    template_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    datasource_id: Mapped[int] = mapped_column(BigInteger)
    sql_text: Mapped[str] = mapped_column(Text)
    params_schema_json: Mapped[dict] = mapped_column(JSON, default=dict)
    max_rows: Mapped[int] = mapped_column(Integer, default=200)
    timeout_s: Mapped[int] = mapped_column(Integer, default=10)
    mask_columns_json: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
