from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .access import parse_keys, protect
from .database import Database
from .demo import advance
from .engine import Engine, online
from .feeds import plain
from .monitor import Monitor, Rejected
from .net import Network
from .settings import Settings
from .subscriptions import KINDS, Dispatcher, Subscriptions, publish
from .views import Views

WEB = Path(__file__).resolve().parents[1] / "web"


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FeedChoice(Form):
    code: str = Field(min_length=1, max_length=48)


class Switch(Form):
    enabled: bool = Field(strict=True)


class Rule(Form):
    label: str = Field(min_length=1, max_length=48)
    keywords: str = Field(default="", max_length=160)
    city: str = Field(default="", max_length=160)
    exclude: str = Field(default="", max_length=160)
    kinds: list[str] = Field(default_factory=lambda: list(KINDS), min_length=1, max_length=4)
    hook: str = Field(default="", max_length=48)

    @field_validator("label", "keywords", "city", "exclude", "hook")
    @classmethod
    def valid_text(cls, value):
        return plain(value, 160)


def create_app(settings: Settings | None = None, network=None):
    cfg = settings or Settings.from_env()
    keys = parse_keys(cfg.keys, cfg.host)

    @asynccontextmanager
    async def lifespan(app):
        db = Database(cfg.dsn, cfg.root)
        state = app.state
        state.db = db
        state.views = Views(db)
        state.monitor = Monitor(db, on_events=publish)
        state.sub = Subscriptions(db, cfg.hooks)
        net = network or Network()
        dispatcher = Dispatcher(db, cfg.hooks, net)
        engine = Engine(state.monitor, cfg.feeds, cfg.workers, net, dispatcher.once)
        try:
            if cfg.workers:
                await engine.start()
            yield
        finally:
            try:
                if cfg.workers:
                    await engine.close()
            finally:
                db.close()

    app = FastAPI(title="RoleWatch", version="1.0.0", docs_url=None, redoc_url=None, lifespan=lifespan)
    protect(app, keys, 16 * 1024)

    @app.exception_handler(Rejected)
    async def rejected(request, exc):
        return JSONResponse({"error": exc.code}, exc.status)

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/live")
    def live():
        return {"status": "up"}

    @app.get("/ready")
    def ready():
        if not online(app.state.db)["nodes"]:
            return JSONResponse({"status": "no_workers"}, 503)
        return {"status": "ready"}

    @app.get("/api/overview")
    def overview(request: Request):
        tenant = request.state.tenant
        return {
            "demo": cfg.demo,
            "workers": online(app.state.db),
            "catalog": [{"code": f.code, "label": f.label, "kind": f.kind} for f in cfg.feeds.values()],
            "hooks": [name for team, name in cfg.hooks if team == tenant],
            "sources": app.state.views.sources(tenant),
        }

    @app.post("/api/sources")
    def follow(request: Request, choice: FeedChoice):
        feed = cfg.feeds.get(choice.code)
        if not feed:
            raise Rejected("unknown_feed", 422)
        sid = app.state.monitor.follow(
            request.state.tenant, feed.code, feed.label, feed.base_s, feed.ceiling_s
        )
        return {"id": sid}

    @app.post("/api/demo")
    def demo(request: Request):
        if not cfg.demo:
            raise Rejected("demo_disabled", 404)
        tenant = request.state.tenant
        monitor = app.state.monitor
        sid = monitor.follow(tenant, "demo", "春季实习 · 合成样例", manual=True)
        source = next(s for s in app.state.views.sources(tenant) if s["id"] == sid)
        if source["polls"] == 0:
            app.state.sub.add(tenant, sid, "后端实习", "Python,Java,后端")
            advance(monitor, tenant, sid)
            advance(monitor, tenant, sid)
        return {"id": sid}

    @app.post("/api/sources/{sid}/advance")
    def demo_next(request: Request, sid: str):
        if not cfg.demo:
            raise Rejected("demo_disabled", 404)
        return advance(app.state.monitor, request.state.tenant, sid)

    @app.post("/api/sources/{sid}/schedule")
    def schedule(request: Request, sid: str):
        return app.state.monitor.schedule(request.state.tenant, sid)

    @app.post("/api/sources/{sid}/enabled")
    def enabled(request: Request, sid: str, form: Switch):
        app.state.monitor.enable(request.state.tenant, sid, form.enabled)
        return {"enabled": form.enabled}

    @app.get("/api/sources/{sid}")
    def source(request: Request, sid: str):
        return app.state.views.overview(request.state.tenant, sid)

    @app.get("/api/sources/{sid}/roles")
    def roles(
        request: Request,
        sid: str,
        limit: int = Query(30, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1000000),
        state: Literal["active", "closed", "all"] = "all",
    ):
        return app.state.views.roles(request.state.tenant, sid, offset, limit, state)

    @app.get("/api/sources/{sid}/events")
    def events(
        request: Request,
        sid: str,
        role_id: str | None = Query(None, max_length=36),
        limit: int = Query(25, ge=1, le=50),
        offset: int = Query(0, ge=0, le=1000000),
    ):
        return app.state.views.events(request.state.tenant, sid, role_id, limit, offset)

    @app.post("/api/sources/{sid}/rules")
    def add_rule(request: Request, sid: str, rule: Rule):
        tenant = request.state.tenant
        if rule.hook and any(s["id"] == sid and s["manual"] for s in app.state.views.sources(tenant)):
            raise Rejected("inbox_only", 422)
        return app.state.sub.add(tenant, sid, **rule.model_dump())

    @app.post("/api/sources/{sid}/rules/{rid}/enabled")
    def rule_enabled(request: Request, sid: str, rid: str, form: Switch):
        app.state.sub.enable(request.state.tenant, sid, rid, form.enabled)
        return {"enabled": form.enabled}

    @app.get("/api/sources/{sid}/inbox")
    def inbox(
        request: Request,
        sid: str,
        limit: int = Query(30, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1000000),
        unread: bool = False,
    ):
        return app.state.views.inbox(request.state.tenant, sid, limit, offset, unread)

    @app.post("/api/notices/{nid}/read")
    def read(request: Request, nid: str):
        app.state.sub.read(request.state.tenant, nid)
        return {"read": True}

    @app.post("/api/notices/{nid}/retry")
    def retry(request: Request, nid: str):
        app.state.sub.retry(request.state.tenant, nid)
        return {"stage": "pending"}

    @app.get("/api/notices/{nid}/attempts")
    def attempts(request: Request, nid: str):
        return app.state.sub.history(request.state.tenant, nid)

    app.mount("/assets", StaticFiles(directory=WEB / "assets", check_dir=False), name="assets")
    return app
