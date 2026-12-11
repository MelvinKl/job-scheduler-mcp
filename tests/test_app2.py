import asyncio
import os
import pytest


def _isolate(monkeypatch, **env):
    keys = ["NAMESPACE", "MCP_HTTP_HOST", "MCP_HTTP_PORT",
            "MCP_ALLOWED_HOSTS", "SERVER_TIMEZONE", "CRON_TIMEZONE_SUPPORTED", "CRON_CONCURRENCY_POLICY",
            "SCHEDULER_TICK_SECONDS", "SCHEDULER_ENABLED", "RUNNER_IMAGE", "MY_SERVICE_ACCOUNT_NAME",
            "RESULT_SERVICE_URL", "RESULT_TOKEN", "DEFAULT_TTL_SECONDS", "RESULT_ANNOTATION_CAP",
            "LOG_LEVEL", "LOG_JSON", "METRICS_ENABLED"]
    for k in keys:
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))


@pytest.mark.req("REQ-14")
@pytest.mark.anyio
async def test_readyz_503_on_bad_namespace(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    _isolate(monkeypatch, NAMESPACE="nonexistent", RUNNER_IMAGE="test:1", K8S_API_URL="", SCHEDULER_ENABLED="false")
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/readyz")
        assert r.status_code == 503


@pytest.mark.req("REQ-07")
@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_results_endpoint_via_http(fake_env, monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    from job_scheduler_mcp.mcp.tools import ToolContext, register_tools
    from mcp.server.fastmcp import FastMCP
    from job_scheduler_mcp.k8s.client import K8sClient
    _isolate(monkeypatch, NAMESPACE="default", RUNNER_IMAGE="test:1", SCHEDULER_ENABLED="false", MCP_ALLOWED_HOSTS="test")
    settings = Settings()
    client = K8sClient(settings)
    tools = register_tools(FastMCP("t"), ToolContext(settings, client))
    await tools["create_job"](name="via-http", trigger={"type": "now"},
                              payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]})
    # restart the app with lifespan so the MCP session manager starts
    app = create_app(settings)
    from httpx import ASGITransport, AsyncClient
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.post("/api/results", json={
                "namespace": "default",
                "job": "via-http",
                "pod": "via-http-abc",
                "result": {"exit": 0, "steps": []},
            })
            assert r.status_code == 200
            assert r.json()["recorded"] is True


@pytest.mark.req("REQ-14")
@pytest.mark.anyio
async def test_metrics_disabled(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    _isolate(monkeypatch, NAMESPACE="default", RUNNER_IMAGE="test:1", K8S_API_URL="",
             SCHEDULER_ENABLED="false", METRICS_ENABLED="false")
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/metrics")
        assert r.status_code == 404
