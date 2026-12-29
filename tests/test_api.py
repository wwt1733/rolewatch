import pytest
from fastapi.testclient import TestClient

from rolewatch.api import create_app
from rolewatch.settings import Feed, Hook, Settings

A = {"X-API-Key": "a" * 28}
B = {"X-API-Key": "b" * 28}
KEYS = f"one={A['X-API-Key']},two={B['X-API-Key']}"


def test_demo_inbox_and_tenant_isolation(tmp_path):
    cfg = Settings(tmp_path, keys=KEYS)
    with TestClient(create_app(cfg)) as c:
        assert c.get("/ready").status_code == 200
        assert c.get("/api/overview").status_code == 401
        assert c.post("/api/demo", json={}).status_code == 401
        path = "/api/sources/" + c.post("/api/demo", headers=A, json={}).json()["id"]
        assert c.get("/api/overview", headers=B).json()["sources"] == []
        roles = c.get(path + "/roles", headers=A).json()
        assert roles["total"] == 7
        assert len(c.get(path + "/roles?limit=2&offset=6", headers=A).json()["items"]) == 1
        events = c.get(path + "/events", headers=A).json()
        assert [e["kind"] for e in events] == ["edited", "opened"]
        assert {"deadline", "city", "summary"} == set(events[0]["fields"])
        for suffix in ("", "/events", "/roles", "/inbox"):
            assert c.get(path + suffix, headers=B).status_code == 404
        assert c.post(path + "/advance", json={}, headers=B).status_code == 404
        assert c.post(path + "/rules", headers=B, json={"label": "X"}).status_code == 404
        assert c.post(path + "/advance", json={}, headers=A).json()["pending"] == 1
        assert c.get(path + "/roles?state=closed", headers=A).json()["total"] == 0
        c.post(path + "/advance", json={}, headers=A)
        role = c.get(path + "/roles?state=closed", headers=A).json()["items"][0]
        c.post(path + "/advance", json={}, headers=A)
        history = c.get(path + "/events?role_id=" + role["id"], headers=A).json()
        assert [e["kind"] for e in history] == ["reopened", "closed", "baseline"]
        notices = c.get(path + "/inbox", headers=A).json()
        assert len(notices) == 4
        n = "/api/notices/" + notices[0]["id"]
        assert c.post(n + "/read", json={}, headers=B).status_code == 404
        assert c.post(n + "/read", json={}, headers=A).json()["read"]
        assert len(c.get(path + "/inbox?unread=true", headers=A).json()) == 3
        assert c.get(n + "/attempts", headers=B).status_code == 404
        assert c.post(n + "/retry", json={}, headers=A).status_code == 409
        assert c.post(path + "/enabled", json={"enabled": False}, headers=A).status_code == 200
        assert c.post(path + "/advance", json={}, headers=A).status_code == 409


def test_catalog_without_exposing_operators_destinations(tmp_path):
    feed = Feed("one", "Team", "snapshot", "https://private.example.org/jobs")
    hook = Hook("dev", "one", "https://notify.example.org/internal", "private")
    cfg = Settings(
        tmp_path, keys=KEYS, demo=False, workers=0, feeds={"one": feed}, hooks={("one", "dev"): hook}
    )
    with TestClient(create_app(cfg)) as c:
        assert c.get("/live").status_code == 200 and c.get("/ready").status_code == 503
        assert c.post("/api/demo", json={}, headers=A).status_code == 404
        assert "private" not in c.get("/api/overview", headers=A).text
        assert c.get("/api/overview", headers=B).json()["hooks"] == []
        assert (
            c.post("/api/sources", json={"code": "one", "url": feed.url}, headers=A).status_code == 422
        )
        assert c.post("/api/sources", json={"code": "unknown"}, headers=A).status_code == 422
        sid = c.post("/api/sources", json={"code": "one"}, headers=A).json()["id"]
        path = "/api/sources/" + sid + "/rules"
        rule = {"label": "开发", "keywords": "后端", "hook": "dev"}
        assert not c.post(path, json=rule, headers=A).json()["reused"]
        assert c.post(path, json=rule, headers=A).json()["reused"]
        assert c.post(path, json={"label": "空", "kinds": ["not-a-type"]}, headers=A).status_code == 422
        assert c.post(path, json={"label": "超长" * 9000}, headers=A).status_code == 413


def test_rejects_unsafe_deployment_and_cross_origin_writes(tmp_path):
    with pytest.raises(ValueError):
        create_app(Settings(tmp_path, host="0.0.0.0"))
    with TestClient(create_app(Settings(tmp_path, workers=0)), base_url="http://localhost") as c:
        assert c.get("/api/overview", headers={"Host": "untrusted.example.org"}).status_code == 403
        assert c.post("/api/demo", json={}).status_code == 403
        assert c.post("/api/demo", headers={"X-API-Key": "local"}, json={}).status_code == 200
