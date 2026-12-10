"""模型能力规格（M4-43）：能力决定的字段契约，前后端唯一来源。

背景：模型配置原先是一个「通用表单」——所有能力都显示 max_tokens /
temperature，OCR 模型没有这些概念，而 OCR 真正需要的 MinerU 解析版本
（vlm / pipeline）、公式与表格开关、默认语言却无处填写。

本模块把「能力 → 字段」收敛为唯一契约：
- 后端 `catalog_service.create_config/update_config` 用它校验入参
  （拒绝未知字段、类型/范围/枚举错误，避免脏参数落库）；
- 前端 `GET /api/v1/model-capability-specs` 用它渲染表单，
  新增能力或字段只改这一处。

存储约定：
- `max_tokens` / `temperature` 是 `model_config` 的历史列，仍是 CHAT 专属；
- 其余能力专属参数统一写入 `model_config.params_json`（JSON 对象，可为空）。

能力：
- CHAT      对话大模型：max_tokens、temperature；
- EMBEDDING 向量模型：无额外参数（维度由模型响应自动识别）；
- RERANK    重排模型：默认 top_n（调用方未指定时使用）；
- OCR       文档识别：解析版本、公式/表格开关、自建服务解析方式
  （识别语言不在这里，由「知识加工」策略的 OCR 步骤决定）；
- OTHER     其他模型（语音、图像、视频等）：仅登记与路由，无额外参数。
"""

from __future__ import annotations

from typing import Any

from backend.shared.common.errors import ApiError

_CAPABILITY_SPECS: tuple[dict[str, Any], ...] = (
    {
        "capability": "CHAT",
        "label": "对话大模型",
        "glyph": "LLM",
        "tagline": "问答、总结、工具调用；对话与智能体默认走这里",
        "columns": ["max_tokens", "temperature"],
        "params": [],
        "hint": "max_tokens 与 temperature 只在调用方未显式传参时生效；"
                "不填则使用平台默认（max_tokens 取 OPS_LLM_MAX_TOKENS_DEFAULT）。",
    },
    {
        "capability": "EMBEDDING",
        "label": "向量模型",
        "glyph": "EMB",
        "tagline": "文档切分后的向量化与语义检索",
        "columns": [],
        "params": [],
        "hint": "向量维度由模型响应自动识别并写入 Milvus 集合，无需手工填写；"
                "集合名在知识库配置中选择，同一知识库内需保持一致。",
    },
    {
        "capability": "RERANK",
        "label": "重排模型",
        "glyph": "RRK",
        "tagline": "召回结果二次排序，提升引用准确率",
        "columns": [],
        "params": [
            {
                "key": "top_n",
                "label": "默认保留条数 top_n",
                "type": "int",
                "min": 1,
                "max": 1000,
                "placeholder": "如 5（留空=由调用方决定）",
                "help": "调用方未显式传 top_n 时使用；知识检索通常取 5~20。",
            },
        ],
        "hint": "填了默认 top_n 后，调用方不传参时会按该值截断；传参仍以调用方为准。",
    },
    {
        "capability": "OCR",
        "label": "文档识别 OCR",
        "glyph": "OCR",
        "tagline": "扫描件 / 图片 / 扫描 PDF 转文本",
        "columns": [],
        "params": [
            {
                "key": "model_version",
                "label": "解析模型版本",
                "type": "enum",
                "options": [
                    {"value": "vlm", "label": "vlm（视觉大模型，精度高）"},
                    {"value": "pipeline", "label": "pipeline（轻量，速度快）"},
                ],
                "default": "vlm",
                "help": "仅 MinerU 官方云 API 生效；自建 /file_parse 与 PaddleOCR 忽略此项。",
            },
            {
                "key": "enable_formula",
                "label": "识别公式",
                "type": "bool",
                "default": True,
                "help": "MinerU 云 API 的 enable_formula。",
            },
            {
                "key": "enable_table",
                "label": "识别表格",
                "type": "bool",
                "default": True,
                "help": "MinerU 云 API 的 enable_table；关闭后表格按纯文本输出。",
            },
            {
                "key": "parse_method",
                "label": "解析方式（自建服务）",
                "type": "enum",
                "options": [
                    {"value": "auto", "label": "auto（自动判断）"},
                    {"value": "ocr", "label": "ocr（强制 OCR）"},
                    {"value": "txt", "label": "txt（仅文本层）"},
                ],
                "default": "auto",
                "help": "仅 MinerU 自建 /file_parse 生效；云 API 与 PaddleOCR 忽略此项。",
            },
        ],
        "hint": "识别精度与速度由「解析模型版本」决定；知识加工策略里还可单独指定语言与"
                "扫描页阈值（min_chars），策略内的值优先。",
    },
    {
        "capability": "OTHER",
        "label": "其他模型",
        "glyph": "···",
        "tagline": "语音、图像、视频等暂无内置调用方的模型",
        "columns": [],
        "params": [],
        "hint": "仅做台账登记与路由占位：平台当前没有消费 OTHER 路由的内置功能，"
                "接第三方时由该集成自行按 route_key 调用。",
    },
)

_BY_CAPABILITY: dict[str, dict[str, Any]] = {
    spec["capability"]: spec for spec in _CAPABILITY_SPECS
}


def specs_payload() -> list[dict[str, Any]]:
    """返回给前端的规格清单（深拷贝，避免调用方修改模块内常量）。"""
    payload: list[dict[str, Any]] = []
    for spec in _CAPABILITY_SPECS:
        payload.append({
            "capability": spec["capability"],
            "label": spec["label"],
            "glyph": spec["glyph"],
            "tagline": spec["tagline"],
            "columns": list(spec["columns"]),
            "params": [dict(field) for field in spec["params"]],
            "hint": spec["hint"],
        })
    return payload


def spec_for(capability: str) -> dict[str, Any] | None:
    return _BY_CAPABILITY.get(str(capability or "").upper())


def allowed_param_keys(capability: str) -> list[str]:
    spec = spec_for(capability)
    return [field["key"] for field in (spec or {}).get("params", [])]


def _invalid(key: str, reason: str, **extra: Any) -> ApiError:
    return ApiError("COMMON-0422", details={
        "field": f"params.{key}", "reason": reason, **extra})


def _check_field(field: dict[str, Any], value: Any) -> Any:
    key = str(field["key"])
    kind = str(field["type"])
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise _invalid(key, "expected_integer")
        low, high = field.get("min"), field.get("max")
        if low is not None and value < int(low):
            raise _invalid(key, "out_of_range", min=low, max=high)
        if high is not None and value > int(high):
            raise _invalid(key, "out_of_range", min=low, max=high)
        return value
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _invalid(key, "expected_number")
        low, high = field.get("min"), field.get("max")
        number = float(value)
        if low is not None and number < float(low):
            raise _invalid(key, "out_of_range", min=low, max=high)
        if high is not None and number > float(high):
            raise _invalid(key, "out_of_range", min=low, max=high)
        return number
    if kind == "bool":
        if not isinstance(value, bool):
            raise _invalid(key, "expected_boolean")
        return value
    if kind == "enum":
        allowed = [option["value"] for option in field.get("options", [])]
        if value not in allowed:
            raise _invalid(key, "unsupported_value", allowed=allowed)
        return value
    # string
    if not isinstance(value, str):
        raise _invalid(key, "expected_string")
    text = value.strip()
    limit = int(field.get("max_length") or 64)
    if len(text) > limit:
        raise _invalid(key, "too_long", max_length=limit)
    return text


def validate_params(capability: str, params: Any) -> dict[str, Any]:
    """按能力校验并归一化 params（None/空对象返回空 dict）。

    未知字段直接报错，而不是静默丢弃——避免前端拼错 key 后「看起来保存成功、
    实际没生效」。
    """
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise ApiError("COMMON-0422", details={
            "field": "params", "reason": "expected_object"})
    spec = spec_for(capability)
    fields = {str(field["key"]): field for field in (spec or {}).get("params", [])}
    unknown = sorted(set(map(str, params)) - set(fields))
    if unknown:
        raise ApiError("COMMON-0422", details={
            "field": "params", "reason": "unsupported_param",
            "unknown": unknown, "allowed": sorted(fields)})
    cleaned: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        cleaned[str(key)] = _check_field(fields[str(key)], value)
    return cleaned
