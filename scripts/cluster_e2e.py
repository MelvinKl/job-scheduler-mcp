#!/usr/bin/env python3
"""End-to-end verification for the deployed job-scheduler-mcp server.

Spins a real MCP client against the live server and runs the C1-C11 checks
from PLAN.md (JSM-10). Configure via env:
  E2E_BASE_URL=http://localhost:8080   (default)
  E2E_TOKEN=<bearer token>
  E2E_WORKAEND=httpbingo.org ... (not needed)

Usage (on the box with network access to the port-forward):
  E2E_TOKEN=... uv run python scripts/cluster_e2e.py
"""
import asyncio
import json
import os
import sys

BASE = os.environ.get("E2E_BASE_URL", "http://localhost:8080")
TOKEN = os.environ.get("E2E_TOKEN", "")
assert TOKEN, "E2E_TOKEN is required"

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

results = {}


def record(check, ok, detail=""):
    results[check] = (ok, detail)
    print(f"[{'PASS' if ok else 'FAIL'}] {check}: {detail}")


async def http(method, url, headers=None, json=None):
    async with httpx.AsyncClient(timeout=60, follow_redirects=False) as c:
        r = await c.request(method, url, headers=headers, json=json)
        return r


async def mcp_session(token=None, host_header="localhost"):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    headers["Host"] = host_header
    transport = streamablehttp_client(f"{BASE}/mcp", headers=headers)
    ctx = await transport.__aenter__()
    read, write = ctx[0], ctx[1]
    session = ClientSession(read, write)
    await session.__aenter__()
    await session.initialize()
    return session, ctx, transport


async def call_tool(session, name, args):
    r = await session.call_tool(name, args)
    text = ""
    for item in r.content or []:
        if hasattr(item, "text"):
            text += item.text
    try:
        return json.loads(text)
    except Exception:
        return text


async def mcp_all_tools():
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{BASE}/healthz")
        return r.status_code


async def main():
    # C1: healthz 200 + list_tools == 10 tools
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{BASE}/healthz")
        live_health = r.status_code == 200
    sess, ctx, transport = await mcp_session(TOKEN)
    tools = await sess.list_tools()
    tool_names = sorted(t.name for t in tools.tools)
    expected = sorted([
        "list_jobs", "create_job", "get_job", "delete_job", "trigger_job",
        "pause_job", "resume_job", "list_runs", "get_run", "get_overview",
    ])
    record("C1 healthz + 10 tools", live_health and tool_names == expected,
           f"healthz={r.status_code}, tools={len(tool_names)}")
    await sess.__aexit__(None, None, None)
    await transport.__aexit__(None, None, None)

    # C2: initialize without token → 401; with token → OK
    transport = streamablehttp_client(f"{BASE}/mcp", headers={"Host": "localhost"})
    ctx = None
    try:
        ctx = await transport.__aenter__()
        session = ClientSession(ctx[0], ctx[1])
        await session.__aenter__()
        await session.initialize()
        record("C2 no-token initialize → 401", False, "unexpectedly succeeded")
        await session.__aexit__(None, None, None)
    except Exception as e:
        record("C2 no-token initialize → 401", True, f"rejected ({type(e).__name__})")
    finally:
        if ctx is not None:
            await transport.__aexit__(None, None, None)

    sess, ctx, transport = await mcp_session(TOKEN)
    tools = await sess.list_tools()
    record("C2 with-token initialize", tools.tools is not None and len(tools.tools) == 10,
           f"tools={len(tools.tools)}")

    # C3: create_job now + poll get_job
    out = await call_tool(sess, "create_job", {
        "name": "e2e-now",
        "trigger": {"type": "now"},
        "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/headers"}]},
    })
    assert isinstance(out, dict), out
    deadline = asyncio.get_event_loop().time() + 60
    final = None
    while asyncio.get_event_loop().time() < deadline:
        g = await call_tool(sess, "get_job", {"id": "job/e2e-now"})
        if isinstance(g, dict) and g.get("state") in ("succeeded", "failed"):
            final = g
            break
        await asyncio.sleep(5)
    ok = final and final.get("state") == "succeeded" and final.get("result") and final["result"].get("result")
    record("C3 create_job now → succeeded with result", bool(ok),
           f"state={final.get('state') if isinstance(final, dict) else final}, result={bool(final.get('result')) if isinstance(final, dict) else False}")

    # C4: create_job mcp step (the runner calls back into this server's MCP endpoint)
    svc = "http://job-scheduler:8080"  # in-cluster service name
    out = await call_tool(sess, "create_job", {
        "name": "e2e-mcp",
        "trigger": {"type": "now"},
        "payload": {"steps": [{"type": "mcp", "url": f"{svc}/mcp", "tool": "get_overview",
                              "arguments": {},
                              "headers": {"Authorization": f"Bearer {TOKEN}"}}]},
    })
    assert isinstance(out, dict)
    deadline = asyncio.get_event_loop().time() + 60
    final = None
    while asyncio.get_event_loop().time() < deadline:
        g = await call_tool(sess, "get_job", {"id": "job/e2e-mcp"})
        if isinstance(g, dict) and g.get("state") in ("succeeded", "failed"):
            final = g
            break
        await asyncio.sleep(5)
    r = (final or {}).get("result") or {}
    r = (r.get("result") or r) if isinstance(r, dict) else {}
    try:
        steps = r.get("steps") if isinstance(r, dict) else None
        mcp_ok = isinstance(steps, list) and steps and steps[0].get("ok") is True and str(steps[0].get("outcome") or "")
    except Exception:
        mcp_ok = False
    record("C4 mcp-step job succeeds + get_overview JSON captured", bool(final and final.get("state") == "succeeded" and mcp_ok),
           f"state={final.get('state') if isinstance(final, dict) else final}, mcp_ok={mcp_ok}")

    # C5: at +2min
    at = None
    from datetime import datetime, timedelta, timezone
    at = (datetime.now(timezone.utc) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = await call_tool(sess, "create_job", {
        "name": "e2e-at",
        "trigger": {"type": "at", "at": at},
        "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/get"}]},
    })
    assert isinstance(out, dict) and out.get("state") == "scheduled", out
    listed = await call_tool(sess, "list_jobs", {"kind": "job", "include_finished": True})
    scheduled_present = any(j.get("name") == "e2e-at" and j.get("state") == "scheduled" for j in (listed or {}).get("jobs", []))
    deadline = asyncio.get_event_loop().time() + 200
    final5 = None
    while asyncio.get_event_loop().time() < deadline:
        g = await call_tool(sess, "get_job", {"id": "job/e2e-at"})
        if isinstance(g, dict) and g.get("state") in ("succeeded", "failed"):
            final5 = g
            break
        await asyncio.sleep(10)
    started_within = False
    if isinstance(final5, dict) and final5.get("started_at") and out.get("next_start"):
        try:
            s = final5["started_at"]
            n = out["next_start"]
            if isinstance(s, str) and isinstance(n, str):
                from dateutil.parser import parse as dparse
                delta = (dparse(s) - dparse(n)).total_seconds()
                started_within = -60 < delta < 120
        except Exception:
            started_within = False
    record("C5 at+2min → unsuspended on time", bool(scheduled_present and final5 and final5.get("state") == "succeeded" and started_within),
           f"scheduled={scheduled_present}, state={final5.get('state') if isinstance(final5, dict) else final5}, started_within={started_within}")

    # C6: cron * * * * *
    out = await call_tool(sess, "create_job", {
        "name": "e2e-cron",
        "trigger": {"type": "cron", "cron": "* * * * *", "timezone": "Europe/Berlin"},
        "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/get"}]},
    })
    out_ok = isinstance(out, dict) and out.get("state") == "active"
    deadline = asyncio.get_event_loop().time() + 150
    runs = []
    while asyncio.get_event_loop().time() < deadline:
        out_runs = await call_tool(sess, "list_runs", {"job_id": "cron/e2e-cron", "limit": 10})
        runs = (out_runs or {}).get("runs") or []
        all_ok = len(runs) >= 2 and all((r.get("state") == "succeeded") for r in runs[:2])
        if all_ok:
            break
        await asyncio.sleep(15)
    record("C6 cron active + ≥2 terminal-success runs", bool(out_ok and len(runs) >= 2 and all((r.get("state") == "succeeded" for r in runs[:2]))),
           f"state_in_out={out.get('state') if isinstance(out, dict) else out}, runs={len(runs)}")

    # C7: trigger cron → manual run
    out = await call_tool(sess, "trigger_job", {"id": "cron/e2e-cron"})
    runs = (await call_tool(sess, "list_runs", {"job_id": "cron/e2e-cron", "limit": 5}) or {}).get("runs") or []
    manual_seen = any(r.get("manual") for r in runs)
    record("C7 trigger cron → manual run", bool(manual_seen),
           f"manual={manual_seen}, runs={len(runs)}")

    # C8: SSRF guard — metadata + cluster URL both rejected
    rej1 = rej2 = False
    try:
        await call_tool(sess, "create_job", {
            "name": "e2e-ssrf1", "trigger": {"type": "now"},
            "payload": {"steps": [{"type": "api", "method": "GET", "url": "http://169.254.169.254/latest/meta-data/"}]},
        })
    except Exception as e:
        rej1 = "169.254.169.254" in str(e) or "metadata" in str(e).lower() or "private" in str(e).lower()
    try:
        await call_tool(sess, "create_job", {
            "name": "e2e-ssrf2", "trigger": {"type": "now"},
            "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://kubernetes.default.svc/api"}]},
        })
    except Exception as e:
        rej2 = "private" in str(e).lower() or "internal" in str(e).lower() or "blocked" in str(e).lower() or "169.254" in str(e)
    record("C8 SSRF guard rejects metadata + cluster URLs", bool(rej1 and rej2),
           f"metadata_rejected={rej1}, svc_rejected={rej2}")

    # C9: failure path → failed
    out = await call_tool(sess, "create_job", {
        "name": "e2e-fail",
        "trigger": {"type": "now"},
        "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/status/500"}]},
    })
    assert isinstance(out, dict)
    deadline = asyncio.get_event_loop().time() + 60
    final = None
    while asyncio.get_event_loop().time() < deadline:
        g = await call_tool(sess, "get_job", {"id": "job/e2e-fail"})
        if isinstance(g, dict) and g.get("state") in ("succeeded", "failed"):
            final = g
            break
        await asyncio.sleep(5)
    record("C9 failure path → failed with result", bool(final and final.get("state") == "failed" and final.get("result")),
           f"state={final.get('state') if isinstance(final, dict) else final}, result={bool(final.get('result')) if isinstance(final, dict) else False}")

    # C10: cleanup
    cleaned = True
    for jid in ["job/e2e-now", "job/e2e-at", "job/e2e-fail", "cron/e2e-cron"]:
        try:
            await call_tool(sess, "delete_job", {"id": jid})
        except Exception as e:
            cleaned = False
            print(f"  delete failed for {jid}: {e}")
    listed = await call_tool(sess, "list_jobs", {"kind": "all", "include_finished": True})
    remaining = [j for j in (listed or {}).get("jobs", []) if j.get("name", "").startswith("e2e-")]
    record("C10 cleanup", bool(cleaned and not remaining), f"remaining={[j.get('name') for j in remaining]}")

    # C11: observability — metrics via /metrics
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{BASE}/metrics")
        metrics_body = r.text
    record("C11 metrics endpoint", "jsm_jobs_total" in metrics_body and "jsm_results_posts_total" in metrics_body,
           f"metrics_status={r.status_code}")

    await sess.__aexit__(None, None, None)
    await transport.__aexit__(None, None, None)

    print("\n===== SUMMARY =====")
    failed = [k for k, (ok, _) in results.items() if not ok]
    for k, (ok, detail) in results.items():
        print(f"  [{'PASS' if ok else 'FAIL'}] {k}")
    print(f"\n{len(results) - len(failed)}/{len(results)} checks PASS")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
