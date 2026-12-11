import os
import pytest


def _settings(monkeypatch, **env):
    from job_scheduler_mcp.config import Settings
    for k in list(os.environ):
        if k.startswith(("NAMESPACE=",)) or k.split("=")[0].startswith(("NAMESPACE", "K8S_", "MCP_", "SERVER_", "CRON_", "SCHEDULER_", "RUNNER_", "MY_", "RESULT_", "DEFAULT_", "MAX_", "CAPTURE_", "PAYLOAD_", "ALLOWED_", "ALLOW_", "LOG_", "METRICS_")):
            monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    return Settings()


def test_defaults(monkeypatch):
    from job_scheduler_mcp.config import Settings
    s = _settings(monkeypatch, NAMESPACE="default")
    assert s.NAMESPACE == "default"
    assert s.MCP_HTTP_PORT == 8080
    assert s.MCP_HTTP_HOST == "0.0.0.0"
    assert s.SERVER_TIMEZONE == "UTC"
    assert s.CRON_CONCURRENCY_POLICY == "Forbid"
    assert s.SCHEDULER_TICK_SECONDS == 10.0
    assert s.SCHEDULER_ENABLED is True
    assert s.DEFAULT_TTL_SECONDS == 604800
    assert s.DEFAULT_BACKOFF_LIMIT == 0
    assert s.MAX_STEPS == 10
    assert s.MAX_STEP_TIMEOUT_SECONDS == 3600
    assert s.LOG_LEVEL == "INFO"
    assert s.LOG_JSON is True
    assert s.METRICS_ENABLED is True
    assert s.DEFAULT_ACTIVE_DEADLINE_SECONDS == ""


def test_env_overrides(monkeypatch):
    from job_scheduler_mcp.config import Settings
    s = _settings(monkeypatch, NAMESPACE="ns-x", MCP_HTTP_PORT="9090", SCHEDULER_TICK_SECONDS="2.5", CRON_CONCURRENCY_POLICY="Allow")
    assert s.NAMESPACE == "ns-x"
    assert s.MCP_HTTP_PORT == 9090
    assert s.SCHEDULER_TICK_SECONDS == 2.5
    assert s.CRON_CONCURRENCY_POLICY == "Allow"


def test_missing_namespace_raises(monkeypatch):
    for k in list(os.environ):
        if k.startswith(("NAMESPACE", "K8S_", "MCP_", "SERVER_", "CRON_", "SCHEDULER_", "RUNNER_", "MY_", "RESULT_", "DEFAULT_", "MAX_", "CAPTURE_", "PAYLOAD_", "ALLOWED_", "ALLOW_", "LOG_", "METRICS_")):
            monkeypatch.delenv(k, raising=False)
    from job_scheduler_mcp.config import Settings
    with pytest.raises(Exception):
        Settings()


def test_bad_timezone_raises(monkeypatch):
    from job_scheduler_mcp.config import Settings
    with pytest.raises(Exception):
        _settings(monkeypatch, NAMESPACE="default", SERVER_TIMEZONE="Not/AZone")


def test_deadline_validation(monkeypatch):
    s = _settings(monkeypatch, NAMESPACE="default", DEFAULT_ACTIVE_DEADLINE_SECONDS="3600")
    assert s.deadline_seconds() == 3600
    s = _settings(monkeypatch, NAMESPACE="default", DEFAULT_ACTIVE_DEADLINE_SECONDS="")
    assert s.deadline_seconds() is None
    with pytest.raises(Exception):
        _settings(monkeypatch, NAMESPACE="default", DEFAULT_ACTIVE_DEADLINE_SECONDS="5")


def test_allowed_hosts_list(monkeypatch):
    s = _settings(monkeypatch, NAMESPACE="default", ALLOWED_HOSTS="example.com, *.foo.org , BAR.baz")
    assert s.allowed_hosts_list == ["example.com", "*.foo.org", "bar.baz"]
