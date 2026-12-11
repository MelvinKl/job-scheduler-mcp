import os
import pytest
from datetime import datetime, timedelta, timezone

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.client import K8sClient
from job_scheduler_mcp.k8s.build import build_job
from job_scheduler_mcp.k8s.models import JobDefinition, JobTrigger, JobPayload, ApiStep
from job_scheduler_mcp.results import record_result, truncate_result
from job_scheduler_mcp.k8s.validation import validate_definition


def _env(monkeypatch, **over):
    env = {"NAMESPACE": "default", "RUNNER_IMAGE": "runner:1", "SERVER_TIMEZONE": "UTC"}
    env.update(over)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    return Settings()


def _seed_job(settings, client, name="results-seed"):
    d = JobDefinition(
        name=name,
        trigger=JobTrigger(type="now"),
        payload=JobPayload(steps=[ApiStep(type="api", method="GET", url="http://example.com/x")]),
    )
    v = validate_definition(settings, d)
    job = build_job(settings, v)
    return client.create_job(job)


@pytest.mark.req("REQ-07")
@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_record_result_success(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    await _seed_job(settings, client)
    status, resp = await record_result(client, settings, {
        "namespace": "default",
        "job": "results-seed",
        "pod": "results-seed-abc",
        "result": {"exit": 0, "steps": [{"index": 1, "ok": True}]},
    })
    assert status == 200
    assert resp["recorded"] is True
    job = await client.get_job("results-seed")
    assert job.metadata.annotations["job-scheduler.mcp/result"]
    assert resp.get("truncated") is False


@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_namespace_mismatch(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    await _seed_job(settings, client)
    status, resp = await record_result(client, settings, {
        "namespace": "other",
        "job": "results-seed",
        "result": {"exit": 0},
    })
    assert status == 403


@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_missing_job_404(fake_env, monkeypatch):
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    status, resp = await record_result(client, settings, {
        "namespace": "default", "job": "nonexistent",
        "result": {"exit": 0},
    })
    assert status == 404


@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_not_managed_job_403(fake_env, monkeypatch):
    """A pod created directly (no managed labels) must not be annotated."""
    settings = _env(monkeypatch)
    client = K8sClient(settings)
    # create a bare job via create_job — fake adds no managed-by label
    d = JobDefinition(
        name="bare-job",
        trigger=JobTrigger(type="now"),
        payload=JobPayload(steps=[ApiStep(type="api", method="GET", url="http://example.com/x")]),
    )
    v = validate_definition(settings, d)
    job = build_job(settings, v)
    # strip the managed label so it's not a managed job
    job.metadata.labels = {k: v for k, v in job.metadata.labels.items() if k != "job-scheduler.mcp/managed-by"}
    await client.create_job(job)
    status, resp = await record_result(client, settings, {
        "namespace": "default", "job": "bare-job", "result": {"exit": 0},
    })
    assert status == 403


@pytest.mark.req("REQ-07")
@pytest.mark.req("REQ-18")
@pytest.mark.anyio
async def test_truncation_path(fake_env, monkeypatch):
    settings = _env(monkeypatch, RESULT_ANNOTATION_CAP="500")
    client = K8sClient(settings)
    await _seed_job(settings, client)
    big = {"exit": 0, "steps": [{"index": i, "body": "x" * 200} for i in range(20)]}
    status, resp = await record_result(client, settings, {
        "namespace": "default", "job": "results-seed", "result": big,
    })
    assert status == 200
    assert resp["truncated"] is True


@pytest.mark.req("REQ-07")
def test_truncate_result_unit():
    result = {"exit": 0, "steps": [{"index": 0, "body": "y" * 5000}]}
    out, truncated = truncate_result(result, 500)
    assert truncated is True
