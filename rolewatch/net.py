"""All destinations are operator-defined. Never fetch outbound links found in job descriptions."""

import asyncio
import ipaddress
import json
import re
import socket
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from .feeds import MAX_INPUT, InvalidFeed, parse
from .monitor import Observation


class Refused(ValueError):
    pass


def endpoint(raw: str):
    try:
        if (
            not isinstance(raw, str)
            or not raw.isascii()
            or re.search(r"[\x00-\x20\\#\x7f]", raw)
            or len(raw) > 2048
        ):
            raise Refused("invalid_endpoint")
        u = urlsplit(raw)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.port not in (None, 443)
            or u.username is not None
            or u.password is not None
            or "." not in u.hostname
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", v)
                for v in u.hostname.split(".")
            )
        ):
            raise Refused("invalid_endpoint")
        try:
            ipaddress.ip_address(u.hostname)
        except ValueError:
            pass
        else:
            raise Refused("literal_address")
        url = httpx.URL(raw)
        if url.host != u.hostname:
            raise Refused("invalid_endpoint")
        return url
    except (httpx.InvalidURL, ValueError):
        raise Refused("invalid_endpoint") from None


async def resolve(host):
    rv = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(row[4][0] for row in rv))


def vetted(answers):
    if not answers:
        raise Refused("no_address")
    addresses = [ipaddress.ip_address(a) for a in answers]
    if any(
        not a.is_global
        or a.is_multicast
        or a.is_unspecified
        or a.is_reserved
        or a.is_loopback
        or a.is_link_local
        or getattr(a, "ipv4_mapped", None)
        for a in addresses
    ):
        raise Refused("restricted_address")
    return str(addresses[0])


def retry_seconds(value, now=None):
    if not value:
        return 0
    try:
        if value.isdigit():
            secs = int(value)
        else:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                return 0
            secs = int(when.timestamp() - (time.time() if now is None else now)) + 1
        return max(0, min(31536000, secs))
    except (ValueError, OverflowError, TypeError, OSError):
        return 0


def clean_header(s):
    if s and len(s) <= 512 and s.isascii() and all(32 <= ord(c) < 127 for c in s):
        return s
    return None


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    etag: str | None = None
    modified: str | None = None
    retry_after: int = 0


class Network:
    def __init__(self, lookup=resolve, transport=None, timeout=16):
        self.lookup = lookup
        self.transport = transport
        self.timeout = timeout

    async def exchange(self, destination, headers, payload=None):
        url = endpoint(destination)
        async with asyncio.timeout(self.timeout):
            ip = vetted(await self.lookup(url.host))
            # Keep TLS verification and SNI bound to the hostname while connecting to the vetted IP.
            remote = url.copy_with(host=ip)
            fields = {
                "User-Agent": "RoleWatch/1.0",
                "Accept-Encoding": "identity",
                "Host": url.host,
                **headers,
            }
            async with httpx.AsyncClient(
                timeout=9, follow_redirects=False, trust_env=False, transport=self.transport
            ) as client:
                async with client.stream(
                    "POST" if payload is not None else "GET",
                    remote,
                    headers=fields,
                    content=payload,
                    extensions={"sni_hostname": url.host},
                ) as r:
                    chunks = bytearray()
                    if payload is None and r.status_code == 200:
                        if r.headers.get("content-encoding", "identity").lower() != "identity":
                            raise Refused("unexpected_encoding")
                        length = r.headers.get("content-length")
                        if length and (
                            len(length) > 10 or not length.isdigit() or int(length) > MAX_INPUT
                        ):
                            raise Refused("body_limit")
                        async for part in r.aiter_bytes(65536):
                            if len(chunks) + len(part) > MAX_INPUT:
                                raise Refused("body_limit")
                            chunks.extend(part)
                    return Reply(
                        r.status_code,
                        bytes(chunks),
                        clean_header(r.headers.get("etag")),
                        clean_header(r.headers.get("last-modified")),
                        retry_seconds(r.headers.get("retry-after")),
                    )

    async def read(self, source, feed):
        start = time.monotonic()

        def took():
            return int((time.monotonic() - start) * 1000)

        fields = {"Accept": "text/html" if feed.kind == "jsonld" else "application/json"}
        if source["etag"]:
            fields["If-None-Match"] = source["etag"]
        if source["modified"]:
            fields["If-Modified-Since"] = source["modified"]
        status = None
        try:
            reply = await self.exchange(feed.url, fields)
            status = reply.status
            if status not in {200, 304}:
                return Observation(
                    status=status,
                    error="rate_limited" if status == 429 else f"http_{status}",
                    latency=took(),
                    retry_after=reply.retry_after,
                )
            roles = await asyncio.to_thread(parse, feed.kind, reply.body) if status == 200 else None
            return Observation(roles, status, latency=took(), etag=reply.etag, modified=reply.modified)
        except (InvalidFeed, Refused) as exc:
            code = str(exc)
        except (TimeoutError, httpx.TimeoutException):
            code = "timeout"
        except (httpx.HTTPError, OSError):
            code = "connection_error"
        return Observation(status=status, error=code, latency=took())

    async def deliver(self, hook, notice_id, body):
        headers = {"Content-Type": "application/json", "Idempotency-Key": notice_id}
        if hook.token:
            headers["Authorization"] = "Bearer " + hook.token
        return await self.exchange(hook.url, headers, json.dumps(body, ensure_ascii=False).encode())
