"""规则域 ORM 模型（映射 m1_0004_rules；06 §13 规则域）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class RuleBase(DeclarativeBase):
    pass


class RuleSet(RuleBase):
    """rule_set（规则集；release 语义简化 v1.4：版本随 rule_version）。"""

    __tablename__ = "rule_set"

    rule_set_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str | None] = mapped_column(String(256))
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class RuleVersion(RuleBase):
    """rule_version（不可变版本体；04 §6 状态机 M1 子集 DRAFT/PUBLISHED/DISABLED）。"""

    __tablename__ = "rule_version"

    rule_version_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    rule_set_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rule_set.rule_set_id"))
    version: Mapped[int] = mapped_column(Integer)
    code: Mapped[str] = mapped_column(String(64))
    body_json: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    priority: Mapped[int] = mapped_column(Integer, default=100)
    published_at: Mapped[datetime | None] = mapped_column()
    published_by: Mapped[str | None] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class RuleRuleDep(RuleBase):
    """rule_rule_deps（规则间依赖边；DAG 检测数据来源，循环 → RULE-1003）。"""

    __tablename__ = "rule_rule_deps"

    rule_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rule_version.rule_version_id"), primary_key=True)
    depends_on_rule_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rule_version.rule_version_id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AbsenceState(RuleBase):
    """absence_state（M3-06；一行 = 一个缺席期，02 §5.6 四态）。

    UX(rule_version_id, asset_id, absence_episode_seq)：同一缺席期内重复评估 /
    迟到补数不产生新行（幂等键 `rule_version:{id}:asset:{id}:absence:{seq}`）。
    """

    __tablename__ = "absence_state"

    absence_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    rule_version_id: Mapped[int] = mapped_column(BigInteger)
    asset_id: Mapped[int] = mapped_column(BigInteger)
    absence_episode_seq: Mapped[int] = mapped_column(Integer, default=1)
    # SAMPLES_PRESENT / ABSENT / UNKNOWN / LATE_SAMPLE
    state: Mapped[str] = mapped_column(String(16))
    last_sample_at: Mapped[datetime | None] = mapped_column()
    window_start: Mapped[datetime | None] = mapped_column()
    window_end: Mapped[datetime | None] = mapped_column()
    opened_at: Mapped[datetime | None] = mapped_column()
    closed_at: Mapped[datetime | None] = mapped_column()
    detail_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
