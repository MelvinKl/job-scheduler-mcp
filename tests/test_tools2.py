import asyncio
import os
import sys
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
    fresh2 = FastMCP("test-tools2")
    ctx = ToolContext(settings, client)
    return register_tools(fresh2, ctx)


@pytest.mark.req("REQ-12")
@pytest.mark.req("REQ-07")
@pytest.mark.anyio
async def test_get_job_one_shot_with_result_annotation(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="with-result", trigger={"type": "now"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    await client.patch_job_annotations("with-result", {"job-scheduler.mcp/result": '{"exit": 0, "steps": []}'})
    out = await tools["get_job"](id="job/with-result")
    assert out["result"]["source"] == "annotation"
    assert out["result"]["result"]["exit"] == 0


@pytest.mark.req("REQ-01")
@pytest.mark.anyio
async def test_list_jobs_filter_and_pagination(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    for i in range(5):
        await tools["create_job"](
            name=f"list-job-{i:02d}", trigger={"type": "now"},
            payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
        )
    out = await tools["list_jobs"](kind="one_shot", limit=2, offset=0)
    assert len(out["jobs"]) == 2
    out = await tools["list_jobs"](kind="one_shot", limit=2, offset=2)
    assert len(out["jobs"]) == 2
    out = await tools["list_jobs"](kind="one_shot", limit=10, offset=0)
    assert len(out["jobs"]) == 5


@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_get_run_for_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="run-test", trigger={"type": "now"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["list_runs"](job_id="job/run-test")
    assert len(out["runs"]) == 1
    out = await tools["get_run"](run_id=f"run/run-test")
    assert out["run_id"] == "run/run-test"
    assert out["job_name"] == "run-test"


@pytest.mark.req("REQ-11")
@pytest.mark.anyio
async def test_delete_one_shot_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="to-delete", trigger={"type": "now"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["delete_job"](id="job/to-delete")
    assert out["k8s_kind"] == "Job"
    with pytest.raises(Exception):
        await client.get_job("to-delete")


@pytest.mark.req("REQ-09")
@pytest.mark.req("REQ-16")
@pytest.mark.anyio
async def test_trigger_cron_creates_manual_child_job(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="cron-manual",
        trigger={"type": "cron", "cron": "0 0 * * *"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["trigger_job"](id="cron/cron-manual")
    assert out.get("run_id") and out.get("manual") is True
    runs = await client.list_jobs_of_cron("cron-manual")
    assert len(runs) >= 1


@pytest.mark.req("REQ-10")
@pytest.mark.anyio
async def test_pause_and_resume_cron(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    await tools["create_job"](
        name="cron-pause", trigger={"type": "cron", "cron": "0 0 * * *"},
        payload={"steps": [{"type": "api", "method": "GET", "url": "http://example.com/x"}]},
    )
    out = await tools["pause_job"](id="cron/cron-pause")
    assert out["paused"] is True
    cron = await client.get_cron("cron-pause")
    assert cron.spec.suspend is True
    out = await tools["resume_job"](id="cron/cron-pause")
    assert out["paused"] is False
    cron = await client.get_cron("cron-pause")
    assert cron.spec.suspend is False


@pytest.mark.anyio
async def test_invalid_id_rejected(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    for tool, args in [
        ("get_job", {"id": "worker/x"}),
        ("delete_job", {"id": "nope"}),
        ("trigger_job", {"id": "nope"}),
        ("pause_job", {"id": "nope"}),
        ("resume_job", {"id": "nope"}),
    ]:
        with pytest.raises(Exception):
            await tools[tool](**args)


@pytest.mark.req("REQ-05")
@pytest.mark.anyio
async def test_mcp_steps_in_payload_rejected_by_guard(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    # MCP step URL is validated against the SSRF guard too
    with pytest.raises(Exception):
        await tools["create_job"](
            name="mcp-bad", trigger={"type": "now"},
            payload={"steps": [{"type": "mcp", "url": "http://169.254.169.254/x", "tool": "boom"}]},
        )


@pytest.mark.req("REQ-13")
@pytest.mark.anyio
async def test_overview_includes_scheduler_info(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    out = await tools["get_overview"]()
    assert out["scheduler"]["tick_seconds"] == 1.0
    assert out["scheduler"]["enabled"] is False


@pytest.mark.req("REQ-12")
@pytest.mark.anyio
async def test_get_run_unknown_raises(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    tools = _tools(settings, client)
    with pytest.raises(Exception):
        await tools["get_run"](run_id="run/does-not-exist")
