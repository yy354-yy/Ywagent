"""Neo4j 连接管理端点（M4-14；07 §2.0 配置管理）。

- GET    /graph-connections                 连接列表（默认在前）
- POST   /graph-connections                 新建（password 或 credential_ref）
- GET    /graph-connections/{id}            详情
- PUT    /graph-connections/{id}            更新（CAS）
- POST   /graph-connections/{id}/activate   设为运行期默认
- DELETE /graph-connections/{id}            删除（默认连接拒绝）
- POST   /graph-connections/test            存前试连（不落库）
- POST   /graph-connections/{id}/test       测试已保存连接
权限码：topology:publish（连接配置属于图谱发布管理面）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/graph-connections", tags=["graph-connection"])


def _svc():
    from backend.core.modules.topology.connection import GraphConnectionService

    return GraphConnectionService()


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    uri: str = Field(min_length=1, max_length=256)
    username: str = Field(default="neo4j", max_length=128)
    password: str | None = Field(default=None, max_length=512)
    credential_ref: str | None = Field(default=None, max_length=128)
    database: str | None = Field(default=None, max_length=64)
    default_build_id: int | None = None
    make_default: bool = False


class ConnectionPatch(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    uri: str | None = Field(default=None, max_length=256)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=512)
    credential_ref: str | None = Field(default=None, max_length=128)
    database: str | None = Field(default=None, max_length=64)
    default_build_id: int | None = None
    status: str | None = Field(default=None, max_length=16)
    expected_revision: int = Field(ge=1)


class TestIn(BaseModel):
    uri: str = Field(min_length=1, max_length=256)
    username: str = Field(default="neo4j", max_length=128)
    password: str | None = Field(default=None, max_length=512)
    credential_ref: str | None = Field(default=None, max_length=128)
    database: str | None = Field(default=None, max_length=64)


def _operator(user: AuthContext) -> str:
    return user.username or "api"


@router.get("")
def list_connections(
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().list_connections()}


@router.post("")
def create_connection(
    body: ConnectionIn,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().create_connection(
        name=body.name, uri=body.uri, username=body.username,
        password=body.password, credential_ref=body.credential_ref,
        database=body.database, default_build_id=body.default_build_id,
        make_default=body.make_default, operator=_operator(user))}


@router.post("/test")
def test_connection_params(
    body: TestIn,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().test_params(
        uri=body.uri, username=body.username, password=body.password,
        credential_ref=body.credential_ref, database=body.database)}


@router.get("/{connection_id}")
def get_connection(
    connection_id: int,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().get_connection(connection_id)}


@router.put("/{connection_id}")
def update_connection(
    connection_id: int,
    body: ConnectionPatch,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    values: dict[str, Any] = body.model_dump(exclude_unset=True)
    expected = int(values.pop("expected_revision"))
    return {"data": _svc().update_connection(
        connection_id, values, expected_revision=expected,
        operator=_operator(user))}


@router.post("/{connection_id}/activate")
def activate_connection(
    connection_id: int,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().activate_connection(
        connection_id, operator=_operator(user))}


@router.post("/{connection_id}/test")
def test_saved_connection(
    connection_id: int,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().test_connection(
        connection_id, operator=_operator(user))}


@router.delete("/{connection_id}")
def delete_connection(
    connection_id: int,
    user: AuthContext = Depends(require_permission("topology:publish")),
) -> dict:
    return {"data": _svc().delete_connection(
        connection_id, operator=_operator(user))}
