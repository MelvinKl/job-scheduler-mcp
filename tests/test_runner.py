"""Subprocess tests for the runner (JSM-2).

Fixtures run in-process:
  (a) mock target: stdlib http.server in a thread on 127.0.0.1:9100
  (b) mock MCP server: FastMCP app via mcp.streamable_http_app() + uvicorn in a thread on 127.0.0.1:9101
  (c) result sink: /api/results handler on the mock target recording POSTs (auth-checked)

The runner is executed as a subprocess: [sys.executable, "runner/runner.py"].
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUNNER = REPO / "runner" / "runner.py"
TARGET_PORT = 9100
MCP_PORT = 9101
TARGET = f"http://127.0.0.1:{TARGET_PORT}"
MCP_URL = f"http://127.0.0.1:{MCP_PORT}/mcp"


# ---------- (a) mock target ----------
class MockTargetHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send_json(self, status, obj, ctype="application/json"):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path == "/echo":
            self._send_json(200, {"method": "GET", "path": "/echo",
                                  "content-type": None, "body": None})
        elif path == "/big":
            body = b"x" * (1024 * 1024 + 17)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/sleep":
            qs = urllib.parse.parse_qs(parsed.query)
            sec = min(float(qs.get("sec", ["0"])[0]), 30)
            time.sleep(sec)
            self._send_json(200, {"slept": sec})
        elif path.startswith("/status/"):
            try:
                code = int(path.split("/")[-1])
            except ValueError:
                code = 500
            self._send_json(code, {"status": code})
        elif path == "/api/results":
            self._send_json(405, {"error": "method not allowed"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        body = self._read_body()
        if path == "/echo":
            content_type = self.headers.get("Content-Type", "")
            text = body.decode("utf-8", "replace")
            try:
                parsed_body = json.loads(text)
            except Exception:
                parsed_body = text
            self._send_json(200, {"method": "POST", "path": "/echo",
                                  "content-type": content_type, "body": parsed_body})
        elif path == "/api/results":
            auth = self.headers.get("Authorization")
            record = {"auth": auth, "raw_len": len(body), "json": None, "endpoint_path": "/api/results"}
            try:
                record["json"] = json.loads(body.decode("utf-8", "replace"))
            except Exception:
                record["json"] = None
            expected = getattr(self.server, "expected_token", None)
            if expected is not None and auth != f"Bearer {expected}":
                record["accepted"] = False
                self._send_json(401, {"error": "unauthorized"})
                return
            record["accepted"] = True
            self.server.sink_records.append(record)
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"error": "not found"})


@pytest.fixture(scope="session")
def mock_target():
    server = ThreadingHTTPServer(("127.0.0.1", TARGET_PORT), MockTargetHandler)
    server.sink_records = []
    server.expected_token = None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    thread.join(timeout=5)


# ---------- (b) mock MCP server ----------
@pytest.fixture(scope="session")
def mock_mcp():
    from mcp.server.fastmcp import FastMCP
    import uvicorn

    mcp_app = FastMCP("mock-runner")

    @mcp_app.tool()
    def echo(text: str) -> str:
        return f"echo: {text}"

    @mcp_app.tool()
    def boom() -> str:
        raise RuntimeError("boom-failure")

    app = mcp_app.streamable_http_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=MCP_PORT,
                            log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("mock MCP server failed to start")
    yield MCP_URL
    server.should_exit = True
    thread.join(timeout=5)


# ---------- subprocess runner ----------
def run_runner(spec_dict, env_extra=None, timeout=60):
    env = dict(os.environ)
    env["JOB_SPEC"] = json.dumps(spec_dict)
    env["JOB_NAME"] = "test-job"
    env["POD_NAME"] = "job-test-job-abcde"
    env["POD_NAMESPACE"] = "test-ns"
    env.pop("RESULT_ENDPOINT", None)
    env.pop("RESULT_TOKEN", None)
    env.pop("STEP_TIMEOUT_SECONDS", None)
    env.pop("CAPTURE_MAX_BYTES", None)
    if env_extra:
        env.update(env_extra)
    result = subprocess.run(
        [sys.executable, str(RUNNER)],
        env=env, capture_output=True, text=True, timeout=timeout,
    )
    return result


def parse_result_json(proc):
    lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT_JSON=")]
    assert lines, f"no RESULT_JSON line in stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    return json.loads(lines[-1][len("RESULT_JSON="):])


def ok_spec():
    return {"fail_fast": True, "steps": [
        {"type": "api", "method": "POST", "url": f"{TARGET}/echo",
         "headers": {"Content-Type": "application/json"},
         "body": {"hello": "world"}}
    ]}


def test_a_api_echo(mock_target):
    proc = run_runner(ok_spec())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    assert result["job"] == "job-test-job"
    assert result["namespace"] == "test-ns"
    assert result["pod"] == "job-test-job-abcde"
    assert result["logical_name"] == "test-job"
    assert result["exit"] == 0
    assert len(result["steps"]) == 1
    step = result["steps"][0]
    assert step["ok"] is True
    assert step["api"]["http_status"] == 200
    body = json.loads(step["api"]["body"])
    assert body["method"] == "POST"
    assert body["path"] == "/echo"
    assert body["body"] == {"hello": "world"}
    assert step["api"]["truncated"] is False


def test_b_api_status_500(mock_target):
    spec = {"fail_fast": True, "steps": [
        {"type": "api", "method": "GET", "url": f"{TARGET}/status/500"}
    ]}
    proc = run_runner(spec)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    step = result["steps"][0]
    assert step["ok"] is False
    assert step["api"]["http_status"] == 500


def test_c_fail_fast_stops(mock_target):
    spec = {"fail_fast": True, "steps": [
        {"type": "api", "method": "GET", "url": f"{TARGET}/status/500"},
        {"type": "api", "method": "GET", "url": f"{TARGET}/echo"},
    ]}
    proc = run_runner(spec)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    assert len(result["steps"]) == 1
    assert result["steps"][0]["ok"] is False


def test_d_fail_fast_false_continues(mock_target):
    spec = {"fail_fast": False, "steps": [
        {"type": "api", "method": "GET", "url": f"{TARGET}/status/500"},
        {"type": "api", "method": "GET", "url": f"{TARGET}/echo"},
    ]}
    proc = run_runner(spec)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    assert len(result["steps"]) == 2
    assert result["steps"][0]["ok"] is False
    assert result["steps"][1]["ok"] is True


def test_e_mcp_echo(mock_mcp):
    spec = {"fail_fast": True, "steps": [
        {"type": "mcp", "url": MCP_URL, "tool": "echo",
         "arguments": {"text": "hi"}}
    ]}
    proc = run_runner(spec)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    step = result["steps"][0]
    assert step["ok"] is True
    assert "echo: hi" in json.dumps(step)


def test_f_mcp_boom(mock_mcp):
    spec = {"fail_fast": True, "steps": [
        {"type": "mcp", "url": MCP_URL, "tool": "boom", "arguments": {}}
    ]}
    proc = run_runner(spec)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    step = result["steps"][0]
    assert step["ok"] is False
    if step.get("mcp"):
        assert step["mcp"]["is_error"] is True


def test_g_invalid_spec(mock_target):
    proc = run_runner({"steps": [{"type": "totally-unknown", "url": f"{TARGET}/echo"}]})
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "RUNNER_ERROR" in proc.stderr


def test_h_result_endpoint(mock_target):
    mock_target.expected_token = "mock-token"
    mock_target.sink_records = []
    spec = ok_spec()
    proc = run_runner(spec, env_extra={"RESULT_ENDPOINT": TARGET, "RESULT_TOKEN": "mock-token"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(mock_target.sink_records) == 1
    record = mock_target.sink_records[0]
    assert record["accepted"] is True
    assert record["auth"] == "Bearer mock-token"
    payload = record["json"]
    assert payload["job"] == "job-test-job"
    assert payload["namespace"] == "test-ns"
    assert payload["pod"] == "job-test-job-abcde"
    assert payload["result"]["logical_name"] == "test-job"
    assert payload["result"]["exit"] == 0
    assert len(payload["result"]["steps"]) == 1


def test_i_big_body_truncation(mock_target):
    spec = {"fail_fast": True, "steps": [
        {"type": "api", "method": "GET", "url": f"{TARGET}/big"}
    ]}
    proc = run_runner(spec, env_extra={"CAPTURE_MAX_BYTES": "1000"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    step = result["steps"][0]
    assert step["ok"] is True
    assert step["api"]["truncated"] is True
    assert len(step["api"]["body"].encode("utf-8")) <= 1000


def test_j_final_line_result_json_parses(mock_target):
    proc = run_runner(ok_spec())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    last_line = proc.stdout.strip().splitlines()[-1]
    assert last_line.startswith("RESULT_JSON=")
    parsed = json.loads(last_line[len("RESULT_JSON="):])
    assert parsed["exit"] == 0
    assert parsed["steps"][0]["ok"] is True
    assert parsed["finished_at"].endswith("Z")


def test_k_api_step_respects_step_timeout(mock_target):
    # A slow target (>5s) must not be cut off by the old hardcoded 5s client
    # timeout — the step's own timeout_seconds governs the request.
    spec = {"fail_fast": True, "steps": [
        {"type": "api", "method": "GET", "url": f"{TARGET}/sleep?sec=6",
         "timeout_seconds": 15}
    ]}
    proc = run_runner(spec, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    assert result["steps"][0]["ok"] is True
    assert result["steps"][0]["duration_ms"] >= 5000


def test_l_api_step_timeout_still_caps_long_steps(mock_target):
    spec = {"fail_fast": True, "steps": [
        {"type": "api", "method": "GET", "url": f"{TARGET}/sleep?sec=6",
         "timeout_seconds": 2}
    ]}
    proc = run_runner(spec, timeout=60)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    result = parse_result_json(proc)
    step = result["steps"][0]
    assert step["ok"] is False
    assert step["duration_ms"] < 10000
