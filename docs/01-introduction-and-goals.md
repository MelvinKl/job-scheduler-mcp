# 1. Introduction and Goals

## 1.1 Requirements overview

job-scheduler-mcp is a **Python MCP server that runs on Kubernetes and manages Kubernetes `Job`/`CronJob` resources** (native `batch/v1` objects — the k8s API is the source of truth; there is **no database**). Three flavors of managed jobs:

| Flavor | k8s representation |
|---|---|
| Run at a later date (one-shot, scheduled) | `batch/v1 Job` created `suspend: true` with a `job-scheduler.mcp/scheduled-start` annotation; an in-server tick loop flips `suspend: false` when due |
| Run now, async, long-running (one-shot, immediate) | plain `batch/v1 Job` — the `create_job` MCP call returns right after the k8s API call |
| Multiple times at a pre-defined date (recurring) | native `batch/v1 CronJob` (5-field schedule, optional IANA timezone, `Forbid` concurrency, history limits, TTL GC) |

All payloads in all three flavors are **restricted to HTTP API calls and/or MCP tool calls**. No other step types exist (no shell, no arbitrary commands). The MCP server:

- exposes **10 tools** over streamable-HTTP (`/mcp`): `list_jobs`, `create_job`, `get_job`, `delete_job`, `trigger_job`, `pause_job`, `resume_job`, `list_runs`, `get_run`, `get_overview`;
- authenticates with a **bearer token** (`MCP_AUTH_TOKEN`) on `/mcp` and `/api/results` (open mode + warning when unset);
- runs a **scheduler loop** (default tick 10 s) that unsuspends due one-shot Jobs — single writer, single replica;
- records runner **results** back onto the k8s objects (annotation, pod-log fallback), so results are queryable long after the pod is gone (while the Job object survives, default TTL 7 d);
- validates payloads **at create time** (the trust boundary is the authenticated client): scheme http/https, name rules, `1..MAX_STEPS`, size caps, SSRF guard (private/loopback/link-local IP literals, cloud metadata endpoint, optional host allowlist);
- is deployed via an **in-repo Helm chart** (ServiceAccount + namespaced Role/RoleBinding + Deployment + Service + ConfigMap + Secret + optional Ingress + NOTES) — **replicaCount 1**;
- ships two images (server + runner), a local dev environment (fake k8s API), an e2e verification script, JSON logs, Prometheus metrics, and a test suite ≥ 80 % coverage.

**Why a Job can't do everything:** k8s has no "start job at time X" field and no "trigger cron now" API. The design uses `suspend: true` + a `scheduled-start` annotation (the only mutable field of an otherwise-immutable Job) for the later-date case, and synthesizes a manual run-Job for "trigger this cron now" — both with the k8s API as the source of truth.

## 1.2 Quality goals

| Goal | Target |
|---|---|
| Test coverage | ≥ 80 % (branches; the suite enforces it) |
| CI | tests + helm lint on every PR and main push (`.github/workflows/test.yml`) |
| Release | automatic integer tag + GitHub release on every main-branch change (`.github/workflows/release.yml`) |
| Deployment | GitOps-ready (Helm chart); on the home k3s cluster via Argo CD (private repo) |
| Reliability | results survive server restart (state lives on the k8s object); idempotency in the scheduler loop; optimistic re-check on every tick |
| Security | bearer auth, host-header guard, SSRF guard at create time |

## 1.3 Constraints

See [02-constraints-and-context.md](02-constraints-and-context.md) for the full list (k8s API, single replica, Python 3.12, two images).

## 1.4 Non-goals (explicitly excluded)

- No database / custom state store — jobs live in k8s.
- No cron "watch"/"start at" semantics beyond the `suspend`+annotation pattern — scheduling is the cronjob controller's job.
- No UI beyond the 10 MCP tools and the `/healthz`/`/readyz`/`/metrics` probes.
- No shell/arbitrary-command payload execution (the only allowed step types are `api` and `mcp`).
- No leader election / multi-replica serving of the unsuspend loop (single replica pinned by the chart).
- No conversation-history storage, no general-purpose task queue, no web UI.
