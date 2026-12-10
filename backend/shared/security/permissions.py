"""权限码目录（backend/shared/security/permissions.py；03 §20）。

约定（03 §20）：新增权限码必须随代码评审登记进本文件；
FastAPI 依赖 `require_permission(code)` 按本目录校验；
菜单显隐按权限码判断，服务端操作权限独立校验。

展示层约定（2026-12-04）：每个权限码除 `value/name/stage` 外，还登记 `group`
（中文功能模块）与 `description`（能做什么），供「角色与权限」页面按模块分组、
用中文说明配置；`group` 必须出现在 `PERMISSION_GROUPS` 中（模块顺序即展示顺序）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PermissionCode:
    """权限码登记项（登记进 sys_role_permission 的 code 取 value）。"""

    value: str          # 权限码，格式 <域>:<资源>[:<动作>]
    name: str           # 展示名（中文）
    stage: str          # 落地里程碑
    group: str = "其他"  # 所属中文功能模块（PERMISSION_GROUPS 中的一项）
    description: str = ""  # 面向使用者的说明：勾选后能做什么


# 模块顺序 = 配置页展示顺序（按产品导航从账号到智能体工具）
PERMISSION_GROUPS: tuple[str, ...] = (
    "用户与组织",
    "角色与授权",
    "审计日志",
    "数据源与接入",
    "指标与报表",
    "风险预测",
    "图谱",
    "规则与诊断",
    "事件与处置",
    "知识库",
    "探针与发布",
    "智能体",
    "任务与投递",
    "容器发布",
    "模型与开放接口",
    "智能体工具",
)


# ── 平台功能权限（功能面；数据/工具/智能体授权走 resource_grant，03 §20）──
PLATFORM: tuple[PermissionCode, ...] = (
    PermissionCode("identity:manage", "用户与组织管理", "M0", "用户与组织",
                   "新增与维护账号、组织架构和成员归属"),
    PermissionCode("authorization:manage", "角色与授权管理", "M0", "角色与授权",
                   "新建角色、分配权限、给用户绑定角色"),
    PermissionCode("audit:read", "审计查询", "M0", "审计日志",
                   "查询操作日志、登录记录与权限变更"),
    PermissionCode("datasource:manage", "数据源管理", "M1", "数据源与接入",
                   "数据源管理总入口（含查询与维护）"),
    PermissionCode("datasource:read", "数据源查询", "M1", "数据源与接入",
                   "查看数据源列表与连接配置"),
    PermissionCode("datasource:write", "数据源维护（增删改/测试连接）", "M1", "数据源与接入",
                   "新建、修改、删除数据源，发起连接测试"),
    PermissionCode("datasource:preview", "数据源查询预览", "M2", "数据源与接入",
                   "抽样查看数据源返回内容（自动脱敏）"),
    PermissionCode("credential:manage", "密钥库凭据写入与元信息查询", "M1", "数据源与接入",
                   "写入密钥库凭据、查看凭据元信息（不含明文）"),
    PermissionCode("ingest:read", "上游接入查询", "M1", "数据源与接入",
                   "查看上游推送来源、Token 掩码与最近接收情况"),
    PermissionCode("ingest:manage", "上游接入管理", "M1", "数据源与接入",
                   "新建/停用/删除上游来源，轮换接入 Token"),
    PermissionCode("metric:read", "指标查询", "M1", "指标与报表",
                   "查询指标定义与采样数据"),
    PermissionCode("report:read", "报表查询（六项口径）", "M3", "指标与报表",
                   "查看六项运行报表"),
    PermissionCode("risk:read", "风险预测查询（指标配置/预测结果）", "M4", "风险预测",
                   "查看风险指标配置与预测结果"),
    PermissionCode("risk:manage", "风险预测管理（配置/立即预测/回判）", "M4", "风险预测",
                   "配置指标、发起预测、提交回判"),
    PermissionCode("topology:read", "图谱查询（活动版本/统计）", "M1", "图谱",
                   "查看活动图谱与节点关系统计"),
    PermissionCode("topology:build", "图谱构建任务管理", "M3", "图谱",
                   "创建并管理图谱构建批次"),
    PermissionCode("topology:publish", "图谱导入与发布", "M1", "图谱",
                   "导入图谱并发布为活动版本"),
    PermissionCode("rule:read", "规则查询", "M1", "规则与诊断",
                   "查看规则版本与详情"),
    PermissionCode("rule:manage", "规则管理", "M3", "规则与诊断",
                   "新建、编辑、删除规则（含可视化构建）"),
    PermissionCode("rule:draft", "规则草稿保存与导入", "M1", "规则与诊断",
                   "保存草稿、导入规则 DSL"),
    PermissionCode("rule:publish", "规则发布与停用", "M1", "规则与诊断",
                   "发布或停用规则版本"),
    PermissionCode("rule:replay", "规则回放", "M3", "规则与诊断",
                   "用历史事件回放验证规则"),
    PermissionCode("diagnosis:read", "诊断分析查询（列表/详情/证据/事实卡）", "M1", "规则与诊断",
                   "查看诊断列表、证据与事实卡"),
    PermissionCode("diagnosis:erev", "诊断结论修订", "M3", "规则与诊断",
                   "修订诊断结论与证据说明"),
    PermissionCode("incident:read", "事件查询", "M1", "事件与处置",
                   "查看事件列表与详情"),
    PermissionCode("incident:review", "事件复核", "M1", "事件与处置",
                   "确认或驳回事件、标记误报"),
    PermissionCode("incident:manage", "事件处置（确认/关闭）", "M1", "事件与处置",
                   "合并、拆分子事件、关闭事件"),
    PermissionCode("ticket:manage", "工单管理", "M1", "事件与处置",
                   "工单管理总入口"),
    PermissionCode("ticket:read", "工单查询（列表/详情）", "M1", "事件与处置",
                   "查看工单列表与详情"),
    PermissionCode("ticket:write", "工单流转与追加证据", "M1", "事件与处置",
                   "改派、流转工单、追加证据"),
    PermissionCode("ticket:close", "工单关闭", "M1", "事件与处置",
                   "关闭并归档工单"),
    PermissionCode("notify:read", "通知渠道查询", "M4", "事件与处置",
                   "查看通知渠道与最近投递"),
    PermissionCode("notify:manage", "通知渠道管理", "M4", "事件与处置",
                   "新建/修改通知渠道（Webhook）"),
    PermissionCode("knowledge:read", "知识检索（三通道检索入口）", "M2", "知识库",
                   "使用知识检索与检索测试"),
    PermissionCode("knowledge:manage", "知识库管理", "M2", "知识库",
                   "上传文档、维护知识库与知识加工策略"),
    PermissionCode("probe:read", "探针查询（列表/详情）", "M1", "探针与发布",
                   "查看探针状态、版本与采集情况"),
    PermissionCode("probe:manage", "探针管理", "M1", "探针与发布",
                   "批量安装、升级、回滚探针"),
    PermissionCode("release:manage", "发布管理", "M4", "探针与发布",
                   "管理发布批次与灰度放量"),
    PermissionCode("assistant:manage", "智能体配置管理", "M2", "智能体",
                   "编辑智能体配置、发布与回滚"),
    PermissionCode("agent:chat", "智能体会话（发起消息/订阅事件/取消运行/选择候选）", "M2", "智能体",
                   "与智能体对话、取消运行、选择候选答案"),
    PermissionCode("job:read", "任务中心查询", "M0", "任务与投递",
                   "查看任务队列与执行记录"),
    PermissionCode("job:retry", "任务重试", "M0", "任务与投递",
                   "重试失败任务"),
    PermissionCode("job:cancel", "任务取消", "M0", "任务与投递",
                   "取消排队或运行中的任务"),
    PermissionCode("job:reconcile", "任务人工对账", "M0", "任务与投递",
                   "人工核对任务状态与外部结果"),
    PermissionCode("job:delete", "任务删除", "M0", "任务与投递",
                   "删除终态或挂起任务记录（RUNNING/UNKNOWN 不可删）"),
    PermissionCode("outbox:read", "投递列表查询", "M0", "任务与投递",
                   "查看事件与工单的投递记录"),
    PermissionCode("outbox:reconcile", "投递人工对账", "M0", "任务与投递",
                   "人工补投、核对投递状态"),
    PermissionCode("container:read", "容器发布查询（项目/版本/环境/模板/发布）", "M4", "容器发布",
                   "查看项目、版本、环境与发布记录"),
    PermissionCode("container:manage", "容器发布管理（登记/审批/部署/回滚）", "M4", "容器发布",
                   "登记镜像、审批、部署与回滚"),
    PermissionCode("model:read", "模型配额与用量查询", "M4", "模型与开放接口",
                   "查看模型配额与调用用量"),
    PermissionCode("model:manage", "模型配额与高级路由管理", "M4", "模型与开放接口",
                   "维护供应商、模型、路由与配额"),
    PermissionCode("openapi:manage", "开放 API 密钥与内嵌令牌管理", "M4", "模型与开放接口",
                   "创建开放 API 密钥与内嵌令牌"),
    PermissionCode("openapi:invoke", "开放 API 调用与内嵌令牌签发", "M4", "模型与开放接口",
                   "调用开放 API、签发内嵌令牌"),
)


# ── 工具权限（agent 工具调用，ToolExecutor 鉴权；run_token → AuthContext 校验，02 §3）──
TOOL: tuple[PermissionCode, ...] = (
    PermissionCode("tool:incident:read", "工具：事件查询", "M2", "智能体工具",
                   "允许智能体调用事件查询工具"),
    PermissionCode("tool:evidence:read", "工具：证据查询", "M2", "智能体工具",
                   "允许智能体调用证据查询工具"),
    PermissionCode("tool:ticket:read", "工具：工单查询", "M2", "智能体工具",
                   "允许智能体调用工单查询工具"),
    PermissionCode("tool:metric:read", "工具：指标查询", "M2", "智能体工具",
                   "允许智能体调用指标查询工具"),
    PermissionCode("tool:graph:query", "工具：图谱模板查询", "M3", "智能体工具",
                   "允许智能体调用图谱模板查询工具"),
    PermissionCode("tool:knowledge:read", "工具：知识检索", "M2", "智能体工具",
                   "允许智能体调用知识检索工具"),
    PermissionCode("tool:rule:read", "工具：规则查询", "M3", "智能体工具",
                   "允许智能体调用规则查询工具"),
    PermissionCode("tool:datasource:query", "工具：数据源只读模板执行", "M2", "智能体工具",
                   "允许智能体执行登记过的只读 SQL 模板"),
)

ALL_PERMISSIONS: tuple[PermissionCode, ...] = PLATFORM + TOOL

BY_VALUE: dict[str, PermissionCode] = {p.value: p for p in ALL_PERMISSIONS}

_GROUP_ORDER: dict[str, int] = {name: i for i, name in enumerate(PERMISSION_GROUPS)}


def exists(code: str) -> bool:
    """权限码是否已登记（登记校验入口）。"""
    return code in BY_VALUE


def catalog_rows() -> list[dict[str, Any]]:
    """权限目录投影（REST/菜单共用）：中文模块、排序、说明、类型。

    `group_order` 让前端无需硬编码模块顺序；返回顺序即登记顺序。
    """
    rows: list[dict[str, Any]] = []
    for p in ALL_PERMISSIONS:
        rows.append({
            "code": p.value,
            "name": p.name,
            "description": p.description,
            "group": p.group,
            "group_order": _GROUP_ORDER.get(p.group, len(PERMISSION_GROUPS)),
            "stage": p.stage,
            "kind": "TOOL" if p.value.startswith("tool:") else "PLATFORM",
        })
    return rows
