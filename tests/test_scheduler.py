import asyncio
import os
import pytest

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.client import K8sClient
from job_scheduler_mcp.k8s.build import SCHEDULED_START_ANNOTATION
from job_scheduler_mcp.scheduler.loop import tick, run_loop, is_due
from job_scheduler_mcp.k8s.models import JobDefinition, JobTrigger, JobPayload, ApiStep
from job_scheduler_mcp.k8s.validation import validate_definition
from job_scheduler_mcp.k8s.build import build_job
from datetime import datetime, timedelta, timezone


def _env(monkeypatch, **over):
    env = {"NAMESPACE": "default", "RUNNER_IMAGE": "runner:1", "SERVER_TIMEZONE": "UTC",
           "SCHEDULER_TICK_SECONDS": "1", "MCP_ALLOWED_HOSTS": "test"}
    env.update(over)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    return Settings()


def _seed_scheduled_job(settings, name="sched-test"):
    """Create a suspended job; caller patches the annotation to make it due."""
    d = JobDefinition(
        name=name,
        description=None,
        trigger=JobTrigger(type="at", at=datetime.now(timezone.utc) + timedelta(hours=2)),
        payload=JobPayload(steps=[ApiStep(type="api", method="GET", url="http://example.com/x")]),
    )
    v = validate_definition(settings, d)
    job = build_job(settings, v)
    return job


@pytest.mark.req("REQ-06")
@pytest.mark.anyio
async def test_tick_unsuspends_due_job(fake_env, monkeypatch):
    settings = _env(monkeypatch, NAMESPACE="default")
    client = K8sClient(settings)
    job = _seed_scheduled_job(settings)
    await client.create_job(job)
    # patch the scheduled-start annotation into the past
    await client.patch_job_annotations("sched-test", {SCHEDULED_START_ANNOTATION: "2020-01-01T00:00:00Z"})

    result = await tick(client, settings)
    assert result["due"] >= 1
    assert result["started"] >= 1
    after = await client.get_job("sched-test")
    assert after.spec.suspend is False
    assert after.metadata.annotations.get("job-scheduler.mcp/started-at")


@pytest.mark.req("REQ-06")
@pytest.mark.anyio
async def test_tick_idempotent(fake_env, monkeypatch):
    settings = _env(monkeypatch, NAMESPACE="default")
    client = K8sClient(settings)
    job = _seed_scheduled_job(settings)
    await client.create_job(job)
    await client.patch_job_annotations("sched-test", {SCHEDULED_START_ANNOTATION: "2020-01-01T00:00:00Z"})
    await tick(client, settings)
    result2 = await tick(client, settings)
    assert result2["started"] == 0


@pytest.mark.req("REQ-06")
@pytest.mark.anyio
async def test_not_due_when_future(fake_env, monkeypatch):
    settings = _env(monkeypatch, NAMESPACE="default")
    client = K8sClient(settings)
    at = datetime.now(timezone.utc) + timedelta(hours=2)
    d = JobDefinition(
        name="future-job",
        trigger=JobTrigger(type="at", at=at),
        payload=JobPayload(steps=[ApiStep(type="api", method="GET", url="http://example.com/x")]),
    )
    v = validate_definition(settings, d)
    job = build_job(settings, v)
    await client.create_job(job)
    result = await tick(client, settings)
    assert result["due"] == 0
