"""Optional signed gateway assertions. Local desktop mode has no login flow."""

import hashlib
import os
import re
from contextvars import ContextVar
from pathlib import Path

import jwt
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .db import Record, new_id, now

principal: ContextVar[dict | None] = ContextVar("workspace_principal", default=None)


def actor():
    user = principal.get()
    return user["sub"] if user else "local_admin"


def verify(token, key):
    issuer = os.getenv("PLATFORM_IDENTITY_ISSUER")
    audience = os.getenv("PLATFORM_IDENTITY_AUDIENCE")
    if not issuer or not audience:
        raise HTTPException(503, "身份提供方尚未配置完整")
    try:
        data = jwt.decode(
            token,
            Path(key).read_bytes(),
            algorithms=["RS256"],
            issuer=issuer,
            audience=audience,
            options={"require": ["exp", "iat", "sub", "tenant"]},
        )
    except (jwt.PyJWTError, ValueError) as exc:
        raise HTTPException(401, "身份断言无效或已过期") from exc
    except OSError as exc:
        raise HTTPException(503, "无法读取身份提供方公钥") from exc
    if any(not isinstance(data[k], str) or not 0 < len(data[k]) <= 200 for k in ("sub", "tenant")):
        raise HTTPException(403, "身份或企业标识无效")
    projects = data.get("projects", [])
    if not isinstance(projects, list) or not all(
        isinstance(p, str) and re.fullmatch("[a-f0-9]{32}", p) for p in projects
    ):
        raise HTTPException(403, "项目授权格式无效")
    return data


async def authenticate(request, call_next):
    key = os.getenv("PLATFORM_IDENTITY_KEY_FILE")
    if not key or request.url.path == "/health":
        return await call_next(request)
    try:
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            raise HTTPException(401, "需要身份提供方登录")
        user = verify(header[7:], key)
        space = request.headers.get("x-workspace", "local")
        if space not in ("local", "personal", "company"):
            raise HTTPException(403, "工作区不在身份授权范围")
        path = request.url.path
        if path == "/workspaces" and request.method != "GET":
            raise HTTPException(403, "工作区由身份提供方分配")
        if space == "company" and user.get("workspace_role") != "admin" and path != "/workspaces":
            allowed = request.method == "GET" and path in {"/skills", "/mcp", "/tools"}
            allowed |= request.method == "GET" and bool(
                re.fullmatch(r"/agents/[a-f0-9]{32}/(skills|tools)", path)
            )
            allowed |= request.method == "POST" and bool(
                re.fullmatch(r"/agents/[a-f0-9]{32}/capabilities/preview", path)
            )
            if not allowed or request.query_params.get("project") not in user.get("projects", []):
                raise HTTPException(403, "此身份没有该项目或操作权限")
        token = principal.set({**user, "space": space})
        try:
            return await call_next(request)
        finally:
            principal.reset(token)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


def managed_workspace(db, root, space):
    user = principal.get()
    personal = space != "company"
    parts = [
        user["iss"],
        user["tenant"],
        "personal" if personal else "company",
        user["sub"] if personal else "",
    ]
    import json

    key = "identity:" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()
    stmt = select(Record.id).filter_by(org=root, kind="workspace", key=key)
    existing = db.scalar(stmt)
    if existing:
        return existing
    db.execute(
        insert(Record)
        .values(
            id=new_id(),
            org=root,
            kind="workspace",
            key=key,
            project="",
            agent="",
            parent="",
            created=now(),
            data={"name": "个人空间" if personal else user["tenant"], "managed": True},
        )
        .on_conflict_do_nothing(index_elements=["org", "kind", "key"])
    )
    return db.scalar(stmt)


def check_scope(owner, visibility=None):
    user = principal.get()
    if not user:
        return
    if user["space"] == "company" and (owner == "personal" or visibility == "personal"):
        raise HTTPException(422, "请在个人空间创建个人资源，或选择公司及项目范围")
    if user["space"] != "company" and (owner == "company" or visibility == "company"):
        raise HTTPException(422, "请切换到公司空间以创建共享资源")


def check_service(url, setting):
    """Managed deployments explicitly enroll the service URLs reachable with tenant credentials."""
    if not principal.get():
        return
    approved = {s.strip().rstrip("/") for s in os.getenv(setting, "").split(",") if s.strip()}
    if str(url).rstrip("/") not in approved:
        raise HTTPException(403, "此服务地址尚未由部署管理员登记")
