import logging
import time
import os
import sys
import pytest
from datetime import datetime, timedelta, timezone

from job_scheduler_mcp.log import JsonFormatter, get_logger, setup_logging
from job_scheduler_mcp.scheduler.loop import is_due, tick, run_loop
from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.client import K8sClient
from job_scheduler_mcp.k8s.models import JobDefinition, JobTrigger, JobPayload, ApiStep
from job_scheduler_mcp.k8s.build import build_job
from job_scheduler_mcp.k8s.validation import validate_definition
from job_scheduler_mcp.k8s.build import SCHEDULED_START_ANNOTATION


@pytest.mark.req("REQ-14")
def test_json_formatter_output():
    f = JsonFormatter()
    rec = logging.LogRecord("test", logging.INFO, __file__, 1, "event", ({"user": "melvin", "n": 3},), None)
    rendered = f.format(rec)
    import json
    data = json.loads(rendered)
    assert data["event"] == "event"
    assert data["fields"]["user"] == "melvin"
    assert data["level"] == "INFO"
    assert "ts" in data


@pytest.mark.req("REQ-14")
def test_setup_logging_json_and_plain(monkeypatch):
    from job_scheduler_mcp.config import Settings
    monkeypatch.setenv("NAMESPACE", "default")
    monkeypatch.setenv("LOG_JSON", "true")
    s = Settings()
    setup_logging(s)
    assert logging.getLogger().handlers

    monkeypatch.setenv("LOG_JSON", "false")
    s2 = Settings()
    setup_logging(s2)
    assert logging.getLogger().handlers


def _seed_due_job(settings, client, name="sched-loop"):
    d = JobDefinition(
        name=name,
        trigger=JobTrigger(type="at", at=datetime.now(timezone.utc) + timedelta(hours=2)),
        payload=JobPayload(steps=[ApiStep(type="api", method="GET", url="http://example.com/x")]),
    )
    v = validate_definition(settings, d)
    job = build_job(settings, v)
    return client.create_job(job)


@pytest.mark.req("REQ-06")
@pytest.mark.anyio
async def test_is_due_logic():
    class FakeJob:
        def __init__(self, spec):
            self.spec = spec

    class Spec:
        suspend = True

    ann = {"job-scheduler.mcp/scheduled-start": "2020-01-01T00:00:00Z"}
    job = FakeJob(Spec())
    job.metadata = type("M", (), {"annotations": ann})()
    assert is_due(job, datetime.now(timezone.utc))[0] is True

    future = datetime.now(timezone.utc) + timedelta(hours=1)
    job.metadata.annotations = {"job-scheduler.mcp/scheduled-start": future.strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert is_due(job, datetime.now(timezone.utc))[0] is False


@pytest.mark.req("REQ-06")
@pytest.mark.anyio
async def test_run_loop_start_and_stop(monkeypatch):
    import asyncio
    monkeypatch.setenv("NAMESPACE", "default")
    monkeypatch.setenv("K8S_API_URL", "")
    monkeypatch.setenv("RUNNER_IMAGE", "r:1")
    monkeypatch.setenv("SCHEDULER_TICK_SECONDS", "1")
    settings = Settings()
    stop = asyncio.Event()

    class DummyClient:
        async def list_managed_jobs(self):
            return []

    task = asyncio.create_task(run_loop(DummyClient(), settings, stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.req("REQ-06")
@pytest.mark.anyio
async def test_late_start_flag_set_via_annotation(fake_env, monkeypatch):
    settings = Settings()
    client = K8sClient(settings)
    await _seed_due_job(settings, client)
    await client.patch_job_annotations("sched-loop", {SCHEDULED_START_ANNOTATION: "2020-01-01T00:00:00Z"})
    result = await tick(client, settings)
    assert result["started_late"] >= 1
