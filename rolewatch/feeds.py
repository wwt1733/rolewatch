"""Strict snapshot adapters. A parsing error invalidates the entire observation."""

import html
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

MAX_ROLES = 1200
MAX_INPUT = 4 * 1024**2
FORMATS = ("greenhouse", "jsonld", "snapshot")


class InvalidFeed(ValueError):
    """A short code safe to expose in source health and audit logs."""


def plain(value, limit=300, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise InvalidFeed("wrong_type")
    text = unicodedata.normalize("NFKC", value.replace("\u200b", ""))
    text = " ".join(text.split())
    if required and not text:
        raise InvalidFeed("missing_field")
    if len(text) > limit or "\x00" in text or any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise InvalidFeed("field_limit")
    return text


def description(value):
    raw = plain(value, 120000)
    if "&lt;" in raw:
        raw = html.unescape(raw)
    if "<" in raw:
        raw = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    return plain(html.unescape(raw), 30000)


def canonical_url(value):
    raw = plain(value, 2048, True)
    try:
        u = urlsplit(raw)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.port not in (443, None)
            or u.username is not None
            or u.password is not None
            or "\\" in raw
            or " " in raw
        ):
            raise InvalidFeed("invalid_url")
        query = urlencode(
            [
                (k, v)
                for k, v in parse_qsl(u.query, keep_blank_values=True)
                if not k.casefold().startswith("utm_")
                and k.casefold() not in {"gclid", "fbclid", "gh_src"}
            ]
        )
        return urlunsplit(("https", u.netloc.lower(), u.path, query, u.fragment))
    except ValueError:
        raise InvalidFeed("invalid_url") from None


@dataclass(frozen=True, slots=True)
class Role:
    ref: str
    title: str
    city: str
    department: str
    contract: str
    url: str
    summary: str
    deadline: str

    def data(self):
        payload = asdict(self)
        payload.pop("ref")
        return payload

    def encoded(self):
        return json.dumps(self.data(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def role(ref, title, city, url, summary="", department="", contract="", deadline=""):
    if type(ref) not in (str, int):
        raise InvalidFeed("invalid_id")
    return Role(
        plain(str(ref), 196, True),
        plain(title, 240, True),
        plain(city),
        plain(department),
        plain(contract, 120),
        canonical_url(url),
        description(summary),
        plain(deadline, 80),
    )


def snapshot(obj):
    if (
        not isinstance(obj, dict)
        or obj.get("complete") is not True
        or not isinstance(obj.get("jobs"), list)
    ):
        raise InvalidFeed("partial_list")
    for row in obj["jobs"]:
        yield role(
            row["id"],
            row["title"],
            row["city"],
            row["url"],
            row.get("summary"),
            row.get("department"),
            row.get("contract"),
            row.get("deadline"),
        )


def greenhouse(obj):
    rows = obj["jobs"]
    if not isinstance(rows, list) or obj["meta"]["total"] != len(rows):
        raise InvalidFeed("partial_list")
    for r in rows:
        departments = sorted({x["name"] for x in (r.get("departments") or [])})
        yield role(
            r["id"],
            r["title"],
            r["location"]["name"],
            r["absolute_url"],
            r.get("content"),
            " / ".join(departments),
        )


def items(value):
    return value if isinstance(value, list) else [value]


def postings(raw):
    doc = BeautifulSoup(raw, "html.parser")
    for script in doc.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        entries = items(json.loads(script.string))
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            rows = items(entry.get("@graph", entry))
            for row in rows:
                if not isinstance(row, dict) or "JobPosting" not in items(row.get("@type")):
                    continue
                identifier = row.get("identifier") or row.get("@id")
                if isinstance(identifier, dict):
                    identifier = identifier.get("value")
                cities = set()
                for loc in items(row.get("jobLocation", [])):
                    address = loc.get("address") or {}
                    place = address.get("addressLocality") or address.get("addressRegion")
                    if place:
                        cities.add(plain(place))
                contract = " / ".join(sorted(items(row.get("employmentType", []))))
                city = " / ".join(sorted(cities)) or row.get("jobLocationType", "")
                url = canonical_url(row.get("url") or row.get("@id"))
                yield role(
                    identifier or url,
                    row["title"],
                    city,
                    url,
                    row.get("description"),
                    row.get("industry", ""),
                    contract,
                    row.get("validThrough"),
                )


def parse(kind: str, body: bytes):
    if len(body) > MAX_INPUT:
        raise InvalidFeed("body_limit")
    try:
        text = body.decode("utf-8-sig")
        if kind == "jsonld":
            source = postings(text)
        elif kind == "snapshot":
            source = snapshot(json.loads(text))
        elif kind == "greenhouse":
            source = greenhouse(json.loads(text))
        else:
            raise InvalidFeed("unsupported_format")
        result = {}
        for row in source:
            if row.ref in result and result[row.ref] != row:
                raise InvalidFeed("conflicting_id")
            result[row.ref] = row
            if len(result) > MAX_ROLES:
                raise InvalidFeed("role_limit")
    except InvalidFeed:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError, OverflowError) as exc:
        raise InvalidFeed("invalid_document") from exc
    if not result:
        raise InvalidFeed("empty_snapshot")
    return result


def tokens(text):
    return [w.casefold() for w in re.split(r"[\s,，|]+", plain(text, 160)) if w]


def matches(rule, payload):
    """Across fields use AND. Within one comma-separated field use OR, with explicit exclusions."""

    def contains(group, field):
        return not group or any(w in field for w in group)

    title = payload["title"].casefold()
    full = " ".join(payload[k].casefold() for k in ("title", "department", "summary", "contract"))
    negative = tokens(rule.get("exclude", ""))
    return (
        contains(tokens(rule["keywords"]), full)
        and contains(tokens(rule["city"]), payload["city"].casefold())
        and not any(w in title for w in negative)
    )
