"""探针端点（M1-AL-06；07 §2.0/§2.5）。

管理端（管理员，权限码 probe:read/probe:manage）：POST /probes（登记+签发一次性
register_token）、GET /probes（列表）、POST /probes/{id}/revoke（吊销）、
POST /probes/{id}/register-token（重签，EXPIRED→PENDING_REGISTER）。
探针端（探针身份 identity_secret Bearer）：POST /probes/register、/probes/heartbeat、
/probes/reports、/probes/backfill。
Router 只做参数校验与 Service 调用（AGENTS.md 原则 6）；业务全在
core/modules/probe/service.py。错误码：PROBE-1001~1005（contracts/schemas/errors.yaml）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field

from backend.core.modules.probe.bundle import (
    BundleSpec,
    ansible_inventory_example,
    ansible_playbook,
    build_bundle,
    bundle_filename,
)
from backend.core.modules.probe.service import ProbeService
from backend.shared.security.deps import require_permission

router = APIRouter(prefix="/probes", tags=["probe"])


# ---------------------------------------------------------------- 管理端 ----

class ProbeCreateIn(BaseModel):
    """登记待注册探针（07 §2.5；返回一次性 register_token）。"""

    name: str = Field(max_length=128)
    host_ip: str | None = Field(default=None, max_length=64)
    arch: str | None = Field(default=None, max_length=16)
    report_period_s: int = Field(default=60, ge=10, le=3600)
    heartbeat_period_s: int = Field(default=30, ge=10, le=3600)
    token_ttl_s: int | None = Field(default=None, ge=300, le=2592000)
    install_dir: str | None = Field(default=None, max_length=256)
    collect_dir: str | None = Field(default=None, max_length=256)
    collect_items: dict[str, Any] | None = None


@router.post("")
def create_probe(body: ProbeCreateIn, _user: Any = Depends(require_permission("probe:manage"))) -> dict:
    """管理员登记待注册探针，签发一次性 register_token。"""
    return {"data": ProbeService().create_probe(
        body.name, host_ip=body.host_ip, report_period_s=body.report_period_s,
        heartbeat_period_s=body.heartbeat_period_s, token_ttl_s=body.token_ttl_s,
        collect_items=body.collect_items, install_dir=body.install_dir,
        collect_dir=body.collect_dir, arch=body.arch,
    )}


class ProbeConfigIn(BaseModel):
    """修改采集/心跳周期（准实时；下一次心跳下发给探针热更新）。"""

    report_period_s: int | None = Field(default=None, ge=10, le=3600)
    heartbeat_period_s: int | None = Field(default=None, ge=10, le=3600)


@router.patch("/{probe_id}")
def update_probe_config(
    probe_id: int, body: ProbeConfigIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """调整采集/心跳周期；探针在下一个心跳后按新周期采集（无需重装）。"""
    return {"data": ProbeService().update_config(
        probe_id, report_period_s=body.report_period_s,
        heartbeat_period_s=body.heartbeat_period_s, operator=str(user.user_id))}


class ProbeResignIn(BaseModel):
    """重签一次性凭证（可选有效期）。"""

    token_ttl_s: int | None = Field(default=None, ge=300, le=2592000)


@router.post("/{probe_id}/register-token")
def resign_register_token(
    probe_id: int, body: ProbeResignIn | None = None,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """重签一次性凭证（EXPIRED→PENDING_REGISTER，旧凭证作废，04 §10）。"""
    return {"data": ProbeService().resign_token(
        probe_id, operator=str(user.user_id),
        token_ttl_s=body.token_ttl_s if body else None)}


@router.get("")
def list_probes(_user: Any = Depends(require_permission("probe:read"))) -> dict:
    """探针列表（含 last_heartbeat/status/离线指标）。"""
    rows = ProbeService().list_probes()
    return {"data": rows, "page": 1, "page_size": len(rows), "total": len(rows)}


class ProbeRevokeIn(BaseModel):
    """吊销选项：默认按已保存的部署凭据自动卸载服务器上的探针。

    未保存凭据时可在本次请求里一次性提供 SSH 密码/私钥（仅本次使用）。
    """

    uninstall: bool = True
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="root", max_length=64)
    password: str | None = Field(default=None, max_length=512)
    private_key: str | None = Field(default=None, max_length=16384)
    passphrase: str | None = Field(default=None, max_length=512)
    sudo_password: str | None = Field(default=None, max_length=512)
    allow_unknown_host_key: bool = False


@router.post("/{probe_id}/revoke")
def revoke_probe(
    probe_id: int,
    body: ProbeRevokeIn | None = None,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """吊销探针；默认同时通过 SSH 卸载目标机上的探针程序（04 §10）。"""
    options = body.model_dump() if body is not None else {"uninstall": False}
    return {"data": ProbeService().revoke_with_uninstall(
        probe_id, operator=str(user.user_id), **options)}


class ProbeReinstallIn(BaseModel):
    """把当前平台包重装到该探针所在服务器：复用探针记录，装完重启并采集自检。"""

    platform_base_url: str = Field(max_length=512)
    host: str | None = Field(default=None, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="root", max_length=64)
    password: str | None = Field(default=None, max_length=512)
    private_key: str | None = Field(default=None, max_length=16384)
    passphrase: str | None = Field(default=None, max_length=512)
    sudo_password: str | None = Field(default=None, max_length=512)
    allow_unknown_host_key: bool = False
    save_credential: bool = True
    selftest: bool = True
    arch: str | None = Field(default=None, max_length=16)
    environment: str = Field(default="prod", max_length=32)


@router.post("/{probe_id}/reinstall")
def reinstall_probe(
    probe_id: int,
    body: ProbeReinstallIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """一键重装（SSH）：上传当前部署包 → 注册 → 重启 → `--once` 采集自检。"""
    return {"data": ProbeService().reinstall(
        probe_id, operator=str(user.user_id), **body.model_dump())}


# ------------------------------------------------- M4-01 批量部署/升级回滚 ----

class ProbeBatchItemIn(BaseModel):
    """批量登记的一项（字段同单条登记 + arch）。"""

    name: str = Field(max_length=128)
    host_ip: str | None = Field(default=None, max_length=64)
    arch: str | None = Field(default=None, max_length=16)
    report_period_s: int = Field(default=60, ge=10, le=3600)
    heartbeat_period_s: int = Field(default=30, ge=10, le=3600)
    token_ttl_s: int | None = Field(default=None, ge=300, le=2592000)
    install_dir: str | None = Field(default=None, max_length=256)
    collect_dir: str | None = Field(default=None, max_length=256)
    collect_items: dict[str, Any] | None = None


class ProbeBatchInstallIn(BaseModel):
    """批量登记（最多 200 台；逐项独立事务，单项失败不阻断）。"""

    items: list[ProbeBatchItemIn] = Field(min_length=1, max_length=200)


class ProbeUpgradeIn(BaseModel):
    """下发升级/回滚（07 §2.5；两阶段，探针回调结果）。"""

    to_version: str = Field(max_length=64)
    action: str = Field(default="UPGRADE", max_length=16)
    approval_id: int | None = Field(default=None, ge=1)
    artifact_url: str | None = Field(default=None, max_length=512)
    sha256: str | None = Field(default=None, max_length=64)


class ProbeRollbackIn(BaseModel):
    """回滚（to_version 省略时取最近一次成功升级的 from_version）。"""

    to_version: str | None = Field(default=None, max_length=64)
    approval_id: int | None = Field(default=None, ge=1)


class ProbeBatchUpgradeIn(BaseModel):
    """批量升级/回滚（逐探针独立事务，返回失败清单）。"""

    probe_ids: list[int] = Field(min_length=1, max_length=200)
    to_version: str = Field(max_length=64)
    action: str = Field(default="UPGRADE", max_length=16)
    approval_id: int | None = Field(default=None, ge=1)
    artifact_url: str | None = Field(default=None, max_length=512)
    sha256: str | None = Field(default=None, max_length=64)


@router.post("/batch-install")
def batch_install(
    body: ProbeBatchInstallIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """批量登记探针：返回每台 register_token 与安装命令（ARM 实机验收暂缓）。"""
    items = [item.model_dump() for item in body.items]
    return {"data": ProbeService().batch_install(items, operator=str(user.user_id))}


@router.post("/batch-upgrade")
def batch_upgrade(
    body: ProbeBatchUpgradeIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """批量下发升级/回滚（ACTIVE→UPGRADING），逐项返回结果。"""
    return {"data": ProbeService().batch_upgrade(
        body.probe_ids, to_version=body.to_version, action=body.action,
        approval_id=body.approval_id, artifact_url=body.artifact_url,
        sha256=body.sha256, operator=str(user.user_id),
    )}


@router.get("/{probe_id}/upgrades")
def list_probe_upgrades(
    probe_id: int, _user: Any = Depends(require_permission("probe:read")),
) -> dict:
    """升级/回滚历史（新记录在前）。"""
    rows = ProbeService().list_upgrades(probe_id)
    return {"data": rows, "page": 1, "page_size": len(rows), "total": len(rows)}


@router.post("/{probe_id}/upgrade")
def start_probe_upgrade(
    probe_id: int, body: ProbeUpgradeIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """下发升级/回滚：记 PENDING 历史并置 UPGRADING。"""
    return {"data": ProbeService().start_upgrade(
        probe_id, to_version=body.to_version, action=body.action,
        approval_id=body.approval_id, artifact_url=body.artifact_url,
        sha256=body.sha256, operator=str(user.user_id),
    )}


@router.post("/{probe_id}/rollback")
def rollback_probe(
    probe_id: int, body: ProbeRollbackIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """回滚到指定版本；省略 to_version 时取最近成功升级前的版本。"""
    return {"data": ProbeService().rollback_probe(
        probe_id, to_version=body.to_version, approval_id=body.approval_id,
        operator=str(user.user_id),
    )}


# ------------------------------------------- M4-22 部署包 / Ansible / SSH 直装 ----

@router.get("/bundle")
def download_bundle(
    arch: str = "x86_64",
    platform_base_url: str = "",
    environment: str = "prod",
    _user: Any = Depends(require_permission("probe:manage")),
) -> Response:
    """下载单机部署包（tar.gz：二进制 + 安装脚本 + 已填平台地址的 probe.yaml）。"""
    data = build_bundle(BundleSpec(
        arch=arch, platform_base_url=platform_base_url, environment=environment))
    filename = bundle_filename(arch)
    return Response(
        content=data,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/ansible")
def get_ansible_templates(
    arch: str = "x86_64",
    _user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """Ansible 批量安装模板（playbook + inventory 示例），令牌由登记结果一次性填入。"""
    return {"data": {
        "arch": arch,
        "bundle_filename": bundle_filename(arch),
        "playbook_filename": "install-probe.yml",
        "inventory_filename": "inventory.ini",
        "playbook": ansible_playbook(arch),
        "inventory": ansible_inventory_example(arch),
    }}


class SshHostIn(BaseModel):
    """SSH 直装的一台主机（凭据二选一：credential_id 或一次性 password/private_key）。"""

    name: str = Field(max_length=128)
    host: str = Field(max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="root", max_length=64)
    credential_id: int | None = Field(default=None, ge=1)
    password: str | None = Field(default=None, max_length=512)
    private_key: str | None = Field(default=None, max_length=16384)
    passphrase: str | None = Field(default=None, max_length=512)
    sudo_password: str | None = Field(default=None, max_length=512)
    report_period_s: int = Field(default=60, ge=10, le=3600)
    token_ttl_s: int | None = Field(default=None, ge=300, le=2592000)
    save_credential: bool = Field(
        default=True, description="加密保存 SSH 凭据，用于后续一键重装/吊销自动卸载")


class SshInstallIn(BaseModel):
    """SSH 直装请求（紧急通道；最多 100 台，逐台独立返回结果）。"""

    hosts: list[SshHostIn] = Field(min_length=1, max_length=100)
    arch: str = Field(default="x86_64", max_length=16)
    platform_base_url: str = Field(max_length=512)
    environment: str = Field(default="prod", max_length=32)
    allow_unknown_host_key: bool = False
    overwrite_config: bool = True
    timeout_s: int = Field(default=180, ge=30, le=600)


@router.post("/ssh-install")
def ssh_install_probes(
    body: SshInstallIn,
    user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """登记 + SSH 直装（仅 Linux/systemd；凭据不落库、不写日志）。"""
    return {"data": ProbeService().ssh_install(
        [host.model_dump() for host in body.hosts],
        arch=body.arch, platform_base_url=body.platform_base_url,
        environment=body.environment,
        allow_unknown_host_key=body.allow_unknown_host_key,
        overwrite_config=body.overwrite_config,
        timeout_s=body.timeout_s, operator=str(user.user_id),
    )}


# ------------------------------------------- M4-24 探针详情 / 上报明细 / 删除 ----

@router.get("/{probe_id}")
def get_probe_detail(
    probe_id: int, _user: Any = Depends(require_permission("probe:read")),
) -> dict:
    """探针详情：登记信息 + 最近心跳快照（CPU/内存/磁盘/负载）+ 凭证摘要 + 上报统计。"""
    return {"data": ProbeService().get_probe_detail(probe_id)}


@router.get("/{probe_id}/reports")
def list_probe_reports(
    probe_id: int,
    kind: str | None = Query(default=None, max_length=16),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    _user: Any = Depends(require_permission("probe:read")),
) -> dict:
    """上报/补传明细（新记录在前）；kind 可选 METRIC/ALERT/RECOVERY/HEARTBEAT。"""
    data = ProbeService().list_reports(
        probe_id, kind=kind, page=page, page_size=page_size)
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@router.delete("/{probe_id}")
def delete_probe(
    probe_id: int, user: Any = Depends(require_permission("probe:manage")),
) -> dict:
    """删除探针（仅已吊销/凭据过期；连同凭证、上报明细与升级历史清理）。"""
    return {"data": ProbeService().delete_probe(probe_id, operator=str(user.user_id))}


# ---------------------------------------------------------------- 探针端 ----

class ProbeRegisterIn(BaseModel):
    """注册请求（07 §2.5：register_token + host_info）。"""

    register_token: str = Field(max_length=256)
    host_info: dict[str, Any] | None = None


def _probe_bearer(request: Request) -> str:
    """探针身份提取：Bearer identity_secret。"""
    auth = request.headers.get("Authorization") or ""
    return auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""


@router.post("/register")
def probe_register(body: ProbeRegisterIn) -> dict:
    """一次性凭证核验与原子消费 → 下发 identity_secret（PENDING_REGISTER→ACTIVE）。"""
    return {"data": ProbeService().register(
        body.register_token, body.host_info or {},
    )}


class HeartbeatIn(BaseModel):
    """心跳（任务卡口径：probe_id + dropped_count + ts；M4-24 增加 load_summary）。

    0.2.2 起心跳附带 `agent_version`：重装/升级后即使注册步骤失败（沿用原身份），
    平台也能反映服务器上真正运行的版本，而不是停留在上次注册时的版本。
    """

    probe_id: int
    dropped_count: int = Field(default=0, ge=0)
    ts: str | None = Field(default=None, max_length=64)
    seq: int | None = None
    load_summary: dict[str, Any] | None = None
    agent_version: str | None = Field(default=None, max_length=32)


@router.post("/heartbeat")
def probe_heartbeat(
    body: HeartbeatIn,
    request: Request,
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
) -> dict:
    """心跳：身份校验→偏差超限 423 PROBE-1003→迟滞恢复计数。"""
    _ = x_request_id
    return {"data": ProbeService().heartbeat(
        body.probe_id, _probe_bearer(request),
        dropped_count=body.dropped_count, ts=body.ts, seq=body.seq,
        snapshot=body.load_summary, agent_version=body.agent_version,
    )}


class UpgradeCallbackIn(BaseModel):
    """升级/回滚结果回调（探针身份 Bearer；只接受 PENDING 历史行）。"""

    upgrade_id: int = Field(ge=1)
    result: str = Field(max_length=32)
    agent_version: str | None = Field(default=None, max_length=64)
    detail: dict[str, Any] | None = None


@router.post("/{probe_id}/upgrade-callback")
def probe_upgrade_callback(
    probe_id: int, body: UpgradeCallbackIn, request: Request,
) -> dict:
    """探针回调：SUCCEEDED/FAILED_ROLLBACK，UPGRADING→ACTIVE。"""
    return {"data": ProbeService().complete_upgrade(
        probe_id, _probe_bearer(request), upgrade_id=body.upgrade_id,
        result=body.result, agent_version=body.agent_version, detail=body.detail,
    )}


class ReportItemIn(BaseModel):
    """单条上报（07 §2.5：seq + captured_at + kind + payload）。"""

    seq: int
    kind: str = Field(default="HEARTBEAT", max_length=16)
    captured_at: str | None = Field(default=None, max_length=64)
    payload: dict[str, Any] | None = None


class ReportsIn(BaseModel):
    probe_id: int
    items: list[ReportItemIn]


@router.post("/reports")
def probe_reports(body: ReportsIn, request: Request) -> dict:
    """实时上报：(probe_id, seq) 去重；ALERT/RECOVERY 转标准告警（进程内）。"""
    result = ProbeService().submit_reports(
        body.probe_id, _probe_bearer(request),
        [i.model_dump() for i in body.items],
    )
    return {"data": result}


class BackfillIn(ReportsIn):
    batch_no: str | None = Field(default=None, max_length=64)


@router.post("/backfill")
def probe_backfill(body: BackfillIn, request: Request) -> dict:
    """补传：seq 升序校验 + 同 reports 去重；per-item verdict FIRST/DUPLICATE。"""
    result = ProbeService().submit_reports(
        body.probe_id, _probe_bearer(request),
        [i.model_dump() for i in body.items],
        backfill=True, batch_no=body.batch_no,
    )
    return {"data": result}
