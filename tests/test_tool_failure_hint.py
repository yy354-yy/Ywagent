"""COMMON-0422 参数校验失败的可读提示（多数据源需显式 datasource_id）。"""
from backend.agent.runtime.graph import _tool_failure
from backend.shared.common.errors import ApiError


def test_common_0422_datasource_id_lists_candidates():
    exc = ApiError("COMMON-0422", details={
        "field": "datasource_id",
        "reason": "required",
        "candidates": [
            {"datasource_id": 1, "name": "yw_mysql55", "database": "yw_demo", "driver": "mysql"},
            {"datasource_id": 2, "name": "金仓yw_demo", "database": "yw_demo", "driver": "kingbase"},
        ],
    })
    text = _tool_failure(exc)
    assert "datasource_id" in text
    assert "yw_mysql55" in text and "金仓yw_demo" in text
    assert '"datasource_id": 2' in text


def test_common_0422_other_fields_returns_details():
    exc = ApiError("COMMON-0422", details={"field": "table", "reason": "required"})
    text = _tool_failure(exc)
    assert "COMMON-0422" in text and "table" in text


def test_other_code_keeps_generic_message():
    exc = ApiError("DS-1001", details={"reason": "x"})
    text = _tool_failure(exc)
    assert "数据查询失败" in text and "DS-1001" not in text
