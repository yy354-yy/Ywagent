"""对象标识（M4-56）：资产表删除后，告警/指标/图谱仍需要稳定的对象主键。

口径：
- `object_id(external_key, source_type)` 用 sha1 取 63 位正整数，保证同一外部标识
  在任何进程、任何时间都得到同一个 id；
- 不再落库「资产/别名/待绑定」，不再自动发现、不再有人工维护；
- 展示名一律用外部标识（主机名 / IP / 实例名），由上游或数据源提供。

注意：不要用它生成业务单号；只用于 `alert_episode.asset_id`、`metric_sample.asset_id`、
`risk_forecast.asset_id`、`absence_state.asset_id` 与 Neo4j 节点键。
"""

from __future__ import annotations

import hashlib

_MASK = 0x7FFF_FFFF_FFFF_FFFF


def object_id(external_key: str, *, source_type: str = "") -> int:
    key = str(external_key or "").strip()
    if not key:
        raise ValueError("external_key 不能为空")
    raw = f"{source_type.strip().upper()}|{key}".encode("utf-8")
    value = int.from_bytes(hashlib.sha1(raw).digest()[:8], "big") & _MASK
    return value or 1
