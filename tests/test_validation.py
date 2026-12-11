from datetime import datetime, timedelta, timezone
import pytest

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.models import (
    JobDefinition, JobTrigger, JobOptions, JobPayload, ApiStep,
)
from job_scheduler_mcp.k8s.validation import validate_definition
from job_scheduler_mcp.k8s.models import PayloadValidationError as ValidationError
from job_scheduler_mcp.k8s.validation import convert_cron


def base_settings(**overrides):
    import os
    env = {
        "NAMESPACE": "default",
        "RUNNER_IMAGE": "test:1",
        "SERVER_TIMEZONE": "UTC",
    }
    env.update({k: str(v) for k, v in overrides.items()})
    old = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        return Settings()
    finally:
        os.environ.clear()
        os.environ.update(old)


def make_def(name="test-job", trigger_type="now", at=None, cron=None, url="http://example.com/x",
             steps=None, timezone=None, description=None, options=None):
    trigger = JobTrigger(type=trigger_type, at=at, cron=cron, timezone=timezone)
    steps = steps or [ApiStep(type="api", url=url)]
    payload = JobPayload(steps=steps)
    return JobDefinition(name=name, description=description, trigger=trigger, payload=payload, options=options)


@pytest.mark.req("REQ-02")
def test_valid_now():
    s = base_settings()
    v = validate_definition(s, make_def("ok-job"))
    assert v.kind == "one_shot"


@pytest.mark.req("REQ-03")
def test_past_at_rejected():
    s = base_settings()
    at = datetime.now(timezone.utc) - timedelta(hours=1)
    with pytest.raises(Exception):
        validate_definition(s, make_def("bad-at", "at", at=at))


@pytest.mark.req("REQ-03")
def test_future_at_ok():
    s = base_settings()
    at = datetime.now(timezone.utc) + timedelta(hours=2)
    v = validate_definition(s, make_def("future-at", "at", at=at))
    assert v.at is not None


@pytest.mark.req("REQ-02")
def test_bad_name_rejected():
    s = base_settings()
    with pytest.raises(Exception):
        validate_definition(s, make_def("Bad Name!"))


@pytest.mark.req("REQ-05")
def test_s3_guard_rejects_metadata():
    s = base_settings()
    with pytest.raises(Exception):
        validate_definition(s, make_def("x", "now", None, None, url="http://169.254.169.254/latest/meta-data/"))


@pytest.mark.req("REQ-05")
def test_private_net_allowed_when_enabled():
    s = base_settings(ALLOW_PRIVATE_NETS="true")
    v = validate_definition(s, make_def("x", "now", None, None, url="http://10.0.0.5/"))
    assert v.kind == "one_shot"


@pytest.mark.req("REQ-05")
def test_metadata_ip_blocked_even_with_private_nets_enabled():
    s = base_settings(ALLOW_PRIVATE_NETS="true")
    with pytest.raises(ValidationError):
        validate_definition(s, make_def("x", "now", None, None, url="http://169.254.169.254/"))


@pytest.mark.req("REQ-05")
def test_allowlist():
    s = base_settings(ALLOWED_HOSTS="*.example.com")
    v = validate_definition(s, make_def("x", "now", None, None, url="https://api.example.com/x"))
    assert v.kind == "one_shot"
    with pytest.raises(Exception):
        validate_definition(s, make_def("x", "now", None, None, url="https://example.com/x"))
    with pytest.raises(Exception):
        validate_definition(s, make_def("x", "now", None, None, url="https://evil-example.com/x"))


@pytest.mark.req("REQ-04")
def test_reboot_rejected():
    with pytest.raises(Exception):
        convert_cron("@reboot")


def test_month_name_converted():
    assert convert_cron("0 0 1 JAN *") == "0 0 1 1 *"


def test_alias_conversion():
    assert convert_cron("@daily") == "0 0 * * *"
    assert convert_cron("@hourly") == "0 * * * *"


@pytest.mark.req("REQ-04")
def test_cron_name_too_long():
    s = base_settings()
    with pytest.raises(Exception):
        validate_definition(s, make_def("a" * 49, "cron", None, cron="0 0 * * *"))
    v = validate_definition(s, make_def("a" * 48, "cron", None, cron="0 0 * * *"))
    assert v.kind == "cron"


@pytest.mark.req("REQ-05")
def test_oversize_payload_rejected():
    s = base_settings(PAYLOAD_MAX_BYTES="1024")
    big = "x" * 2000
    steps = [ApiStep(type="api", url="http://example.com/x", body={"blob": big})]
    with pytest.raises(Exception):
        validate_definition(s, make_def("x", "now", None, None, steps=steps))


def test_runner_image_required():
    import os
    env = dict(os.environ)
    os.environ.clear()
    os.environ.update({"NAMESPACE": "default"})
    try:
        from job_scheduler_mcp.config import Settings
        with pytest.raises(Exception):
            validate_definition(Settings(), make_def("x"))
    finally:
        os.environ.clear()
        os.environ.update(env)


@pytest.mark.req("REQ-03")
def test_naive_at_interpreted_in_server_tz():
    s = base_settings(SERVER_TIMEZONE="UTC")
    at_naive = datetime.now(timezone.utc) + timedelta(hours=1)
    v = validate_definition(s, make_def("x", "at", at=at_naive.replace(tzinfo=None)))
    assert v.at.tzinfo is not None
