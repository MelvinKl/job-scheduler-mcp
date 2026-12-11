import os
import pytest
from datetime import datetime, timedelta, timezone

from job_scheduler_mcp.k8s.build import (
    build_job, build_cron, build_manual_run_job,
    NAME_LABEL, TRIGGER_LABEL, CRON_LABEL, MANUAL_LABEL, DESCRIPTION_ANNOTATION,
    SCHEDULED_START_ANNOTATION, SCHEDULE_ANNOTATION, MANAGED_BY_LABEL,
)
from job_scheduler_mcp.k8s.models import JobDefinition, JobTrigger, JobPayload, JobOptions, ApiStep, ValidatedDefinition
from job_scheduler_mcp.k8s.validation import validate_definition, convert_cron


def make_valid(name, trigger_type, at=None, cron=None, timezone=None, **kwargs):
    api_step = ApiStep(type="api", method="GET", url="http://example.com/x")
    payload = JobPayload(steps=[api_step])
    opts = JobOptions() if "options" not in kwargs else kwargs["options"]
    d = JobDefinition(
        name=name,
        description=kwargs.get("description"),
        trigger=JobTrigger(type=trigger_type, at=at, cron=cron, timezone=timezone),
        payload=payload,
        options=opts,
    )
    import os
    from job_scheduler_mcp.config import Settings
    old = dict(os.environ)
    os.environ.update({"NAMESPACE": "default", "RUNNER_IMAGE": "runner:1", "SERVER_TIMEZONE": "UTC"})
    try:
        settings = Settings()
        v = validate_definition(settings, d)
        return settings, v
    finally:
        os.environ.clear()
        os.environ.update(old)


@pytest.mark.req("REQ-03")
@pytest.mark.req("REQ-16")
def test_build_job_suspended_at():
    at = datetime.now(timezone.utc) + timedelta(hours=2)
    settings, v = make_valid("at-test", "at", at=at)
    job = build_job(settings, v)
    assert job.spec.suspend is True
    assert job.spec.template.spec.restart_policy == "Never"
    assert job.metadata.labels[NAME_LABEL] == "at-test"
    assert job.metadata.labels[MANAGED_BY_LABEL] == "job-scheduler-mcp"
    assert job.metadata.annotations[SCHEDULED_START_ANNOTATION] == v.at.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert DESCRIPTION_ANNOTATION not in job.metadata.annotations or job.metadata.annotations.get(DESCRIPTION_ANNOTATION)
    # pod env carries spec/token
    env = {e.name: e.value for e in job.spec.template.spec.containers[0].env}
    assert env["JOB_SPEC"]
    import json
    spec = json.loads(env["JOB_SPEC"])
    assert spec["steps"][0]["url"] == "http://example.com/x"


@pytest.mark.req("REQ-02")
@pytest.mark.req("REQ-16")
def test_build_job_now_not_suspended():
    settings, v = make_valid("now-test", "now")
    job = build_job(settings, v)
    assert job.spec.suspend is False


@pytest.mark.req("REQ-04")
@pytest.mark.req("REQ-16")
def test_build_cron_structure():
    settings, v = make_valid("cron-test", "cron", cron="0 0 * * *")
    cron = build_cron(settings, v)
    assert cron.spec.schedule == "0 0 * * *"
    assert cron.spec.concurrency_policy == "Forbid"
    assert cron.spec.successful_jobs_history_limit == 10
    assert cron.spec.failed_jobs_history_limit == 10
    assert cron.spec.starting_deadline_seconds == 60
    assert cron.metadata.annotations[SCHEDULE_ANNOTATION] == "0 0 * * *"
    assert cron.spec.job_template.spec.template.spec.containers[0].image == "runner:1"


@pytest.mark.req("REQ-04")
def test_build_cron_options_ttl_backoff():
    settings, v = make_valid("cron-test-2", "cron", cron="*/5 * * * *",
                                  options=JobOptions(ttl_seconds=1000, backoff_limit=5, backoff_limit_seconds=30))
    cron = build_cron(settings, v)
    assert cron.spec.job_template.spec.ttl_seconds_after_finished == 1000
    assert cron.spec.job_template.spec.backoff_limit == 5
    assert cron.spec.job_template.spec.active_deadline_seconds is None


@pytest.mark.req("REQ-09")
@pytest.mark.req("REQ-16")
def test_build_manual_run_job_marked_manual():
    settings, v = make_valid("cron-test-3", "cron", cron="0 0 * * *")
    cron = build_cron(settings, v)
    manual = build_manual_run_job(settings, cron, "cron-test-3")
    assert manual.metadata.labels[CRON_LABEL] == "cron-test-3"
    assert manual.metadata.labels[MANUAL_LABEL] == "true"
    assert NAME_LABEL in manual.metadata.labels
    assert manual.metadata.labels[TRIGGER_LABEL] == "cron"


@pytest.mark.req("REQ-04")
def test_convert_cron_aliases():
    assert convert_cron("@daily") == "0 0 * * *"
    assert convert_cron("@hourly") == "0 * * * *"
    assert convert_cron("@weekly") == "0 0 * * 0"
    assert convert_cron("@monthly") == "0 0 1 * *"
    assert convert_cron("@yearly") == "0 0 1 1 *"


@pytest.mark.req("REQ-04")
def test_cron_validation_rejects_bad_schedule():
    with pytest.raises(Exception):
        convert_cron("99 99 * * *")
