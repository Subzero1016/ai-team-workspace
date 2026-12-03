"""MCP connections are discoverable independently from scoped, revocable grants."""

import asyncio
import hashlib
import json
import ssl
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr
from sqlalchemy import func, select

from .access import audit, decrypt, encrypt, get, member, run_for
from .api import DB, Org, app
from .db import Record, now, put, view
from .identity import check_scope, check_service, principal
from .network import PinnedTransport, network_slot

# Opt-in platform extension. The peer guarantees atomic durable deduplication,
# with the original result returned for the same key and arguments.
REPLAY_CONTRACT = "agent-platform/durable-replay-v1"
RECEIPT_CONTRACT = "agent-platform/receipt-resource-v1"
OPERATION_META = "agent-platform/operation-id"


class ConnectorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    url: HttpUrl
    owner_scope: Literal["personal", "company", "project"] = "personal"
    project: str = ""
    auth_type: Literal["none", "bearer", "api_key"] = "none"
    credential: SecretStr | None = None


class GrantInput(BaseModel):
    agent: str
    project: str = ""
    tool: str
    run: str = ""
    days: int = Field(default=7, ge=1, le=365)
    allow_keyed_replay: bool = False
    max_calls: int = Field(default=0, ge=0, le=100000)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def failure(exc):
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            detail = failure(sub)
            if detail:
                return detail
    if isinstance(exc, HTTPException):
        return exc.detail
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (401, 403):
            return "MCP 认证失败，请更新凭据"
        return f"MCP 服务返回 HTTP {status}"
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "MCP 请求超时，请检查服务响应"
    if isinstance(exc, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(exc):
        return "MCP 证书验证失败"
    if isinstance(exc, httpx.ConnectError):
        return "MCP 连接失败，请检查地址和服务状态"
    return None


class MCPReportedFailure(HTTPException):
    """The peer returned a completed MCP response with isError set."""


async def exchange(
    url,
    tool=None,
    args=None,
    *,
    headers=None,
    details=False,
    expected=None,
    operation_key=None,
    lookup_receipt=False,
    require_keyed_contract=False,
):
    reported_error = False
    try:
        async with asyncio.timeout(12), AsyncExitStack() as stack:
            stack.enter_context(network_slot())
            transport = None
            if url == "demo://text":
                from .demo_mcp import service

                application = service()
                await stack.enter_async_context(application.router.lifespan_context(application))
                transport = httpx.ASGITransport(app=application)
                url = "http://127.0.0.1:8765/mcp"
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=transport or PinnedTransport(url, allow_registered_private=True),
                    follow_redirects=False,
                    timeout=10,
                    trust_env=False,
                    headers=headers,
                )
            )
            reader, writer, _ = await stack.enter_async_context(
                streamable_http_client(url, http_client=client)
            )
            session = await stack.enter_async_context(ClientSession(reader, writer))
            await session.initialize()
            catalog, metadata = {}, {}
            cursor = None
            for _ in range(20):
                page = await session.list_tools(cursor=cursor)
                for entry in page.tools:
                    schema = entry.inputSchema
                    if len(entry.name) > 128 or len(json.dumps(schema)) > 64000:
                        raise HTTPException(422, "MCP 工具定义过大")
                    catalog[entry.name] = schema
                    metadata[entry.name] = {
                        "description": (entry.description or "")[:800],
                        "effect": ("read" if entry.annotations.readOnlyHint else "write")
                        if entry.annotations and entry.annotations.readOnlyHint is not None
                        else "unknown",
                        "risk": "read" if entry.annotations and entry.annotations.readOnlyHint else "high",
                    }
                    if (entry.meta or {}).get(REPLAY_CONTRACT) is True:
                        metadata[entry.name]["durable_replay"] = True
                    if (entry.meta or {}).get(RECEIPT_CONTRACT) is True:
                        metadata[entry.name]["receipt_resource"] = True
                if len(catalog) > 1000:
                    raise HTTPException(422, "MCP 工具目录过大")
                cursor = page.nextCursor
                if not cursor:
                    break
            else:
                raise HTTPException(422, "MCP 工具目录超过分页上限")
            if tool is None:
                return (catalog, metadata) if details else catalog
            if expected and (
                catalog.get(tool) != expected[0]
                or expected[1]
                and metadata.get(tool, {}).get("risk") != expected[1]
            ):
                raise HTTPException(409, "远端工具定义已变化，请重新发现并授权")
            if tool is not None:
                if require_keyed_contract and not metadata.get(tool, {}).get("durable_replay"):
                    raise HTTPException(409, "远端工具未确认幂等回执协议")
                meta = {OPERATION_META: operation_key} if operation_key else None
                if lookup_receipt:
                    from pydantic import AnyUrl

                    if not operation_key or not metadata.get(tool, {}).get("receipt_resource"):
                        raise HTTPException(409, "服务端未声明只读回执查询能力，请人工核实")
                    uri = AnyUrl("receipt://operations/" + operation_key)
                    receipt = await session.read_resource(uri)
                    if len(receipt.contents) != 1 or receipt.contents[0].uri != uri:
                        raise HTTPException(409, "回执资源与请求不匹配")
                    body = json.loads(getattr(receipt.contents[0], "text", ""))
                    if (
                        body.get("operation") != operation_key
                        or body.get("tool") != tool
                        or body.get("args_digest") != digest(args)
                        or body.get("status") != "completed"
                        or not isinstance(body.get("result"), str)
                    ):
                        raise HTTPException(409, "远端回执无法确认，请人工核实")
                    text = body["result"]
                else:
                    answer = await session.call_tool(tool, arguments=args, meta=meta)
                    if answer.isError:
                        reported_error = True
                        raise HTTPException(502, "MCP 工具返回执行错误，请核对参数后重试")
                    text = "\n".join(x.text for x in answer.content if x.type == "text")
                for header in (headers or {}).values():
                    secret = header.removeprefix("Bearer ")
                    if secret:
                        text = text.replace(secret, "[已隐藏]")
                return text[:16000]
    except Exception as exc:
        if reported_error:
            raise MCPReportedFailure(502, "MCP 工具返回执行错误") from None
        raise HTTPException(502, failure(exc) or "MCP 协议或连接失败，请检查服务端和传输方式") from None


def headers_for(conn):
    secret = decrypt(conn.data["secret"]) if conn.data.get("secret") else ""
    if not secret:
        return {}
    return (
        {"X-API-Key": secret}
        if conn.data.get("auth_type") == "api_key"
        else {"Authorization": "Bearer " + secret}
    )


def visible(conn, project):
    if conn.project and conn.project != project:
        return False
    if conn.data.get("owner_scope") == "personal" and project:
        return False
    return True


def connection(db, org, key, project):
    conn = get(db, org, "mcp", key)
    if not visible(conn, project):
        raise HTTPException(404, "连接不在当前范围")
    return conn


def refresh(db, row):
    try:
        headers = headers_for(row)
        catalog, metadata = asyncio.run(exchange(row.data["url"], headers=headers, details=True))
        if headers:
            public = json.dumps([catalog, metadata], ensure_ascii=False)
            if any(value.removeprefix("Bearer ") in public for value in headers.values()):
                raise HTTPException(502, "远端工具定义含服务凭据，已停止发布")
    except HTTPException as error:
        row.data = {**row.data, "health": "error", "last_error": error.detail, "checked": now().isoformat()}
        db.commit()
        raise
    for old in db.scalars(select(Record).filter_by(org=row.org, kind="mcp_grant", parent=row.id)):
        if not old.data.get("signature") and old.data["tool"] in row.data.get("catalog", {}):
            old.data = {**old.data, "signature": signature(row, old.data["tool"])}
    changed = catalog != row.data.get("catalog") or metadata != row.data.get("metadata")
    row.data = {
        **row.data,
        "catalog": catalog,
        "metadata": metadata,
        "version": row.data.get("version", 0) + int(changed),
        "checked": now().isoformat(),
        "health": "ok",
        "last_error": "",
    }
    return view(row)


@app.get("/mcp")
def connections(db: DB, org: Org, project: str = ""):
    return [view(r) for r in records_for(db, org) if visible(r, project)]


def records_for(db, org):
    return db.scalars(select(Record).filter_by(org=org, kind="mcp").order_by(Record.created))


@app.post("/mcp")
def register(value: ConnectorInput, db: DB, org: Org):
    check_scope(value.owner_scope)
    check_service(value.url, "PLATFORM_MCP_URLS")
    url = urlsplit(str(value.url))
    if principal.get() and url.scheme != "https":
        raise HTTPException(422, "共享部署的远程服务须使用 HTTPS")
    if url.username or url.password or url.query or url.fragment:
        raise HTTPException(422, "服务地址应使用无凭据的服务路径")
    if url.scheme != "https" and url.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(422, "远程服务须使用 HTTPS")
    if bool(value.project) != (value.owner_scope == "project"):
        raise HTTPException(422, "请选择正确的连接范围")
    if value.project:
        get(db, org, "project", value.project)
    secret = value.credential.get_secret_value() if value.credential else ""
    if (value.auth_type != "none") != bool(secret) or len(secret) > 8192 or "\n" in secret or "\r" in secret:
        raise HTTPException(422, "请核对认证方式和凭据")
    row = put(
        db,
        org,
        "mcp",
        {
            "name": value.name,
            "url": str(value.url),
            "owner_scope": value.owner_scope,
            "auth_type": value.auth_type,
            "secret": encrypt(secret),
            "has_key": bool(secret),
            "enabled": True,
        },
        project=value.project,
    )
    audit(db, org, "mcp.connect", target=row.id, project=row.project)
    return refresh(db, row)


@app.post("/mcp-demo")
def demo(db: DB, org: Org, project: str = ""):
    if project:
        get(db, org, "project", project)
    row = db.scalar(select(Record).filter_by(kind="mcp", org=org, key="demo:" + project))
    if not row:
        row = put(
            db,
            org,
            "mcp",
            {
                "name": "文字统计示例",
                "url": "demo://text",
                "owner_scope": "project"
                if project
                else ("company" if (principal.get() or {}).get("space") == "company" else "personal"),
                "enabled": True,
            },
            key="demo:" + project,
            project=project,
        )
    return refresh(db, row)


@app.post("/mcp/{key}/discover")
def discover(key: str, db: DB, org: Org, project: str = ""):
    return refresh(db, connection(db, org, key, project))


@app.patch("/mcp/{key}")
def enable(key: str, enabled: bool, db: DB, org: Org, project: str = ""):
    row = connection(db, org, key, project)
    row.data = {**row.data, "enabled": enabled}
    audit(db, org, "mcp.enable" if enabled else "mcp.disable", target=key, project=project)
    return view(row)


@app.get("/mcp-grants")
def grants(db: DB, org: Org, project: str | None = None, agent: str = ""):
    query = select(Record).filter_by(org=org, kind="mcp_grant")
    if project is not None:
        query = query.filter_by(project=project)
    if agent:
        query = query.filter_by(agent=agent)
    key = Record.data["tool"].as_string()
    counts = {
        k: v
        for k, v in db.execute(
            select(key, func.count())
            .where(
                Record.org == org, Record.kind == "audit", Record.data["action"].as_string() == "tool.execute"
            )
            .group_by(key)
        ).all()
    }
    return [{**view(r), "calls": counts.get("mcp." + r.id, 0)} for r in db.scalars(query)]


def signature(conn, tool):
    return digest(
        [conn.data["catalog"][tool], conn.data.get("metadata", {}).get(tool, {}).get("risk", "high")]
    )


@app.post("/mcp/{key}/grants")
def grant(key: str, value: GrantInput, db: DB, org: Org):
    conn = connection(db, org, key, value.project)
    member(db, org, value.project, value.agent)
    if (
        value.tool not in conn.data.get("catalog", {})
        or value.tool in conn.data.get("disabled_tools", [])
        or not conn.data.get("enabled", True)
    ):
        raise HTTPException(422, "该工具未发布或连接已停用")
    if value.allow_keyed_replay and not conn.data.get("metadata", {}).get(value.tool, {}).get(
        "durable_replay"
    ):
        raise HTTPException(422, "该工具未声明持久化幂等回执协议")
    if value.run:
        run = run_for(db, org, value.run)
        if (run.project, run.agent) != (value.project, value.agent):
            raise HTTPException(403, "任务与授权范围不一致")
    get(db, org, "agent", value.agent, lock=True)
    previous = db.scalars(
        select(Record)
        .filter_by(org=org, kind="mcp_grant", project=value.project, agent=value.agent, parent=key)
        .where(Record.data["active"].as_boolean())
    ).all()
    for old in previous:
        if old.data["tool"] == value.tool and old.data.get("run", "") == value.run:
            old.data = {**old.data, "active": False}
            audit(db, org, "mcp.supersede", target=old.id, agent=value.agent, project=value.project)
    row = put(
        db,
        org,
        "mcp_grant",
        {
            "tool": value.tool,
            "run": value.run,
            "active": True,
            "expires": (now() + timedelta(days=value.days)).isoformat(),
            "signature": signature(conn, value.tool),
            "max_calls": value.max_calls,
            "allow_keyed_replay": value.allow_keyed_replay,
            "used": 0,
        },
        agent=value.agent,
        project=value.project,
        parent=key,
    )
    audit(db, org, "mcp.grant", target=row.id, agent=row.agent, project=row.project)
    return view(row)


@app.delete("/mcp-grants/{key}")
def revoke(key: str, db: DB, org: Org):
    row = get(db, org, "mcp_grant", key, lock=True)
    row.data = {**row.data, "active": False}
    audit(db, org, "mcp.revoke", target=row.id, agent=row.agent, project=row.project)
    return view(row)


def usable(row, conn, run):
    d = row.data
    tool = d["tool"]
    return (
        visible(conn, run.project)
        and conn.data.get("enabled", True)
        and conn.data.get("health") != "error"
        and d["active"]
        and d["expires"] > now().isoformat()
        and d.get("run", "") in ("", run.id)
        and tool in conn.data.get("catalog", {})
        and tool not in conn.data.get("disabled_tools", [])
        and (not d.get("signature") or d["signature"] == signature(conn, tool))
        and (
            not d.get("max_calls")
            or d.get("used", 0) < d["max_calls"]
            or run.data.get("reserved_grant") == "mcp." + row.id
        )
    )


def scoped_tools(db, run):
    grants = list(
        db.scalars(
            select(Record)
            .filter_by(org=run.org, kind="mcp_grant", agent=run.agent, project=run.project)
            .where(Record.data["active"].as_boolean())
        )
    )
    if not grants:
        return {}
    services = {
        r.id: r
        for r in db.scalars(
            select(Record).filter_by(org=run.org, kind="mcp").where(Record.id.in_({g.parent for g in grants}))
        )
    }
    return {
        "mcp." + g.id: (conn, g.data["tool"])
        for g in grants
        if (conn := services.get(g.parent)) and usable(g, conn, run)
    }


def authorized(db, run, name, charge=False):
    grant = get(db, run.org, "mcp_grant", name.removeprefix("mcp."), agent=run.agent, project=run.project)
    if charge:
        db.refresh(grant, with_for_update=True)
    conn = get(db, run.org, "mcp", grant.parent)
    if not usable(grant, conn, run):
        raise HTTPException(403, "MCP 授权已失效、Schema 已变更或配额已用尽")
    if charge:
        grant.data = {**grant.data, "used": grant.data.get("used", 0) + 1}
    return conn, grant.data["tool"]


def replay_binding(db, run, name, conn, tool):
    grant = get(db, run.org, "mcp_grant", name.removeprefix("mcp."), agent=run.agent, project=run.project)
    if not grant.data.get("allow_keyed_replay") or not conn.data.get("metadata", {}).get(tool, {}).get(
        "durable_replay"
    ):
        return None
    return digest(
        [
            REPLAY_CONTRACT,
            grant.id,
            conn.id,
            conn.data["url"],
            tool,
            signature(conn, tool),
            conn.data.get("secret", ""),
        ]
    )


@app.patch("/mcp/{key}/tools/{tool}")
def toggle_tool(key: str, tool: str, enabled: bool, db: DB, org: Org, project: str = ""):
    conn = connection(db, org, key, project)
    db.refresh(conn, with_for_update=True)
    if tool not in conn.data.get("catalog", {}):
        raise HTTPException(404, "工具不存在")
    disabled = set(conn.data.get("disabled_tools", []))
    if enabled:
        disabled.discard(tool)
    else:
        disabled.add(tool)
    conn.data = {**conn.data, "disabled_tools": sorted(disabled)}
    audit(
        db, org, "mcp.tool.enable" if enabled else "mcp.tool.disable", target=key, project=project, tool=tool
    )
    return view(conn)


class Credential(BaseModel):
    credential: SecretStr = Field(min_length=1, max_length=8192)


@app.put("/mcp/{key}/credential")
def rotate(key: str, value: Credential, db: DB, org: Org, project: str = ""):
    conn = connection(db, org, key, project)
    secret = value.credential.get_secret_value()
    if conn.data.get("auth_type", "none") == "none" or "\n" in secret or "\r" in secret:
        raise HTTPException(422, "此连接的凭据格式不适用")
    conn.data = {**conn.data, "secret": encrypt(secret), "has_key": True}
    return refresh(db, conn)
