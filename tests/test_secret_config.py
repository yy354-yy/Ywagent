"""密钥策略测试（P0-2）：本地 dev 允许默认密钥并告警，非 dev 拒绝 dev 默认密钥。"""
from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from backend.settings import DEV_JWT_SECRET, DEV_MASTER_KEY, Settings


def _settings(**kwargs) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_dev_allows_default_jwt_and_warns_master_default(caplog):
    with caplog.at_level(logging.WARNING, logger="backend.settings"):
        cfg = _settings(env="dev")
    assert cfg.jwt_secret == DEV_JWT_SECRET
    assert cfg.master_key == DEV_MASTER_KEY
    assert any("OPS_MASTER_KEY" in r.message for r in caplog.records)


@pytest.mark.parametrize("env", ["prod", "production", "staging"])
def test_non_dev_rejects_dev_default_jwt(env):
    with pytest.raises(ValidationError) as exc_info:
        _settings(env=env, master_key="test-master-key-not-default-1234567890")
    assert "OPS_JWT_SECRET" in str(exc_info.value)


@pytest.mark.parametrize("env", ["prod", "production", "staging"])
def test_non_dev_rejects_dev_default_master(env):
    with pytest.raises(ValidationError) as exc_info:
        _settings(env=env, jwt_secret="test-jwt-secret-not-default-1234567890")
    assert "OPS_MASTER_KEY" in str(exc_info.value)


@pytest.mark.parametrize("bad_secret", ["", "   ", "\t\n"])
def test_non_dev_rejects_blank_or_whitespace_jwt(bad_secret):
    with pytest.raises(ValidationError) as exc_info:
        _settings(env="prod", jwt_secret=bad_secret,
                  master_key="test-master-key-not-default-1234567890")
    assert "OPS_JWT_SECRET" in str(exc_info.value)


@pytest.mark.parametrize("bad_secret", ["", "   ", "\t\n"])
def test_non_dev_rejects_blank_or_whitespace_master(bad_secret):
    with pytest.raises(ValidationError) as exc_info:
        _settings(env="prod", jwt_secret="test-jwt-secret-not-default-1234567890",
                  master_key=bad_secret)
    assert "OPS_MASTER_KEY" in str(exc_info.value)


def test_non_dev_rejects_whitespace_padded_dev_default():
    with pytest.raises(ValidationError):
        _settings(env="prod", jwt_secret=f"  {DEV_JWT_SECRET}  ",
                  master_key="test-master-key-not-default-1234567890")


def test_non_dev_allows_explicit_secrets():
    cfg = _settings(
        env="prod",
        jwt_secret="test-jwt-secret-not-default-1234567890",
        master_key="test-master-key-not-default-1234567890",
    )
    assert cfg.jwt_secret != DEV_JWT_SECRET
    assert cfg.master_key != DEV_MASTER_KEY


def test_dev_explicit_jwt_and_master_no_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="backend.settings"):
        cfg = _settings(
            env="dev",
            jwt_secret="test-jwt-secret-not-default-1234567890",
            master_key="test-master-key-not-default-1234567890",
        )
    assert cfg.jwt_secret == "test-jwt-secret-not-default-1234567890"
    assert not [r for r in caplog.records if "OPS_MASTER_KEY" in r.message]
