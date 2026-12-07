"""ULID / biz_no 格式测试（README §4.2）。"""

import pytest

from backend.shared.common.ids import (
    BIZ_NO_PREFIXES,
    format_biz_no,
    is_valid_public_id,
    new_public_id,
    parse_biz_no,
)
from backend.shared.common.timeutil import utc_date_str


def test_ulid_format():
    ulid = new_public_id()
    assert len(ulid) == 26
    assert is_valid_public_id(ulid)
    assert is_valid_public_id("01ARZ3NDEKTSV4RRFFQ69G5FAV")


def test_ulid_monotonic_prefix():
    a, b = new_public_id(), new_public_id()
    assert a <= b  # 时间戳前缀时序友好


def test_biz_no_format():
    no = format_biz_no("INC", "20261130", 143)
    assert no == "INC-20261130-000143"
    prefix, date_str, seq = parse_biz_no(no)
    assert (prefix, date_str, seq) == ("INC", "20261130", 143)


def test_biz_no_rejects_unregistered_prefix():
    with pytest.raises(ValueError):
        format_biz_no("XXX", "20261130", 1)


def test_registered_prefixes():
    assert "INC" in BIZ_NO_PREFIXES and "TCK" in BIZ_NO_PREFIXES
    assert utc_date_str().isdigit()
