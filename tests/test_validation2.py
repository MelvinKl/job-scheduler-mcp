import os
import pytest
from datetime import datetime, timedelta, timezone

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.models import JobDefinition, JobTrigger, JobOptions, JobPayload, ApiStep, McpStep
from job_scheduler_mcp.k8s.validation import validate_definition


def _env(**over):
    env = {"NAMESPACE": "default", "RUNNER_IMAGE": "r:1", "SERVER_TIMEZONE": "UTC"}
    env.update(over)
    old = dict(os.environ)
    for k in list(os.environ):
        if k.split("=")[0].startswith(("NAMESPACE", "RUNNER_", "SERVER_", "MCP_", "K8S_", "SCHEDULER_")):
            del os.environ[k]
    os.environ.update(env)
    try:
        return Settings()
    finally:
        os.environ.clear()
        os.environ.update(old)


def _def(name, steps=None, at=None, cron=None, **kw):
    opts = JobOptions(suspend=False) if "options" not in kw else kw["options"]
    if steps is None:
        steps = [ApiStep(type="api", method="GET", url="http://example.com/x")]
    return JobDefinition(
        name=name,
        trigger=JobTrigger(type=kw.get("type", "now"), at=at, cron=cron),
        payload=JobPayload(steps=steps),
        options=opts,
    )


@pytest.mark.req("REQ-05")
def test_empty_steps_rejected():
    settings = _env()
    with pytest.raises(Exception):
        validate_definition(settings, _def("x", steps=[]))


def test_too_many_steps_rejected():
    settings = _env(MAX_STEPS="2")
    steps = [ApiStep(type="api", method="GET", url="http://example.com/x") for _ in range(3)]
    with pytest.raises(Exception):
        validate_definition(settings, _def("x", steps=steps))


@pytest.mark.req("REQ-05")
def test_step_timeout_over_cap_rejected():
    settings = _env(MAX_STEP_TIMEOUT_SECONDS="60")
    steps = [ApiStep(type="api", method="GET", url="http://example.com/x", timeout_seconds=120)]
    with pytest.raises(Exception):
        validate_definition(settings, _def("x", steps=steps))


@pytest.mark.req("REQ-05")
def test_mcp_step_url_allowed_and_blocked():
    settings = _env()
    ok = validate_definition(settings, _def("x", steps=[McpStep(type="mcp", url="http://example.com/mcp", tool="echo")]))
    assert ok.kind == "one_shot"
    with pytest.raises(Exception):
        validate_definition(settings, _def("x", steps=[McpStep(type="mcp", url="http://169.254.169.254/", tool="echo")]))


@pytest.mark.req("REQ-04")
def test_cron_invalid_expression_rejected():
    settings = _env()
    with pytest.raises(Exception):
        validate_definition(settings, _def("cron-bad", cron="99 99 * * *", type="cron"))


@pytest.mark.req("REQ-02")
def test_one_shot_name_too_long():
    settings = _env()
    with pytest.raises(Exception):
        validate_definition(settings, _def("a" * 64))


@pytest.mark.req("REQ-04")
def test_cron_name_too_long():
    settings = _env()
    with pytest.raises(Exception):
        validate_definition(settings, _def("a" * 49, cron="0 0 * * *", type="cron"))


@pytest.mark.req("REQ-03")
def test_at_naive_tz_rejected_or_handled():
    settings = _env()
    at = datetime.now() + timedelta(hours=2)  # naive
    v = validate_definition(settings, _def("x", at=at, type="at"))
    assert v.at is not None


@pytest.mark.req("REQ-03")
def test_numeric_at_in_past():
    settings = _env()
    at = datetime.now(timezone.utc) - timedelta(hours=1)
    with pytest.raises(Exception):
        validate_definition(settings, _def("x", at=at, type="at"))


@pytest.mark.req("REQ-02")
def test_run_now_not_suspended():
    settings = _env()
    v = validate_definition(settings, _def("x"))
    assert v.kind == "one_shot"
    assert v.at is None


@pytest.mark.req("REQ-05")
def test_validate_url_blocked_ranges():
    from job_scheduler_mcp.k8s.validation import validate_url
    settings = _env()
    for url in [
        "http://127.0.0.1/", "http://10.0.0.5/", "http://172.16.0.1/", "http://192.168.1.1/",
        "http://100.64.1.1/", "http://169.254.169.254/", "http://0.0.0.0/", "http://[::1]/",
        "ftp://example.com/",
    ]:
        with pytest.raises(Exception):
            validate_url(url, settings)


@pytest.mark.req("REQ-05")
def test_validate_url_allowed():
    from job_scheduler_mcp.k8s.validation import validate_url
    settings = _env()
    validate_url("http://example.com/x", settings)
    validate_url("https://a.b.c/path?x=1", settings)


@pytest.mark.req("REQ-05")
def test_validate_url_allowlist_suffix_only():
    from job_scheduler_mcp.k8s.validation import validate_url
    settings = _env(ALLOWED_HOSTS="*.example.com")
    validate_url("http://api.example.com/", settings)
    with pytest.raises(Exception):
        validate_url("http://example.com/", settings)


@pytest.mark.req("REQ-05")
def test_validate_url_private_allowed_when_enabled():
    from job_scheduler_mcp.k8s.validation import validate_url
    settings = _env(ALLOW_PRIVATE_NETS="true")
    validate_url("http://127.0.0.1/", settings)
    validate_url("http://10.0.0.5/", settings)
    with pytest.raises(Exception):
        validate_url("http://169.254.169.254/", settings)


@pytest.mark.req("REQ-05")
def test_validate_url_invalid_host_syntax():
    from job_scheduler_mcp.k8s.validation import validate_url
    settings = _env()
    with pytest.raises(Exception):
        validate_url("http://", settings)
    with pytest.raises(Exception):
        validate_url("http://?x=1", settings)
