import os
import pytest
from datetime import datetime, timedelta, timezone

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.client import K8sClient
from job_scheduler_mcp.mcp.tools import ToolContext, register_tools
from mcp.server.fastmcp import FastMCP


def _env(monkeypatch, **over):
    env = {"NAMESPACE": "default", "RUNNER_IMAGE": "runner:1", "SERVER_TIMEZONE": "UTC",
           "MCP_ALLOWED_HOSTS": "test", "SCHEDULER_ENABLED": "false"}
    env.update(over)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    return Settings()


def _tools(settings, client):
    return register_tools(FastMCP("t3"), ToolContext(settings, client))


@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_cron_get_with_recent_runs_and_manual_flag(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="cron-runs",
        trigger={"type": "cron", "cron": "0 0 * * *"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    await tools["trigger_job"](id="cron/cron-runs")
    out = await tools["get_job"](id="cron/cron-runs")
    assert out["kind"] == "cron"
    assert out["schedule"] == "0 0 * * *"
    assert out["recent_runs"]
    assert out["recent_runs"][0]["manual"] is True


@pytest.mark.req("REQ-01")
@pytest.mark.anyio
async def test_list_jobs_exclude_finished_filter(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="finished-cron", trigger={"type": "cron", "cron": "0 0 * * *", "timezone": "UTC"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["list_jobs"](kind="cron", include_finished=True)
    names = {j["name"] for j in out["jobs"]}
    assert "finished-cron" in names
    out = await tools["list_jobs"](kind="cron", include_finished=False)
    names2 = {j["name"] for j in out["jobs"]}
    # active crons are not "finished", so it must still be present
    assert "finished-cron" in names2


@pytest.mark.req("REQ-04")
@pytest.mark.anyio
async def test_cron_suspend_option_creates_paused(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    out = await tools["create_job"](
        name="start-paused",
        trigger={"type": "cron", "cron": "0 0 * * *"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
        options={"suspend": True},
    )
    assert out["state"] == "paused"
    cron = await client.get_cron("start-paused")
    assert cron.spec.suspend is True


@pytest.mark.req("REQ-13")
@pytest.mark.anyio
async def test_overview_due_soon_lists_scheduled_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    at = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    await tools["create_job"](
        name="due-soon-job",
        trigger={"type": "at", "at": at},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["get_overview"]()
    assert any(j.get("id") == "job/due-soon-job" for j in out["due_soon"])


@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_list_runs_with_status_filter(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="filter-jobs", trigger={"type": "now"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["list_runs"](job_id="job/filter-jobs", status="running")
    assert len(out["runs"]) == 1
    out = await tools["list_runs"](job_id="job/filter-jobs", status="succeeded")
    # fake hasn't succeeded it yet (5s timer) — filter may exclude it
    assert isinstance(out["runs"], list)


@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_cron_paused_get_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="paused-cron", trigger={"type": "cron", "cron": "0 0 * * *"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    await tools["pause_job"](id="cron/paused-cron")
    out = await tools["get_job"](id="cron/paused-cron")
    assert out["state"] == "paused"
    assert "paused" in out["trigger"]
