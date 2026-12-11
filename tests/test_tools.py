import asyncio
import os
import sys
import pytest
from datetime import datetime, timedelta, timezone

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.client import K8sClient
from job_scheduler_mcp.mcp.server import create_mcp
from job_scheduler_mcp.mcp.tools import ToolContext, register_tools
from mcp.server.fastmcp import FastMCP
from contextlib import asynccontextmanager


def _env(monkeypatch, **over):
    env = {"NAMESPACE": "default", "RUNNER_IMAGE": "runner:1", "SERVER_TIMEZONE": "UTC",
           "MCP_ALLOWED_HOSTS": "test", "SCHEDULER_ENABLED": "false"}
    env.update(over)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    return Settings()


def _tools(settings, client):
    fresh2 = FastMCP("test-tools")
    ctx = ToolContext(settings, client)
    fresh2_tools = register_tools(fresh2, ctx)
    return fresh2_tools


@pytest.mark.req("REQ-02")
@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_create_and_get_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    out = await tools["create_job"](
        name="smoke-now",
        trigger={"type": "now"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
        description="smoke test",
    )
    assert out["kind"] == "one_shot"
    assert out["state"] == "running"
    out = await tools["get_job"](id="job/smoke-now")
    assert out["name"] == "smoke-now"
    assert out["kind"] == "one_shot"


@pytest.mark.req("REQ-09")
@pytest.mark.anyio
async def test_trigger_scheduled_job_early(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    at = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    await tools["create_job"](
        name="trigger-early",
        trigger={"type": "at", "at": at},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["trigger_job"](id="job/trigger-early")
    assert out.get("started") is True
    job = await client.get_job("trigger-early")
    assert job.spec.suspend is False


@pytest.mark.req("REQ-03")
@pytest.mark.anyio
async def test_create_at_job_is_scheduled(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    at = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    out = await tools["create_job"](
        name="scheduled-one",
        trigger={"type": "at", "at": at},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    assert out["state"] == "scheduled"
    job = await client.get_job("scheduled-one")
    assert job.spec.suspend is True


@pytest.mark.req("REQ-04")
@pytest.mark.req("REQ-11")
@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_create_cron_then_list_runs_and_delete(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    out = await tools["create_job"](
        name="daily-cron",
        trigger={"type": "cron", "cron": "0 0 * * *"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    assert out["kind"] == "cron"
    out = await tools["list_jobs"](kind="cron")
    assert any(j["name"] == "daily-cron" for j in out["jobs"])
    out = await tools["get_job"](id="cron/daily-cron")
    assert out["kind"] == "cron"
    out = await tools["list_runs"](job_id="cron/daily-cron")
    assert isinstance(out.get("runs"), list)
    out = await tools["delete_job"](id="cron/daily-cron")
    assert out["deleted"] == "cron/daily-cron"
    assert out["k8s_kind"] == "CronJob"
    with pytest.raises(Exception):
        await tools["get_job"](id="cron/daily-cron")


@pytest.mark.req("REQ-10")
@pytest.mark.anyio
async def test_trigger_pause_resume_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    out = await tools["create_job"](
        name="trigger-me",
        trigger={"type": "at", "at": at},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    assert out["state"] == "scheduled"
    # pause on a scheduled job works
    out = await tools["pause_job"](id="job/trigger-me")
    assert out["paused"] is True
    job = await client.get_job("trigger-me")
    assert job.spec.suspend is True
    # resume starts it now
    out = await tools["resume_job"](id="job/trigger-me")
    assert out["started"] is True
    job = await client.get_job("trigger-me")
    assert job.spec.suspend is False
    # once running, pause/resume raise
    with pytest.raises(Exception):
        await tools["pause_job"](id="job/trigger-me")
    with pytest.raises(Exception):
        await tools["resume_job"](id="job/trigger-me")


@pytest.mark.req("REQ-13")
@pytest.mark.anyio
async def test_get_overview_counts(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    out = await tools["get_overview"]()
    assert "counts" in out
    assert "one_shot" in out["counts"]
    assert "cron" in out["counts"]


@pytest.mark.req("REQ-02")
@pytest.mark.anyio
async def test_duplicate_name_rejected(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    out = await tools["create_job"](
        name="dupe", trigger={"type": "now"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    assert out["kind"] == "one_shot"
    with pytest.raises(Exception):
        out = await tools["create_job"](
            name="dupe", trigger={"type": "now"},
            payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
        )


@pytest.mark.req("REQ-11")
@pytest.mark.anyio
async def test_delete_unknown_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    with pytest.raises(Exception):
        await tools["delete_job"](id="job/nope")


@pytest.mark.req("REQ-08")
@pytest.mark.req("REQ-17")
@pytest.mark.anyio
async def test_sse_auth_token_rejected(monkeypatch, fake_env):
    """Transport security rejects unknown Host headers."""
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    mcp = create_mcp(settings, client)
    from httpx import ASGITransport, AsyncClient
    from starlette.applications import Starlette
    from starlette.routing import Mount, Route
    import time

    @asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():
            yield

    app = Starlette(
        routes=[Route("/healthz", lambda r: r.json({"ok": True}) if False else None, methods=["GET"]), Mount("/", app=mcp.streamable_http_app())],
    )
    # Just test initialize with wrong Host header
    from starlette.responses import JSONResponse

    async def hx(request):
        return JSONResponse({"ok": True})

    from starlette.routing import Route
    app = Starlette(routes=[Route("/healthz", hx, methods=["GET"]), Mount("/", app=mcp.streamable_http_app())], lifespan=lifespan)

    async with app.router.lifespan_context(app):
        from httpx import ASGITransport, AsyncClient
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unknown-host") as c:
            r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                          "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
                             headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
            assert r.status_code == 421
