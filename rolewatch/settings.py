import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .feeds import FORMATS, plain
from .net import endpoint


@dataclass(frozen=True)
class Feed:
    code: str
    label: str
    kind: str
    url: str = field(repr=False)
    base_s: int = 600
    ceiling_s: int = 7200

    def __post_init__(self):
        endpoint(self.url)
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", self.code)
            or self.code == "demo"
            or self.kind not in FORMATS
            or not plain(self.label, 70, True)
            or not 60 <= self.base_s <= self.ceiling_s <= 86400
        ):
            raise ValueError("invalid feed settings")


@dataclass(frozen=True)
class Hook:
    code: str
    tenant: str
    url: str = field(repr=False)
    token: str = field(default="", repr=False)

    def __post_init__(self):
        endpoint(self.url)
        if (
            not re.fullmatch(r"[a-z0-9_-]{1,48}", self.code)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", self.tenant)
            or not self.token.isascii()
            or any(ord(c) < 33 or ord(c) > 126 for c in self.token)
        ):
            raise ValueError("invalid hook settings")


def catalog(path):
    if not path:
        return {}, {}
    with Path(path).open("rb") as f:
        cfg = tomllib.load(f)
    feeds = {}
    hooks = {}
    for row in cfg.get("feeds", []):
        feed = Feed(**row)
        if feed.code in feeds:
            raise ValueError("duplicate feed code")
        feeds[feed.code] = feed
    for row in cfg.get("hooks", []):
        env = row.pop("token_env", None)
        hook = Hook(token=os.environ[env] if env else "", **row)
        key = (hook.tenant, hook.code)
        if key in hooks:
            raise ValueError("duplicate hook code for tenant")
        hooks[key] = hook
    return feeds, hooks


@dataclass(frozen=True)
class Settings:
    root: Path
    dsn: str = field(default="", repr=False)
    keys: str = field(default="", repr=False)
    host: str = "127.0.0.1"
    workers: int = 2
    demo: bool = True
    feeds: dict[str, Feed] = field(default_factory=dict)
    hooks: dict[tuple[str, str], Hook] = field(default_factory=dict)

    def __post_init__(self):
        if not 0 <= self.workers <= 12:
            raise ValueError("invalid worker count")

    @classmethod
    def from_env(cls):
        g = os.getenv
        feeds, hooks = catalog(g("ROLEWATCH_CONFIG"))
        return cls(
            Path(g("DATA_DIR", "var")).resolve(),
            g("DATABASE_URL", ""),
            g("TENANT_KEYS", ""),
            g("BIND_ADDRESS", "127.0.0.1"),
            int(g("WORKERS", "2")),
            g("DEMO", "1") == "1",
            feeds,
            hooks,
        )
