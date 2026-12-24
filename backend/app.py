"""FastAPI 入口（api 进程）：create_app() 工厂。

装配内容：common 中间件（X-Request-ID contextvars / 结构化日志 / orjson 响应）、
bootstrap（01 §5 步骤 1~8，结果入 app.state）、/healthz、/metrics 占位、
api/v1 总路由、错误信封异常处理器（{code, message, details, request_id}）。
"""

from __future__ import annotations

import jwt

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import ORJSONResponse, Response

from backend.bootstrap import BootstrapResult, EngineContainer, build_agent, register_engines, run_bootstrap
from backend.core.api.v1.router import api_v1_router
from backend.shared.common.errors import ApiError, envelope
from backend.shared.common.logging import request_id_var, setup_logging
from backend.shared.common.timeutil import iso_utc

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 中间件
# ---------------------------------------------------------------------------

async def request_id_middleware(request: Request, call_next):
    """X-Request-ID → contextvars（README §4.6）；响应回带请求头。"""
    rid = request.headers.get("X-Request-ID") or "-"
    token = request_id_var.set(rid)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        return response
    finally:
        request_id_var.reset(token)


async def access_log_middleware(request: Request, call_next):
    """访问日志（结构化 JSON，01 §8.1 必含字段）。"""
    logger.info("http %s %s", request.method, request.url.path)
    return await call_next(request)


async def token_sliding_renewal_middleware(request: Request, call_next):
    """访问令牌滑动续期：JWT 剩余 < 阈值时在响应头下发 `X-Access-Token`。

    - 仅对携带 Bearer JWT 的请求生效（匿名 / API Key / emb_ 令牌不涉及）；
    - 续期令牌同 jti（会话与 perm_version 校验逻辑不变），仅顺延 exp；
    - 前端拦截该响应头静默替换本地令牌；续期失败静默跳过。"""
    response = await call_next(request)
    try:
        auth = (request.headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer "):
            return response
        from backend.settings import get_settings as _module_settings

        cfg = _module_settings()
        claims = jwt.decode(auth[len("Bearer "):].strip(), cfg.jwt_secret,
                            algorithms=[cfg.jwt_algorithm], options={"verify_exp": False})
        from backend.core.modules.identity.service import IdentityService

        if IdentityService.should_renew(claims):
            response.headers["X-Access-Token"] = IdentityService.renew_token(claims)
    except Exception:
        pass  # 非 JWT / 心跳令牌等，静默跳过
    return response


# ---------------------------------------------------------------------------
# 异常处理器：统一错误信封（07 §1.3）
# ---------------------------------------------------------------------------

async def api_error_handler(request: Request, exc: ApiError) -> ORJSONResponse:
    return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())


async def unhandled_error_handler(request: Request, exc: Exception) -> ORJSONResponse:
    logger.error("unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return ORJSONResponse(
        status_code=500,
        content=envelope("COMMON-0500"),
    )


# ---------------------------------------------------------------------------
# 工厂
# ---------------------------------------------------------------------------

def create_app(settings: Any | None = None) -> FastAPI:
    """FastAPI 工厂（api 进程唯一入口；worker/beat 走 backend/worker.py、beat.py）。"""
    from backend.settings import Settings, get_settings

    app = FastAPI(
        title="智能运维助手 API",
        version="0.1.0",
        default_response_class=ORJSONResponse,
    )
    cfg = settings or get_settings()
    assert isinstance(cfg, Settings)
    app.state.settings = cfg

    # 中间件（common 纵切）
    app.middleware("http")(request_id_middleware)
    app.middleware("http")(access_log_middleware)
    app.middleware("http")(token_sliding_renewal_middleware)

    # bootstrap（01 §5 步骤 1~8）：3/4 已配置但失败 → FatalBootstrapError → 非零退出
    try:
        result: BootstrapResult = run_bootstrap(cfg)
    except Exception as exc:
        setup_logging(cfg.log_level)
        logger.critical("bootstrap fatal: %s", exc)
        raise SystemExit(1) from exc
    app.state.bootstrap = result

    # 引擎组合根（01 §5 步骤 9 骨架）
    container: EngineContainer = build_agent(register_engines(EngineContainer()))
    app.state.engines = container

    # 服务重启后上一进程遗留的 RUNNING run/node 无执行者：启动即收敛为 FAILED，
    # 前端重连 SSE 会收到 run.interrupted 并停止等待（不删除任何历史/产物数据）。
    try:
        from backend.agent.api.state import get_runtime

        recovered = get_runtime().recover_orphan_runs()
        if recovered.get("runs") or recovered.get("nodes"):
            logger.warning("recovered orphan agent runs on startup: %s", recovered)
    except Exception:  # noqa: BLE001 —— 恢复失败不阻断启动，健康检查仍可发现组件状态
        logger.warning("recover orphan agent runs failed", exc_info=True)

    # ---- /healthz ----
    @app.get("/healthz")
    def healthz() -> dict:
        b: BootstrapResult = app.state.bootstrap
        # 运行期补建默认 CHAT 路由后自愈（启动期探测只在启动时跑一次）
        try:
            from backend.bootstrap.lifecycle import refresh_graph_component, refresh_llm_component
            from backend.settings import get_settings

            refresh_llm_component(b, get_settings())
            refresh_graph_component(b, get_settings())
        except Exception:  # noqa: BLE001 —— 健康检查不允许因刷新失败而报错
            pass
        components = {
            name: {"status": c.status, "detail": c.detail}
            for name, c in sorted(b.components.items())
        }
        return {
            "status": "ok" if not b.degraded else "degraded",
            "degraded": b.degraded,
            "disabled": b.disabled,
            "components": components,
            "ts": iso_utc(),
        }

    # ---- /metrics 占位（Prometheus 文本格式，01 §8.2 全量指标 M1 落地） ----
    @app.get("/metrics")
    def metrics() -> Response:
        b: BootstrapResult = app.state.bootstrap
        lines = [
            "# HELP ops_engine_up engine component reachable (1 ok, 0 degraded or disabled)",
            "# TYPE ops_engine_up gauge",
        ]
        for name in ("db", "redis", "minio", "neo4j", "milvus", "llm"):
            c = b.components.get(name)
            up = 1 if c and c.status == "ok" else 0
            lines.append(f'ops_engine_up{{component="{name}"}} {up}')
        lines.append("# HELP ops_engine_disabled optional component intentionally not configured")
        lines.append("# TYPE ops_engine_disabled gauge")
        for name, c in sorted(b.components.items()):
            lines.append(
                f'ops_engine_disabled{{component="{name}"}} '
                f'{1 if c.status == "disabled" else 0}')
        lines.append("# HELP ops_build_info build info")
        lines.append("# TYPE ops_build_info gauge")
        lines.append('ops_build_info{version="0.1.0"} 1')
        return Response(content="\n".join(lines) + "\n", media_type="text/plain")

    # ---- 路由与异常处理器 ----
    app.include_router(api_v1_router)
    from backend.core.api.v1.openapi_compat import public_router as openapi_public_router

    app.include_router(openapi_public_router)
    from backend.agent.api.runs import agent_router

    app.include_router(agent_router)
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
    return app
