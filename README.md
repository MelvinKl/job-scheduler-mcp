# job-scheduler-mcp

**MCP server (Python) that runs on Kubernetes and manages k8s `Job`s and `CronJob`s** — the native `batch/v1` resources are the source of truth (no database).

- **One-shot jobs** — *run at a later date* (suspended `Job` + `scheduled-start` annotation; an in-server tick loop unsuspends when due ⇒ restart-safe) and *run right now, async, long-running* (plain `Job`; the create call returns immediately, results stay queryable later)
- **Cron jobs** — native `CronJob` (5-field schedule, optional IANA timezone, `Forbid` concurrency, history limits, TTL GC)
- **Job payloads are restricted to HTTP API calls and/or MCP tool calls** — executed by a small runner image (`httpx` + `mcp` client) that is the container of every created Job/CronJob; the runner reports the captured result back to the server (`POST /api/results`) and it is recorded as a **Job annotation** (pod-log `RESULT_JSON=` line as fallback)
- Surface: **10 MCP tools** (list / create / get / delete / trigger / pause / resume / list_runs / get_run / overview) over streamable-HTTP, bearer-token auth, create-time SSRF guard, namespaced RBAC, JSON logs + Prometheus metrics
- **Helm chart** deliverable (in-repo `chart/` — ticket JSM-9); deployment on the home k3s cluster + 11-check end-to-end verification is ticket JSM-10

**Status: plan complete — build not started.**

- The full plan (architecture, k8s state model, configuration reference, tool specs, chart spec) is in [PLAN.md](PLAN.md).
- The plan is written as **12 self-contained Jira-style tickets** — all filed as the repo's **issues #1–#12** (`#n = JSM-n` for n = 1…11, `#12` = epic JSM-0). The build proceeds ticket-by-ticket in board order.
