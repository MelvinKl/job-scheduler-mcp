#!/usr/bin/env python3
"""Runner: executes a k8s Job payload (a list of HTTP API and/or MCP tool calls).

Single file, no package of its own. Env contract (JSM-2):
  JOB_SPEC (required, JSON): {"fail_fast": bool, "steps": [step, ...]}
  JOB_NAME, STEP_TIMEOUT_SECONDS, CAPTURE_MAX_BYTES,
  RESULT_ENDPOINT, RESULT_TOKEN, POD_NAME, POD_NAMESPACE

Outputcontract:
  stdout: one progress line per step, then a final line RESULT_JSON=<result>
  stderr: RUNNER_ERROR <reason> on a spec error (exit 2)
Exit codes: 0 all ok, 1 any step failed, 2 spec error, 3 internal error.
"""
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import httpx
from mcp import ClientSession
try:
    from mcp.client.streamable_http import streamable_http_client as streamablehttp_client
except ImportError:  # older mcp
    from mcp.client.streamable_http import streamablehttp_client

DEFAULT_STEP_TIMEOUT = 1800.0
DEFAULT_CAPTURE_MAX_BYTES = 65536
MAX_STEPS = 10
API_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
REDIRECT_STATUS_MAX = 400  # fail_on_status default
RETRIED_POLL_SLEEPS = (2.0, 5.0, 10.0)

_SECRET_HEADER = re.compile(r"(authorization|proxy-authorization|cookie)", re.IGNORECASE)


class SpecError(Exception):
    pass


def _env_str(name, default=""):
    v = os.environ.get(name)
    return v if v is not None else default


def _env_int(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        v = int(raw)
    except ValueError:
        raise SpecError(f"{name} must be an integer, got {raw!r}")
    if v <= 0:
        raise SpecError(f"{name} must be > 0, got {v}")
    return v


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_str_dict(v, what, what_label):
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise SpecError(f"{what_label}: {what} must be an object, got {type(v).__name__}")
    out = {}
    for k, val in v.items():
        if not isinstance(k, str) or not isinstance(val, str):
            raise SpecError(f"{what_label}: {what} values must be strings ({k!r}: {type(val).__name__})")
        out[k] = val
    return out


def _validate_step(i, st):
    label = f"step {i}"
    if not isinstance(st, dict):
        raise SpecError(f"{label}: must be an object, got {type(st).__name__}")
    t = st.get("type")
    if t not in ("api", "mcp"):
        raise SpecError(f"{label}: unknown type {t!r}")
    name = st.get("name")
    if name is not None and (not isinstance(name, str) or len(name) > 64):
        raise SpecError(f"{label}: name must be a string of at most 64 chars")
    url = st.get("url")
    if not isinstance(url, str) or not url:
        raise SpecError(f"{label}: url must be a non-empty string")
    timeout_seconds = st.get("timeout_seconds")
    if timeout_seconds is not None:
        if not _is_number(timeout_seconds) or timeout_seconds <= 0:
            raise SpecError(f"{label}: timeout_seconds must be a positive number")
    headers = _check_str_dict(st.get("headers"), "headers", label)
    if t == "api":
        method = st.get("method", "GET")
        if not isinstance(method, str) or method.upper() not in API_METHODS:
            raise SpecError(f"{label}: method must be one of GET/POST/PUT/PATCH/DELETE, got {method!r}")
        method = method.upper()
        query = _check_str_dict(st.get("query"), "query", label)
        body = st.get("body")
        try:
            json.dumps(body)  # must stay JSON-serializable
        except (TypeError, ValueError):
            raise SpecError(f"{label}: body is not JSON-serializable")
        fail_on_status = st.get("fail_on_status", 400)
        if not isinstance(fail_on_status, int) or isinstance(fail_on_status, bool):
            raise SpecError(f"{label}: fail_on_status must be an integer")
        if not (100 <= fail_on_status <= 599):
            raise SpecError(f"{label}: fail_on_status must be between 100 and 599")
        return {"type": "api", "name": name, "method": method, "url": url,
                "headers": headers, "query": query, "body": body,
                "timeout_seconds": timeout_seconds, "fail_on_status": fail_on_status}
    # mcp
    tool = st.get("tool")
    if not isinstance(tool, str) or not tool:
        raise SpecError(f"{label}: tool must be a non-empty string")
    if len(tool) > 128:
        raise SpecError(f"{label}: tool must be at most 128 chars")
    arguments = st.get("arguments", {})
    if not isinstance(arguments, dict):
        raise SpecError(f"{label}: arguments must be an object")
    try:
        json.dumps(arguments)
    except (TypeError, ValueError):
        raise SpecError(f"{label}: arguments are not JSON-serializable")
    return {"type": "mcp", "name": name, "url": url, "tool": tool,
            "arguments": arguments, "headers": headers,
            "timeout_seconds": timeout_seconds}


def load_spec():
    raw = os.environ.get("JOB_SPEC")
    if raw is None:
        raise SpecError("JOB_SPEC is required")
    try:
        spec = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SpecError(f"JOB_SPEC is not valid JSON: {e}")
    if not isinstance(spec, dict):
        raise SpecError("JOB_SPEC must be a JSON object")
    fail_fast = spec.get("fail_fast", True)
    if not isinstance(fail_fast, bool):
        raise SpecError(f"fail_fast must be a boolean, got {type(fail_fast).__name__}")
    steps_raw = spec.get("steps")
    if not isinstance(steps_raw, list) or len(steps_raw) == 0:
        raise SpecError("steps must be a non-empty list")
    if len(steps_raw) > MAX_STEPS:
        raise SpecError(f"steps must contain at most {MAX_STEPS} items, got {len(steps_raw)}")
    steps = [_validate_step(i, st) for i, st in enumerate(steps_raw, 1)]
    return {"fail_fast": fail_fast, "steps": steps}


def _redact_headers(headers):
    out = {}
    for k, v in headers.items():
        key = str(k)
        if _SECRET_HEADER.search(key):
            out[key] = "REDACTED"
        else:
            out[key] = str(v)
    return out


def _capture_text(raw_bytes, max_bytes):
    """Truncate (bytes) and decode text. Returns (text, truncated)."""
    truncated = False
    if len(raw_bytes) > max_bytes:
        raw_bytes = raw_bytes[:max_bytes]
        truncated = True
    return raw_bytes.decode("utf-8", "replace"), truncated


def _is_text_type(content_type):
    ct = (content_type or "").lower()
    return ("text/" in ct) or ("json" in ct) or ("xml" in ct)


async def run_api_step(step, max_bytes):
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=step.get("timeout_seconds") or _STEP_TIMEOUT_SECONDS,
        ) as client:
            resp = await client.request(
                step["method"], step["url"],
                headers=step["headers"],
                params=step["query"] or None,
                json=step["body"] if step["body"] is not None else None,
            )
        duration_ms = int((time.monotonic() - start) * 1000)
        content_type = resp.headers.get("content-type") or ""
        byte_len = len(resp.content)
        if _is_text_type(content_type):
            text, truncated = _capture_text(resp.content, max_bytes)
            body = text
        else:
            body = {"note": f"{byte_len} bytes, {content_type or 'unknown'}"}
            truncated = False
        capture = {
            "http_status": resp.status_code,
            "headers": _redact_headers(resp.headers),
            "body": body,
            "truncated": truncated,
        }
        ok = resp.status_code < step["fail_on_status"]
        return {"ok": ok, "duration_ms": duration_ms, "capture": capture, "bytes": byte_len,
                "error": None if ok else f"status {resp.status_code}",
                "status": resp.status_code}
    except Exception as e:
        duration_ms = int((time.monotonic() - start) * 1000)
        return {"ok": False, "duration_ms": duration_ms, "capture": None,
                "bytes": 0, "error": f"{type(e).__name__}: {e}", "status": None}


async def run_mcp_step(step, max_bytes):
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(
            headers=step["headers"] or {},
            timeout=step.get("timeout_seconds") or _STEP_TIMEOUT_SECONDS,
        ) as http_client:
            async with streamablehttp_client(step["url"], http_client=http_client) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    res = await session.call_tool(step["tool"], step["arguments"] or {})
        duration_ms = int((time.monotonic() - start) * 1000)
        is_error = bool(res.isError)
        if res.structuredContent is not None:
            capture = res.structuredContent
        else:
            blocks = []
            for block in res.content or []:
                btype = getattr(block, "type", None)
                if btype == "text":
                    blocks.append(block.text)
                elif btype == "image":
                    blocks.append(f"<image {len(getattr(block, 'data', b''))} bytes>")
                elif btype == "resource":
                    blocks.append(f"<resource {getattr(block, 'uri', 'unknown')}>")
                else:
                    blocks.append(str(block))
            capture = blocks
        serialized = json.dumps(capture, default=str)
        if len(serialized) > max_bytes:
            capture = serialized[:max_bytes].rstrip()  # truncated to CAPTURE_MAX_BYTES
            truncated = True
        else:
            truncated = False
        capture_bytes = len(json.dumps(capture, default=str).encode("utf-8", "replace"))
        ok = not is_error
        return {"ok": ok, "duration_ms": duration_ms,
                "capture": {"is_error": is_error, "result": capture, "truncated": truncated},
                "bytes": capture_bytes,
                "error": None if ok else "tool reported error",
                "status": "ok" if ok else "error"}
    except Exception as e:
        duration_ms = int((time.monotonic() - start) * 1000)
        return {"ok": False, "duration_ms": duration_ms, "capture": None,
                "bytes": 0, "error": f"{type(e).__name__}: {e}", "status": None}


async def run_step(step, max_bytes):
    if step["type"] == "api":
        return await run_api_step(step, max_bytes)
    return await run_mcp_step(step, max_bytes)


async def execute_steps(steps, job_name, max_bytes, fail_fast):
    out = []
    for i, step in enumerate(steps, 1):
        eff = step.get("timeout_seconds") or _STEP_TIMEOUT_SECONDS
        start = time.monotonic()
        try:
            async with asyncio.timeout(eff):
                outcome = await run_step(step, max_bytes)
        except TimeoutError:
            outcome = {"ok": False, "duration_ms": int((time.monotonic() - start) * 1000),
                       "capture": None, "bytes": 0,
                       "error": f"TimeoutException: step timed out after {eff}s",
                       "status": None}
        i_class = step["type"]
        target = step.get("method") if i_class == "api" else step.get("tool")
        ms = outcome["duration_ms"]
        bytes_ = outcome["bytes"]
        status = outcome.get("status")
        if status is None:
            status_disp = "error"
        else:
            status_disp = status if isinstance(status, int) else status
        if outcome["ok"]:
            reason = None
        elif outcome.get("error"):
            reason = outcome["error"]
        elif isinstance(status, int):
            reason = f"status {status}"
        else:
            reason = str(status)
        line = (f"[job {job_name} step {i}/{len(steps)}] {i_class} {target} {step['url']} "
                f"-> {status_disp} ({bytes_} bytes, {ms} ms)")
        if outcome["ok"]:
            line += " OK"
        else:
            line += f" FAILED ({reason})"
        print(line, flush=True)
        step_result = {"index": i, "type": i_class, "name": step.get("name"),
                       "ok": outcome["ok"], "duration_ms": ms}
        if i_class == "api":
            cap = outcome.get("capture")
            if cap:
                step_result["api"] = {"http_status": cap.get("http_status"),
                                      "headers": cap.get("headers", {}),
                                      "body": cap.get("body"),
                                      "truncated": cap.get("truncated", False)}
            if outcome.get("error"):
                step_result["error"] = outcome["error"]
        else:
            cap = outcome.get("capture")
            if cap:
                step_result["mcp"] = cap
            if outcome.get("error"):
                step_result["error"] = outcome["error"]
        out.append(step_result)
        if not outcome["ok"] and fail_fast:
            return out, False
    return out, all(s["ok"] for s in out)


def _rfc3339_z():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def _print_result_json(result):
    try:
        line = json.dumps(result, default=str)
    except Exception:
        line = "{}"
    try:
        print(f"RESULT_JSON={line}", flush=True)
    except Exception:
        pass


_STEP_TIMEOUT_SECONDS = DEFAULT_STEP_TIMEOUT


async def post_result(endpoint, token, payload):
    endpoint = endpoint.rstrip("/")
    url = endpoint + "/api/results"
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last_err = None
    for attempt in range(1, 4):
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, json=payload, headers=headers)
            print(f"POST /api/results attempt {attempt}: HTTP {resp.status_code}", flush=True)
            if resp.status_code < 400:
                return True
            last_err = f"HTTP {resp.status_code}"
        except Exception as e:
            print(f"POST /api/results attempt {attempt}: {type(e).__name__}: {e}", flush=True)
            last_err = f"{type(e).__name__}: {e}"
        if attempt < 3:
            await asyncio.sleep(RETRIED_POLL_SLEEPS[attempt - 1])
    print(f"POST /api/results: giving up after 3 attempts ({last_err})", flush=True)
    return False


async def amain():
    global _STEP_TIMEOUT_SECONDS
    job_name = _env_str("JOB_NAME")
    pod_name = _env_str("POD_NAME")
    pod_namespace = _env_str("POD_NAMESPACE")
    fail_fast = True
    steps = []
    try:
        step_timeout = _env_int("STEP_TIMEOUT_SECONDS", DEFAULT_STEP_TIMEOUT)
        _STEP_TIMEOUT_SECONDS = float(step_timeout)
        capture_max = _env_int("CAPTURE_MAX_BYTES", DEFAULT_CAPTURE_MAX_BYTES)
        spec = load_spec()
        fail_fast = spec["fail_fast"]
        steps = spec["steps"]
    except SpecError as e:
        print(f"RUNNER_ERROR {e}", file=sys.stderr, flush=True)
        return 2

    result = {
        "pod": pod_name,
        "namespace": pod_namespace,
        "job": pod_name.rsplit("-", 1)[0] if pod_name else "",
        "logical_name": job_name,
        "exit": 1,
        "finished_at": _rfc3339_z(),
        "steps": [],
    }
    code = 1
    try:
        step_results, all_ok = await execute_steps(steps, job_name, capture_max, fail_fast)
        result["steps"] = step_results
        result["exit"] = 0 if all_ok else 1
        code = result["exit"]
    except Exception as e:
        # Unexpected internal error: build/keep the partial result.
        print(f"RUNNER_INTERNAL {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        result["exit"] = 1
        code = 3

    endpoint = _env_str("RESULT_ENDPOINT")
    if endpoint:
        payload = {"job": result["job"], "namespace": result["namespace"],
                   "pod": result["pod"], "result": result}
        try:
            await post_result(endpoint, _env_str("RESULT_TOKEN"), payload)
        except Exception:
            pass  # non-fatal (still falls through to RESULT_JSON)
    _print_result_json(result)
    return code


def main():
    try:
        return asyncio.run(amain())
    except Exception as e:
        # Last-resort guard: keep the JSON line from being lost.
        try:
            print(f"RUNNER_INTERNAL {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            _print_result_json({"pod": _env_str("POD_NAME"),
                                "namespace": _env_str("POD_NAMESPACE"),
                                "job": _env_str("POD_NAME").rsplit("-", 1)[0] if _env_str("POD_NAME") else "",
                                "logical_name": _env_str("JOB_NAME"),
                                "exit": 1, "finished_at": _rfc3339_z(), "steps": []})
        except Exception:
            pass
        return 3


if __name__ == "__main__":
    sys.exit(main())
