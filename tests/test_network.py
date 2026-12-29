import asyncio
import json

import httpx
import pytest

from rolewatch.feeds import MAX_INPUT
from rolewatch.net import Network, Refused, endpoint, retry_seconds, vetted
from rolewatch.settings import Feed, catalog

ROW = {"title": "Python Dev", "city": "Nanjing", "url": "https://jobs.example.org/apply", "id": 7}
FEED = Feed("one", "Team", "snapshot", "https://careers.example.org/all")
SOURCE = dict(etag='"a"', modified="Wed, 21 Oct 2015 07:28:00 GMT")


async def public(host):
    assert host == "careers.example.org"
    return ["93.184.216.34"]


def read(handler):
    network = Network(lookup=public, transport=httpx.MockTransport(handler))
    return asyncio.run(network.read(SOURCE, FEED))


def test_conditional_headers_verify_host_and_ip():
    def handle(req):
        assert req.headers["host"] == "careers.example.org"
        assert (
            req.url.host == "93.184.216.34" and req.extensions["sni_hostname"] == "careers.example.org"
        )
        assert (
            req.headers["if-none-match"] == '"a"'
            and req.headers["if-modified-since"] == SOURCE["modified"]
        )
        return httpx.Response(200, json={"complete": True, "jobs": [ROW]}, headers={"etag": '"b"'})

    data = read(handle)
    assert data.roles["7"].city == "Nanjing" and data.etag == '"b"'
    assert read(lambda req: httpx.Response(304)).status == 304


def test_no_redirect_bounded_payload_and_provider_backoff():
    attempts = []

    def handle(req):
        attempts.append(req)
        return httpx.Response(302, headers={"location": "https://other.example.org/"})

    assert read(handle).error == "http_302" and len(attempts) == 1
    assert (
        read(lambda req: httpx.Response(200, headers={"content-length": str(MAX_INPUT + 1)})).error
        == "body_limit"
    )
    assert (
        read(lambda req: httpx.Response(200, text=json.dumps({"complete": False}))).error
        == "partial_list"
    )
    result = read(lambda req: httpx.Response(429, headers={"Retry-After": "1800"}))
    assert result.error == "rate_limited" and result.retry_after == 1800
    assert retry_seconds("Thu, 01 Jan 1970 00:00:42 GMT", 0) == 43
    assert retry_seconds("bad") == 0

    def timeout(req):
        raise httpx.ReadTimeout("timeout")

    assert read(timeout).error == "timeout"


@pytest.mark.parametrize(
    "url",
    [
        "http://jobs.example.org",
        "https://localhost/",
        "https://u:p@jobs.example.org",
        "https://example.org:90",
        "https://127.0.0.1/",
        "https://example.org/a#b",
        "https://example.org/\n",
    ],
)
def test_endpoint_restrictions(url):
    with pytest.raises(Refused):
        endpoint(url)


@pytest.mark.parametrize(
    "answer", ["127.1.2.3", "::1", "::ffff:127.0.0.1", "192.168.1.4", "169.254.12.1", "224.0.0.1"]
)
def test_mixed_dns_rejected(answer):
    with pytest.raises(Refused):
        vetted(["93.184.216.34", answer])


def test_parse_operator_config(tmp_path):
    f = tmp_path / "catalog.toml"
    f.write_text(
        '[[feeds]]\ncode = "one"\nlabel="Team"\nkind="snapshot"\nurl="https://jobs.example.org/v1"\n',
        encoding="utf8",
    )
    assert catalog(f)[0]["one"].base_s == 600
    f.write_text(f.read_text("utf8") * 2, encoding="utf8")
    with pytest.raises(ValueError, match="duplicate"):
        catalog(f)
