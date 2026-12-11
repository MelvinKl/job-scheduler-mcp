import os
import sys
import socket
import threading
import time

import pytest

# Make both the src layout and the mocks package importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def fake_server():
    """Start the in-process fake k8s API on an ephemeral port."""
    from mocks.fake_k8s import _spawn_server
    port = _free_port()
    os.environ.setdefault("FAKE_SUCCESS_DELAY", "0.3")
    os.environ.setdefault("FAKE_CRON_INTERVAL", "1000")  # slow for tests
    server = _spawn_server("127.0.0.1", port)
    yield {"port": port, "base_url": f"http://127.0.0.1:{port}", "server": server}
    server.shutdown()
    server.server_close()


@pytest.fixture
def fake_env(fake_server, monkeypatch):
    monkeypatch.setenv("NAMESPACE", "default")
    monkeypatch.setenv("K8S_API_URL", fake_server["base_url"])
    monkeypatch.setenv("K8S_API_TOKEN", "dummy-token")
    monkeypatch.setenv("RUNNER_IMAGE", "job-scheduler-mcp-runner:local")
    monkeypatch.setenv("SERVER_TIMEZONE", "Europe/Berlin")
    monkeypatch.setenv("SCHEDULER_TICK_SECONDS", "1")
    return fake_server


@pytest.fixture
def settings(fake_env):
    from job_scheduler_mcp.config import Settings
    return Settings()


@pytest.fixture
def client(settings):
    from job_scheduler_mcp.k8s.client import K8sClient
    return K8sClient(settings)
