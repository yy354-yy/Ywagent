"""规则引擎证据取数端口（EvidenceSourcePort Protocol，02 §5.1 EvidenceFetcher）。

引擎层只依赖本 Protocol，不 import backend.core.modules（import-linter 契约）；
进程内适配器在 backend.core.modules.rule_mgmt.adapter（经 Service 公开接口取数，
AGENTS 原则 7），拆服务时换 HTTP，签名不变。

三值语义约定（02 §5.2）：
- 取数成功且有序列 → 正常参与求值；
- 数据缺失 / 查询失败 / 时间跨度不足 / 样本间隔超限 → 由 Evaluator 判 UNKNOWN，
  绝不当 FALSE；
- get_topology_path 返回 None → 拓扑证据缺席（missing_evidence 登记）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class EvidenceSourcePort(Protocol):
    """证据取数端口（指标序列 / 告警 episode / 拓扑路径）。"""

    def get_metric_series(
        self,
        *,
        metric_name: str,
        asset_id: int,
        start: datetime,
        end: datetime,
    ) -> dict | None:
        """查询指标序列（归一口径）；返回 {points: [{ts, value, quality}]}。

        查询失败 / 指标未登记 → 返回 None（Evaluator 置 UNKNOWN，不抛异常）。
        """
        ...

    def get_episode(
        self,
        *,
        alert_type: str,
        asset_id: int | None,
        start: datetime,
        end: datetime,
        severity_min: str | None = None,
    ) -> dict | None:
        """查询窗口内匹配 alert_type 的告警 episode。

        返回 {count, max_severity}；查询失败 → None（UNKNOWN）。
        """
        ...

    def get_topology_path(
        self,
        *,
        asset_id: int,
        relationship: str,
        direction: str,
        max_depth: int,
    ) -> list[dict] | None:
        """查询拓扑路径（GRAPH 依赖）；无活动构建或图谱不可达 → 返回 None。

        返回 [{from_asset, to_asset, relationship, depth}]（可空列表=无路径）。
        """
        ...


def missing_evidence_entry(source: str, reason: str, **extra: Any) -> dict:
    """构造 missing_evidence 登记项（方案 §4.4：数据缺失字段 → 输出 missing_evidence）。"""

    entry: dict[str, Any] = {"source": source, "reason": reason}
    entry.update(extra)
    return entry
