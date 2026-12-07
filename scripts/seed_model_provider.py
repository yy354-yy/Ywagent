"""seed_model_provider.py：一条命令配置默认模型路由（M0-MG，部署便捷入口）。

两种模型服务配置方式（均不硬编码地址，任选其一或并存——DB 优先）：
  方式一（DB 配置，本脚本）：设置环境变量后执行
      OPS_LLM_BASE_URL=http://llm.internal:8000/v1 \
      OPS_LLM_API_KEY=sk-xxx \
      OPS_LLM_MODEL=qwen2.5-72b-instruct \
      python scripts/seed_model_provider.py
    写入 model_provider / model_config(CHAT) / model_route(priority=100,
    route_key=NULL 平台默认) 各一行；api_key 以 AES-256-GCM 密文落
    model_provider.api_key_cipher，库中无明文。重复执行按 name/UX 幂等更新。

  知识库索引需要 Embedding 路由（否则文档停在 KN-1001）。补一组变量：
      OPS_EMBED_BASE_URL（缺省回落 OPS_LLM_BASE_URL）
      OPS_EMBED_API_KEY（缺省回落 OPS_LLM_API_KEY）
      OPS_EMBED_MODEL=bge-m3
    脚本会再写入 capability=EMBEDDING 的配置与默认路由。

  方式二（环境变量兜底）：不落库，网关 resolve 无 DB 路由时自动回退
      OPS_LLM_BASE_URL / OPS_LLM_API_KEY / OPS_LLM_MODEL
    （backend/settings.py OPS_ 前缀；适合容器部署一条 env 生效）。
    Embedding 的环境变量兜底目前未接入网关，请用本脚本落库。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from backend.core.engines.model_gateway.engine import encrypt_secret  # noqa: E402
from backend.core.engines.model_gateway.models import (  # noqa: E402
    ModelConfig,
    ModelProvider,
    ModelRoute,
)
from backend.settings import get_settings  # noqa: E402
from backend.shared.common.timeutil import utcnow  # noqa: E402
from backend.shared.persistence.base import create_engine_and_sessionmaker  # noqa: E402

PRIORITY_DEFAULT = 100


def _seed_capability(
    session, now, *, provider_name: str, base_url: str, api_key: str | None,
    model_name: str, capability: str,
) -> None:
    """幂等写入 provider/config/route（按 provider name + capability 定位）。"""
    provider = session.execute(
        select(ModelProvider).where(ModelProvider.name == provider_name)
    ).scalar_one_or_none()
    if provider is None:
        provider = ModelProvider(name=provider_name, base_url=base_url.rstrip("/"),
                                 enabled=True, created_at=now, created_by="seed",
                                 updated_at=now, updated_by="seed")
        session.add(provider)
        session.flush()
    provider.base_url = base_url.rstrip("/")
    provider.api_key_cipher = encrypt_secret(api_key) if api_key else None

    config = session.execute(
        select(ModelConfig).where(
            ModelConfig.provider_id == provider.provider_id,
            ModelConfig.capability == capability,
        )
    ).scalar_one_or_none()
    if config is None:
        config = ModelConfig(provider_id=provider.provider_id, model_name=model_name,
                             capability=capability, enabled=True, created_at=now,
                             created_by="seed", updated_at=now, updated_by="seed")
        session.add(config)
        session.flush()
    config.model_name = model_name

    route = session.execute(
        select(ModelRoute).where(
            ModelRoute.capability == capability,
            ModelRoute.route_key.is_(None),
            ModelRoute.config_id == config.config_id,
        )
    ).scalar_one_or_none()
    if route is None:
        session.add(ModelRoute(capability=capability, route_key=None,
                               config_id=config.config_id, priority=PRIORITY_DEFAULT,
                               enabled=True, created_at=now, created_by="seed",
                               updated_at=now, updated_by="seed"))
    session.flush()


def main() -> int:
    settings = get_settings()
    base_url = settings.llm_base_url
    model_name = settings.llm_model
    if not base_url or not model_name:
        print("缺少 OPS_LLM_BASE_URL / OPS_LLM_MODEL 环境变量，无法 seed。"
              "示例：OPS_LLM_BASE_URL=http://llm:8000/v1 OPS_LLM_MODEL=qwen2.5-72b "
              "python scripts/seed_model_provider.py")
        return 2

    _, sessionmaker = create_engine_and_sessionmaker()
    now = utcnow()
    with sessionmaker() as session, session.begin():
        _seed_capability(
            session, now, provider_name="env-seeded", base_url=base_url,
            api_key=settings.llm_api_key, model_name=model_name, capability="CHAT",
        )
        if settings.embed_model:
            embed_base = settings.embed_base_url or base_url
            provider_name = ("env-seeded" if embed_base.rstrip("/") == base_url.rstrip("/")
                             else "env-seeded-embed")
            _seed_capability(
                session, now, provider_name=provider_name, base_url=embed_base,
                api_key=settings.embed_api_key or settings.llm_api_key,
                model_name=settings.embed_model, capability="EMBEDDING",
            )

    print(f"seed 完成：provider=env-seeded base_url={base_url} model={model_name} "
          f"capability=CHAT priority={PRIORITY_DEFAULT} route_key=NULL(平台默认)")
    if settings.embed_model:
        print(f"seed 完成：capability=EMBEDDING model={settings.embed_model} "
              f"base_url={settings.embed_base_url or base_url}")
    else:
        print("提示：未设置 OPS_EMBED_MODEL，知识库索引会停在 KN-1001（等待 Embedding 路由）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
