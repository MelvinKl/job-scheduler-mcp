import os
import pytest


def _isolate(monkeypatch, **env):
    keys = ["NAMESPACE", "K8S_API_URL", "K8S_API_TOKEN", "MCP_HTTP_HOST", "MCP_HTTP_PORT",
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
async def test_healthz(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    _isolate(monkeypatch, NAMESPACE="default", RUNNER_IMAGE="test:1", K8S_API_URL="", SCHEDULER_ENABLED="false")
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/healthz")
        assert r.status_code == 200
        body = r.json()
        for k in ["status", "namespace", "runner_image", "auth", "scheduler"]:
            assert k in body
        assert body["status"] == "ok"


@pytest.mark.req("REQ-14")
@pytest.mark.anyio
async def test_metrics(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    _isolate(monkeypatch, NAMESPACE="default", RUNNER_IMAGE="test:1", K8S_API_URL="", SCHEDULER_ENABLED="false")
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/metrics")
        assert r.status_code == 200
        assert "jsm_" in r.text
