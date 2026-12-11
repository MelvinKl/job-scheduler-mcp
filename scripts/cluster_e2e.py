#!/usr/bin/env python3
"""End-to-end verification for the deployed job-scheduler-mcp server (C1-C11).

Env:
  E2E_BASE_URL  default http://127.0.0.1:8080
  E2E_TOKEN     required bearer token
"""
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
from mcp import ClientSession
try:
    from mcp.client.streamable_http import streamable_http_client as streamablehttp_client
except ImportError:
    from mcp.client.streamable_http import streamablehttp_client

BASE = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:8080")
TOKEN = os.environ.get("E2E_TOKEN", "")
assert TOKEN, "E2E_TOKEN is required"

results = {}


def record(check, ok, detail=""):
    results[check] = (ok, detail)
    print(f"[{'PASS' if ok else 'FAIL'}] {check}: {detail}", flush=True)


@asynccontextmanager
async def mcp_session(token=None, host_header="localhost"):
    headers = {"Host": host_header}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(headers=headers) as http_client:
        async with streamablehttp_client(f"{BASE}/mcp", http_client=http_client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def call_tool(session, name, args):
    r = await session.call_tool(name, args)
    text = ""
    for item in r.content or []:
        if hasattr(item, "text"):
            text += item.text
    if r.isError:
        raise RuntimeError(text or "tool error")
    try:
        return json.loads(text)
    except Exception:
        return text


async def poll(session, name, args, states, timeout=90, interval=5):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        out = await call_tool(session, name, args)
        if isinstance(out, dict) and out.get("state") in states:
            return out
        await asyncio.sleep(interval)
    return None


async def main():
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{BASE}/healthz")
        healthz = r.status_code == 200

    # C2 no-token
    try:
        async with mcp_session(None) as _:
            record("C2 no-token initialize → 401", False, "unexpectedly succeeded")
    except Exception as e:
        record("C2 no-token initialize → 401", True, f"rejected ({type(e).__name__})")

    async with mcp_session(TOKEN) as sess:
        tools = await sess.list_tools()
        tool_names = sorted(t.name for t in tools.tools)
        expected = sorted([
            "list_jobs", "create_job", "get_job", "delete_job", "trigger_job",
            "pause_job", "resume_job", "list_runs", "get_run", "get_overview",
        ])
        record("C1 healthz + 10 tools", healthz and tool_names == expected,
               f"healthz={r.status_code}, tools={len(tool_names)}")
        record("C2 with-token initialize", tools.tools is not None and len(tools.tools) == 10,
               f"tools={len(tools.tools)}")

        # C3
        out = await call_tool(sess, "create_job", {
            "name": "e2e-now",
            "trigger": {"type": "now"},
            "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/headers"}]},
        })
        final = await poll(sess, "get_job", {"id": "job/e2e-now"}, ("succeeded", "failed"), timeout=90)
        ok = bool(final and final.get("state") == "succeeded" and final.get("result"))
        record("C3 now → succeeded with result", ok,
               f"state={final.get('state') if isinstance(final, dict) else final}, result={bool(final.get('result')) if isinstance(final, dict) else False}")

        # C4
        svc = "http://job-scheduler:8080"
        out = await call_tool(sess, "create_job", {
            "name": "e2e-mcp",
            "trigger": {"type": "now"},
            "payload": {"steps": [{"type": "mcp", "url": f"{svc}/mcp", "tool": "get_overview",
                                  "arguments": {},
                                  "headers": {"Authorization": f"Bearer {TOKEN}"}}]},
        })
        final = await poll(sess, "get_job", {"id": "job/e2e-mcp"}, ("succeeded", "failed"), timeout=90)
        mcp_ok = False
        r_obj = (final or {}).get("result") if isinstance(final, dict) else None
        r_obj = (r_obj.get("result") or r_obj) if isinstance(r_obj, dict) else None
        try:
            steps = r_obj.get("steps") if isinstance(r_obj, dict) else None
            mcp_ok = isinstance(steps, list) and steps and steps[0].get("ok") is True
        except Exception:
            mcp_ok = False
        record("C4 mcp-step job succeeds", bool(final and final.get("state") == "succeeded" and mcp_ok),
               f"state={final.get('state') if isinstance(final, dict) else final}, mcp_ok={mcp_ok}")

        # C5
        at = (datetime.now(timezone.utc) + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ")
        out = await call_tool(sess, "create_job", {
            "name": "e2e-at",
            "trigger": {"type": "at", "at": at},
            "payload": {"steps": [{"type": "mcp", "url": f"{svc}/mcp", "tool": "get_overview", "arguments": {},
                                  "headers": {"Authorization": f"Bearer {TOKEN}"}}]},
        })
        scheduled = isinstance(out, dict) and out.get("state") == "scheduled"
        final = await poll(sess, "get_job", {"id": "job/e2e-at"}, ("succeeded", "failed"), timeout=150, interval=10)
        started_within = False
        if isinstance(final, dict):
            started = final.get("started_at") or final.get("started")
            finished_at = final.get("finished_at")
            if started:
                try:
                    s = datetime.fromisoformat(started.replace("Z", "+00:00"))
                    a = datetime.fromisoformat(at).replace(tzinfo=timezone.utc)
                    started_within = abs((s - a).total_seconds()) <= 180
                except Exception:
                    started_within = False
        record("C5 at+2min → unsuspended on time", bool(scheduled and final and final.get("state") == "succeeded" and started_within),
               f"scheduled={scheduled}, state={final.get('state') if isinstance(final, dict) else final}, started_within={started_within}")

        # C6 — a one-minute cron so we can observe ≥2 runs
        out = await call_tool(sess, "create_job", {
            "name": "e2e-cron",
            "trigger": {"type": "cron", "cron": "* * * * *"},
            "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/headers"}]},
        })
        active = isinstance(out, dict) and out.get("state") == "active"
        create_state = out.get("state") if isinstance(out, dict) else None
        # wait for ≥2 runs
        runs = None
        for _ in range(24):
            await asyncio.sleep(15)
            out = await call_tool(sess, "list_runs", {"job_id": "cron/e2e-cron"})
            if isinstance(out, dict):
                runs = out.get("runs") or []
                success = sum(1 for r in runs if r.get("state") == "succeeded")
                if success >= 2:
                    break
        ok = bool(active and runs and sum(1 for r in runs if r.get("state") == "succeeded") >= 2)
        record("C6 cron active + ≥2 success runs", ok,
               f"create_state={create_state}, runs={len(runs) if runs else 0}")

        # C7
        try:
            out = await call_tool(sess, "trigger_job", {"id": "cron/e2e-cron"})
            manual = isinstance(out, dict) and out.get("manual") is True
        except Exception as e:
            manual = False
        runs = None
        for _ in range(12):
            await asyncio.sleep(10)
            out = await call_tool(sess, "list_runs", {"job_id": "cron/e2e-cron"})
            if isinstance(out, dict):
                runs = out.get("runs") or []
                if runs and any(r.get("kind") == "manual" for r in runs):
                    manual = True
                    break
        record("C7 trigger cron → manual run", bool(manual),
               f"manual={manual}, runs={len(runs) if runs else 0}")

        # C8
        rej1 = False
        try:
            await call_tool(sess, "create_job", {
                "name": "e2e-ssrf1", "trigger": {"type": "now"},
                "payload": {"steps": [{"type": "api", "method": "GET", "url": "http://169.254.169.254/latest/meta-data/"}]},
            })
        except Exception as e:
            rej1 = "169.254.169.254" in str(e) or "metadata" in str(e).lower()
        rej2 = None
        try:
            out = await call_tool(sess, "create_job", {
                "name": "e2e-svc", "trigger": {"type": "now"},
                "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://kubernetes.default.svc/api"}]},
            })
            rej2 = not (isinstance(out, dict) and out.get("state") in ("running", "scheduled", "pending"))
        except Exception:
            rej2 = True
        try:
            await call_tool(sess, "delete_job", {"id": "job/e2e-svc"})
        except Exception:
            pass
        ok = bool(rej1 and rej2 is False)
        record("C8 SSRF guard (metadata rejected, svc allowed by deploy)", ok,
               f"metadata_rejected={rej1}, svc_allowed={rej2 is False}")

        # C9
        out = await call_tool(sess, "create_job", {
            "name": "e2e-fail",
            "trigger": {"type": "now"},
            "payload": {"steps": [{"type": "api", "method": "GET", "url": "https://httpbingo.org/status/500"}]},
        })
        final = await poll(sess, "get_job", {"id": "job/e2e-fail"}, ("succeeded", "failed"), timeout=90)
        ok = bool(final and final.get("state") == "failed" and final.get("result"))
        record("C9 failure → failed with result", ok,
               f"state={final.get('state') if isinstance(final, dict) else final}, result={bool(final.get('result')) if isinstance(final, dict) else False}")

        # C10
        remaining = []
        for jid in ["job/e2e-now", "job/e2e-mcp", "job/e2e-at", "job/e2e-fail", "job/e2e-svc",
                    "cron/e2e-cron"]:
            try:
                await call_tool(sess, "delete_job", {"id": jid})
            except Exception as e:
                pass
        try:
            out = await call_tool(sess, "list_jobs", {"limit": 50})
            jobs = out.get("jobs") if isinstance(out, dict) else None
            names = [j.get("name") for j in (jobs or [])]
            for nm in ["e2e-now", "e2e-mcp", "e2e-at", "e2e-fail", "e2e-svc"]:
                if nm in names:
                    remaining.append(nm)
        except Exception:
            pass
        try:
            out = await call_tool(sess, "list_jobs", {"limit": 50})
            crons = out.get("crons") if isinstance(out, dict) else None
            names = [c.get("name") for c in (crons or [])]
            if "e2e-cron" in names:
                remaining.append("e2e-cron")
        except Exception:
            pass
        record("C10 cleanup", len(remaining) == 0, f"remaining={remaining}")

        # C11 metrics
        async with httpx.AsyncClient() as c:
            r = await c.get(f"{BASE}/metrics")
            record("C11 metrics endpoint", r.status_code == 200, f"metrics_status={r.status_code}")

    print("\n===== SUMMARY =====")
    for k, (ok, detail) in results.items():
        print(f"  [{'PASS' if ok else 'FAIL'}] {k}")
    failed = [k for k, (ok, _) in results.items() if not ok]
    print(f"\n{len(results)-len(failed)}/{len(results)} checks PASS")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
