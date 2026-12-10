"""M4-56 对象标识单测：资产表下线后，告警/指标/风险/图谱共用的稳定 id。

纯函数，不连数据库。
"""

from __future__ import annotations

import pytest

from backend.shared.identity.object_key import object_id


def test_object_id_is_stable_and_positive() -> None:
    a = object_id("host-01", source_type="PROBE")
    b = object_id("host-01", source_type="PROBE")
    assert a == b
    assert 0 < a <= 0x7FFF_FFFF_FFFF_FFFF


def test_object_id_separates_source_type_and_trims() -> None:
    assert object_id(" host-01 ") == object_id("host-01")
    assert object_id("host-01", source_type="PROBE") != object_id(
        "host-01", source_type="ALERT")


def test_object_id_rejects_empty_key() -> None:
    with pytest.raises(ValueError):
        object_id("   ")
