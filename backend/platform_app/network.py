"""Destination checks shared by registered HTTP resources and MCP transports."""

import ipaddress
import os
import socket
from contextlib import contextmanager
from threading import BoundedSemaphore

import httpx
from fastapi import HTTPException

_slots = BoundedSemaphore(16)
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
METADATA = tuple(map(ipaddress.ip_address, ("100.100.100.200", "fd00:ec2::254", "168.63.129.16")))


@contextmanager
def network_slot():
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, "外部工具网络连接繁忙")
    try:
        yield
    finally:
        _slots.release()


def pinned_address(host, addresses, *, url=None):
    enrolled = url and url.rstrip("/") in {
        v.strip().rstrip("/") for v in os.getenv("PLATFORM_MCP_URLS", "").split(",")
    }
    targets = []
    for value in addresses:
        addr = ipaddress.ip_address(value)
        addr = getattr(addr, "ipv4_mapped", None) or addr
        if (
            addr in METADATA
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_unspecified
            or (addr.is_reserved and not addr.is_loopback)
            or getattr(addr, "sixtofour", None) is not None
            or getattr(addr, "teredo", None) is not None
        ):
            raise HTTPException(403, "此网络地址不可访问")
        if not addr.is_global:
            private = any(addr in net for net in PRIVATE) or addr.is_loopback
            literal = host == value or host == "localhost" and addr.is_loopback
            ranges = os.getenv("PLATFORM_MCP_CIDRS", "").split(",")
            if not (
                enrolled
                and private
                and (literal or any(addr in ipaddress.ip_network(r.strip()) for r in ranges if r.strip()))
            ):
                raise HTTPException(403, "此内网服务需要管理员显式登记地址")
        targets.append(str(addr))
    if not targets:
        raise HTTPException(502, "服务域名没有可用地址")
    return sorted(targets)[0]


class LimitedStream(httpx.AsyncByteStream):
    def __init__(self, response):
        self.response = response

    async def __aiter__(self):
        size = 0
        async for chunk in self.response.aiter_raw():
            size += len(chunk)
            if size > 2_000_000:
                raise HTTPException(502, "远端响应超过大小限制")
            yield chunk

    async def aclose(self):
        await self.response.aclose()


class PinnedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, url, *, allow_registered_private=False):
        super().__init__(retries=0, limits=httpx.Limits(max_connections=4, max_keepalive_connections=0))
        self.endpoint = httpx.URL(url)
        self.allow_registered_private = allow_registered_private

    async def handle_async_request(self, request):
        import asyncio

        url = request.url
        if url != self.endpoint:
            raise HTTPException(403, "请求目标与登记地址不匹配")
        answers = await asyncio.get_running_loop().getaddrinfo(
            url.host, url.port or (443 if url.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
        addr = pinned_address(
            url.host, [row[4][0] for row in answers], url=str(url) if self.allow_registered_private else None
        )
        headers = request.headers.copy()
        headers["accept-encoding"] = "identity"
        pinned = httpx.Request(
            request.method,
            url.copy_with(host=addr),
            headers=headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        response = await super().handle_async_request(pinned)
        if response.is_redirect or response.headers.get("content-encoding", "identity").lower() != "identity":
            await response.aclose()
            raise HTTPException(502, "远端资源不接受重定向或压缩响应")
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=LimitedStream(response),
            extensions=response.extensions,
        )
