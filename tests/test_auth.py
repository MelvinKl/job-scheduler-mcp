import os
import pytest


@pytest.mark.req("REQ-17")
@pytest.mark.anyio
async def test_open_mode_healthz(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    os.environ.update({"NAMESPACE": "default", "RUNNER_IMAGE": "test:1", "K8S_API_URL": "",
                       "MCP_AUTH_TOKEN": "", "SCHEDULER_ENABLED": "false"})
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/healthz")
        assert r.status_code == 200


@pytest.mark.req("REQ-17")
@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_bearer_required_for_results(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    os.environ.update({"NAMESPACE": "default", "RUNNER_IMAGE": "test:1", "K8S_API_URL": "",
                       "MCP_AUTH_TOKEN": "secret-token", "SCHEDULER_ENABLED": "false"})
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/results", json={"namespace": "default", "job": "x", "result": {}})
        assert r.status_code == 401
        r = await c.post("/api/results", json={"namespace": "default", "job": "x", "result": {}},
                         headers={"Authorization": "Bearer wrong"})
        assert r.status_code == 401
        r = await c.post("/api/results", json={"namespace": "default", "job": "x", "result": {}},
                         headers={"Authorization": "Bearer secret-token"})
        assert r.status_code != 401


@pytest.mark.req("REQ-17")
@pytest.mark.anyio
async def test_healthz_not_auth_gated(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.http.app import create_app
    os.environ.update({"NAMESPACE": "default", "RUNNER_IMAGE": "test:1", "K8S_API_URL": "",
                       "MCP_AUTH_TOKEN": "secret-token", "SCHEDULER_ENABLED": "false"})
    app = create_app(Settings())
    from httpx import ASGITransport, AsyncClient
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/healthz")
        assert r.status_code == 200
        r = await c.get("/metrics")
        assert r.status_code == 200
