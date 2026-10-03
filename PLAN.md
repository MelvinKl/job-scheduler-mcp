# Job-Scheduler MCP — Plan (Jira-style tickets)

**Date:** 2026-10-02 · **Status:** plan complete, build not started · **Implementation repo:** this repo (`github.com/MelvinKl/job-scheduler-mcp`, owner-created 2026-10-03) — the 12 tickets below are filed here as **GitHub issues #1–#12** (`#n = JSM-n` for n = 1…11; `#12 = JSM-0` epic). This file mirrors `job-scheduler-mcp/plan.md` in the `cluster/` repo.

## 1. What this is

A **Python MCP server that runs on Kubernetes and manages Kubernetes Jobs and CronJobs** (native `batch/v1` resources — the k8s API *is* the source of truth, there is no database). It is deployed with a **Helm chart** (also written here).

The server exposes MCP tools to **list / create / delete** three flavors of jobs, all of whose payload is **restricted to HTTP API calls and/or MCP tool calls**:

| Flavor (user spec) | k8s representation |
|---|---|
| "run at a later date" (one-shot, scheduled) | `batch/v1 Job` created **`suspend: true`** with a `scheduled-start` annotation; an in-server tick loop flips `suspend: false` when due (the state lives on the k8s object ⇒ survives server restarts, visible with `kubectl`) |
| "run right now but async and long-running" (one-shot, immediate) | plain `batch/v1 Job`, created and released immediately — `create_job` returns right after the k8s API call; the Job runs to completion on its own (no deadline by default ⇒ long-running is the default, overridable with `activeDeadlineSeconds`) |
| "cron jobs that will run multiple times at a pre-defined date" (recurring) | native `batch/v1 CronJob` (5-field cron schedule, optional IANA `timezone`, `concurrencyPolicy: Forbid`, history limits, TTL-GC of finished run-Jobs) |

Because a k8s Job must be a *container*, job payloads are executed by a **small runner image** (single-file Python: `httpx` for API calls, `mcp` client SDK for MCP calls) that is the container of every Job/CronJob this server creates. The payload is passed to it via the `JOB_SPEC` env var (JSON); the runner executes the steps, reports the captured result back to the server's `POST /api/results` endpoint, which records it as an **annotation on the Job** (with a `RESULT_JSON=` stdout line as fallback). Results are therefore queryable at any later time via the MCP tools, even long after creation.

## 2. Requirements trace (user spec → design)

| Spec | Design |
|---|---|
| "an mcp server that will run on k8s" | Single-replica Deployment; the server's ServiceAccount gets a namespaced **Role**: `batch/v1 jobs` + `cronjobs` (create/get/list/watch/update/patch/delete/deletecollection), `jobs/status` (get/list/watch), `pods` (get/list/watch), `pods/log` (get), `namespaces` (get, for readiness). Nothing cluster-scoped, no secrets. |
| "manage jobs and cron jobs" — "list, create and delete" | Jobs **are** k8s `Job`/`CronJob` objects (per user direction: use the k8s resource). Tools map 1:1 onto the k8s API: `list_jobs` = list with our label selector; `create_job` = build + POST a Job or CronJob; `delete_job` = DELETE the object (CronJob deletion GC-cascades to its run-Jobs and their Pods). |
| "jobs that will run at a later date" | k8s Jobs have no "start at" field, and `spec.suspend` is the one mutable field of an otherwise-immutable Job spec ⇒ **suspended Job + `scheduled-start` (RFC3339Z) annotation** + in-server tick loop (default 10 s) that unsuspends due Jobs (idempotent, optimistic re-check; missed starts while the server was down start immediately and are logged as "late"). |
| "right now but async and are long-running" | Immediate non-suspended Job. The MCP call returns after the (fast) k8s create — async by construction, no in-process work on the server. Long-running: no `activeDeadlineSeconds` by default (config `DEFAULT_ACTIVE_DEADLINE_SECONDS` empty); per-job override; Job-level retries via `backoffLimit` (default 0). The runner reports back, so a run started minutes ago is still fully inspectable later (`get_job`/`get_run`). |
| "cron jobs that will run multiple times at a pre-defined date" | Native CronJob: `spec.schedule` (5-field vixie-cron; server converts `@daily`-style aliases and `JAN`/`MON`-style names, rejects what k8s can't do, e.g. `@reboot`); `spec.timezone` (IANA, default `SERVER_TIMEZONE`; field exists on k8s ≥ 1.27 — on older clusters it is pruned ⇒ schedule evaluated UTC, gated by `CRON_TIMEZONE_SUPPORTED`); `concurrencyPolicy: Forbid` (long-running runs must not overlap; `Allow`/`Replace` configurable); `successfulJobsHistoryLimit=10` / `failedJobsHistoryLimit=10`; `ttlSecondsAfterFinished` (default 7 d) on the jobTemplate so finished runs get GC'd; `startingDeadlineSeconds=60`. Scheduling itself is done by the **k8s cronjob controller**, not the server. "Run this cron now" (`trigger_job`) = clone of the jobTemplate as a standalone Job (k8s has no cron trigger), labeled as a manual run. |
| "Such jobs are limited to api calls and/or mcp calls" | Payload model = ordered step list, 1..`MAX_STEPS` (default 10); each step is either `api` (method/URL/headers/query/body/timeout/fail-on-status → executed with `httpx`) or `mcp` (target MCP server URL + tool + arguments + headers/timeout → executed with the `mcp` client SDK, streamable-HTTP transport). Nothing else — no shell, no arbitrary commands. **The only enforcement point is server-side validation at create time** (the trust boundary is the token-authenticated MCP client): scheme http/https, SSRF guard (private/loopback/link-local IP literals — incl. cloud metadata `169.254.169.254` — blocked unless `ALLOW_PRIVATE_NETS=true`; optional `ALLOWED_HOSTS` allowlist), size caps. The runner merely executes what the server already approved. |
| "written in python" | Server: Python 3.12 — `mcp` (FastMCP, streamable-HTTP), `kubernetes-asyncio`, `croniter`, `pydantic`/`pydantic-settings`, `prometheus-client`, `uvicorn`. Runner: Python 3.12 — `httpx` + `mcp` (single file, ~300 lines). |
| "deployed using a helm-chart. The helm-chart will also need to be written." | In-repo chart `chart/`: ServiceAccount + Role + RoleBinding + Deployment (replicas **1** — single writer for the unsuspend loop) + Service (ClusterIP :8080) + ConfigMap (all settings) + Secret (auth token; auto-generated if unset) + optional Ingress + NOTES.txt. **No subcharts** — there is no database. |

## 3. Architecture

```
 MCP client (LLM agent / Open WebUI / any streamable-HTTP client)
        │  streamable-HTTP, Bearer token
        ▼
 ┌───────────────────────────────────────────────┐
 │  MCP server — Deployment, 1 replica           │
 │   /mcp            FastMCP, 10 tools           │
 │   /api/results    runner result intake ───────┼──► PATCH annotation
 │   /healthz /readyz /metrics                   │      onto the Job
 │   scheduler loop (tick 10 s): unsuspend      │
 │     due one-shot Jobs                         │
 │   ServiceAccount + Role (namespaced):         │
 │     batch jobs/cronjobs CRUD+patch,           │
 │     pods list/get, pods/log get,              │
 │     namespaces get                            │
 └──────┬────────────────────────────────────────┘
        │  k8s API (create/patch/delete; pod log get)
        ▼
 batch/v1 Job ── one-shot: now (live) / at (suspend:true + annotation)
 batch/v1 CronJob ── cron (controller schedules; runs = child Jobs)
        │
        └─ pod: runner image (httpx + mcp client)
             executes steps: HTTP API calls and/or MCP tool calls
             ── POST /api/results ──► server (recorded on Job)
             └─ stdout "RESULT_JSON=…" (fallback, in pod logs)
```

## 4. Key design decisions

1. **Native k8s resources are the source of truth** (user direction). Consequences: no database in the chart; `list`/`get`/`delete` are direct API operations; everything is inspectable with `kubectl` while alive; cluster GC (TTL + history limits) cleans up finished work; a server reinstall loses no job state (it only *derives* state from the objects).
2. **"Run at a later date" = suspended Job + annotation.** `suspend` is the only mutable field of a Job spec; the start time is carried as an annotation *on the object itself*, so the schedule survives server restarts and is visible with `kubectl get job -o yaml`. The in-server loop only does "unsuspend when due" — it never creates or schedules cron runs (that's the cronjob controller's job).
3. **A separate tiny runner image executes payloads.** Keeps the server free of per-job work (an MCP call returns in milliseconds even for a 6-hour job); the runner makes zero k8s-API calls (its result goes to the server over HTTP); jobs thus need no extra RBAC beyond the server's SA (which the runner pods reuse, incidentally).
4. **Result flow = runner POST → annotation, logs as fallback.** `get_job`/`get_run` resolve results from the `job-scheduler.mcp/result` annotation first; if absent (runner died before POSTing), they parse the pod log for the runner's final `RESULT_JSON=` line; else they return the raw log tail. This makes results queryable *long after* the pod is gone — as long as the Job object is (TTL, default 7 d).
5. **Single replica, enforced by the chart.** The unsuspend loop is a single writer; the chart pins `replicaCount: 1` (documented). A >1 scale would at worst double-attempt an unsuspend, which is idempotent (re-check before patch) — multi-replica with leader election is an open item, not a blocker.
6. **Trust boundary = authenticated MCP client ⇒ validation at create time.** The SSRF guard (block metadata/private targets; optional allowlist) runs when the *authenticated* client submits a job. The runner does not re-validate: it only executes payloads the server approved, and it is only reachable via the server.
7. **k8s cron semantics respected, gaps patched.** k8s cron jobs: UTC unless `spec.timezone` (≥1.27) — the server takes `timezone` per job (default `SERVER_TIMEZONE`); no "run now" API — `trigger_job` synthesizes a manual run-Job; no start-at for one-shots — decision 2.

## 5. k8s state model & configuration

### 5.1 Labels & annotations (set by the server on every object it creates)

| Key | Value | Where |
|---|---|---|
| label `job-scheduler.mcp/managed-by` | `job-scheduler-mcp` | Job + CronJob metadata (and cron jobTemplate metadata, so spawned run-Jobs carry it too) — the list-selector for *our* objects |
| label `job-scheduler.mcp/name` | logical job name (the `name` tool parameter) | same as above + manual run-Jobs |
| label `job-scheduler.mcp/trigger` | `at` \| `now` \| `cron` | same as above |
| label `job-scheduler.mcp/cron` | cron job name | manual run-Jobs only |
| label `job-scheduler.mcp/manual` | `"true"` | manual run-Jobs only (`trigger_job` on a cron) |
| annotation `job-scheduler.mcp/scheduled-start` | RFC3339 UTC | `at` one-shot Jobs (the start time) |
| annotation `job-scheduler.mcp/started-at` | RFC3339 UTC | set by the scheduler loop when it unsuspends |
| annotation `job-scheduler.mcp/schedule` | final cron expression (post alias/name conversion) | CronJobs (kubectl readability) |
| annotation `job-scheduler.mcp/description` | ≤ 1 KB | optional, both |
| annotation `job-scheduler.mcp/result` | result JSON, ≤ `RESULT_ANNOTATION_CAP` (64 KB) | Jobs — written by the server after a runner POST |
| annotation `job-scheduler.mcp/result-at` | RFC3339 UTC | Jobs — timestamp of the last result write |

Stable k8s-generated labels the code relies on (not set by us): Job→pod selector label `batch.kubernetes.io/job-name=<job>`; CronJob→spawned-Job label `batch.kubernetes.io/cronjob-name=<cron>` (+ ownerReference CronJob).

### 5.2 Runner env contract (the runner reads exactly these)

| Env | Required | Default | Meaning |
|---|---|---|---|
| `JOB_SPEC` | yes | — | JSON: `{"fail_fast": bool (default true), "steps": [step, …]}` — the payload model of JSM-3, serialized |
| `JOB_NAME` | no | `""` | logical job name (informational; used in log lines) |
| `STEP_TIMEOUT_SECONDS` | no | `1800` | per-step default timeout |
| `CAPTURE_MAX_BYTES` | no | `65536` | truncation cap for captured bodies/results |
| `RESULT_ENDPOINT` | no | `""` | if set: base URL the runner POSTs its result to (`POST {RESULT_ENDPOINT}/api/results`) |
| `RESULT_TOKEN` | no | `""` | if set: sent as `Authorization: Bearer <token>` on that POST |
| `POD_NAME` / `POD_NAMESPACE` | no | `""` | downward-API injected by the server; the runner derives its own Job name as `POD_NAME.rsplit("-", 1)[0]` and includes it in the result POST |

### 5.3 Server configuration (env — master table; the ConfigMap/Secret of the chart populate these)

| Env | Default | Meaning |
|---|---|---|
| `NAMESPACE` | — (required) | namespace all objects are created in / watched; also the watch scope |
| `K8S_API_URL` | `""` | if set: talk to this API-server URL with `K8S_API_TOKEN` directly (insecure TLS ok) — used by tests/local fake; empty ⇒ in-cluster config, else `~/.kube/config` |
| `K8S_API_TOKEN` | `""` | bearer for `K8S_API_URL` mode |
| `MCP_HTTP_HOST` | `0.0.0.0` | bind address |
| `MCP_HTTP_PORT` | `8080` | listen port |
| `MCP_AUTH_TOKEN` | `""` | bearer token guarding `/mcp` + `/api/results`; empty ⇒ open (logs a warning); same value is passed into runner pods as `RESULT_TOKEN` |
| `SERVER_TIMEZONE` | `UTC` | IANA tz; default `spec.timezone` for created CronJobs when a job doesn't specify one |
| `CRON_TIMEZONE_SUPPORTED` | `true` | set `false` on clusters < 1.27 (`spec.timezone` pruned ⇒ cron runs UTC) |
| `CRON_CONCURRENCY_POLICY` | `Forbid` | `Allow` \| `Forbid` \| `Replace` for created CronJobs (Forbid: long-running runs must not overlap) |
| `SCHEDULER_TICK_SECONDS` | `10` | interval of the unsuspend loop |
| `SCHEDULER_ENABLED` | `true` | disable ⇒ loop off (e.g. second replica) |
| `RUNNER_IMAGE` | — (required at job creation) | image used for every runner container the server creates |
| `MY_SERVICE_ACCOUNT_NAME` | `default` | SA name set on runner pods |
| `RESULT_SERVICE_URL` | `""` | base URL the runner POSTs results to (chart sets the in-cluster service URL) |
| `DEFAULT_TTL_SECONDS` | `604800` | default `ttlSecondsAfterFinished` for created Jobs (7 d) |
| `DEFAULT_BACKOFF_LIMIT` | `0` | default `backoffLimit` |
| `DEFAULT_BACKOFF_LIMIT_SECONDS` | `10` | default `backoffLimitSeconds` (only set when backoffLimit > 0) |
| `DEFAULT_ACTIVE_DEADLINE_SECONDS` | `""` (= none) | default active deadline; empty ⇒ long-running unbounded |
| `DEFAULT_STEP_TIMEOUT_SECONDS` | `1800` | baked into runner pods as `STEP_TIMEOUT_SECONDS` |
| `MAX_STEP_TIMEOUT_SECONDS` | `3600` | hard cap on per-step timeouts |
| `CAPTURE_MAX_BYTES` | `65536` | runner capture cap |
| `PAYLOAD_MAX_BYTES` | `262144` | cap on serialized `JOB_SPEC` env |
| `MAX_STEPS` | `10` | max steps per job |
| `RESULT_ANNOTATION_CAP` | `65536` | cap when writing the result annotation (deep-string truncation) |
| `ALLOWED_HOSTS` | `""` | comma list of allowed hostnames for step URLs (exact or `*.suffix`); empty ⇒ all public hosts allowed |
| `ALLOW_PRIVATE_NETS` | `false` | allow targets in loopback/link-local/RFC1918/CGNAT |
| `LOG_LEVEL` | `INFO` | |
| `LOG_JSON` | `true` | JSON-line logging |
| `METRICS_ENABLED` | `true` | `/metrics` endpoint |

## 6. MCP surface (summary; full per-tool specs in JSM-5)

**ID grammar:** `job/<name>` = one-shot, `cron/<name>` = cron job, `run/<job-name>` = a run (a one-shot's own Job, a cron's spawned or manual run-Job; run entries always also carry the logical name).

**State vocabulary:** one-shot → `scheduled` (suspended, start pending/due) | `running` | `succeeded` | `failed`; cron → `active` | `paused`.

| Tool | Purpose |
|---|---|
| `list_jobs(kind, include_finished, limit, offset)` | all managed Jobs/CronJobs in one list, classified (cron-spawned Jobs count as cron runs, not jobs) |
| `create_job(name, trigger, payload, options, description)` | trigger `{type: at\|now\|cron, at?, cron?, timezone?}` + payload (api/mcp steps) + options (ttl, deadlines, backoff, suspend); validates (incl. SSRF guard) then creates the k8s object; returns id + next start |
| `get_job(id)` | full definition (payload parsed back from the runner env), state/conditions, pod, **result** (annotation → logs fallback), next start; crons: schedule + tz + recent runs |
| `delete_job(id)` | one-shot: DELETE Job (cancel / remove); cron: DELETE CronJob (GC cascades to run-Jobs/pods); returns what was removed + whether a result had been recorded |
| `trigger_job(id)` | scheduled one-shot: start early (unsuspend); cron: create a manual run-Job (jobTemplate clone, labeled `manual`) |
| `pause_job(id)` / `resume_job(id)` | cron: `spec.suspend` true/false; scheduled one-shot: defer / start now (possibly late) |
| `list_runs(job_id, status, limit, offset)` | runs of any job/cron (Job objects: the one-shot itself; cron-spawned + manual Jobs), newest first |
| `get_run(run_id)` | run = a Job: state/conditions, attempts (pods), result resolution |
| `get_overview()` | single-call dashboard: counts by kind/state, due-soon, recently failed, stale-running, scheduler info, runner image |

## 7. k8s object mapping (reference; build specs live in JSM-3)

**Trigger → object fields**

| Trigger | Object | `spec.suspend` | schedule fields | extra |
|---|---|---|---|---|
| `now` | `Job` | `false` | — | — |
| `at` | `Job` | `true` | — | annotation `scheduled-start` = `at` in RFC3339Z (server normalizes any tz-aware input to UTC); the loop patches `suspend: false` when due |
| `cron` | `CronJob` | `options.suspend` (default false) | `schedule` = converted 5-field expr; `timezone` = job tz or `SERVER_TIMEZONE` (only if `CRON_TIMEZONE_SUPPORTED`) | `startingDeadlineSeconds: 60`, `successfulJobsHistoryLimit: 10`, `failedJobsHistoryLimit: 10`, `concurrencyPolicy: CRON_CONCURRENCY_POLICY` |

**Job/jobTemplate (runner pod):** `metadata.labels` = managed-by/name/trigger (+ cron/manual for spawned/manual per §5.1); `annotations` per §5.1; `spec.serviceAccountName = MY_SERVICE_ACCOUNT_NAME`; `restartPolicy: Never`; `ttlSecondsAfterFinished` (options or `DEFAULT_TTL_SECONDS`); `backoffLimit` (+`backoffLimitSeconds` when > 0, defaults `DEFAULT_BACKOFF_LIMIT[_SECONDS]`); `activeDeadlineSeconds` (options, else `DEFAULT_ACTIVE_DEADLINE_SECONDS`, omit when empty); one container `runner`: image `RUNNER_IMAGE`, env = `JOB_SPEC` (payload JSON), `JOB_NAME`, `STEP_TIMEOUT_SECONDS`, `CAPTURE_MAX_BYTES`, `RESULT_ENDPOINT` (= `RESULT_SERVICE_URL`), `RESULT_TOKEN` (= `MCP_AUTH_TOKEN`), `POD_NAME`/`POD_NAMESPACE` via downward API. No ports/volumes/resources (runner is trivial; limits via server config = open item).

**RBAC (Role in the release namespace):**

| apiGroups | resources | verbs |
|---|---|---|
| `batch` | `jobs` | create, get, list, watch, update, patch, delete, deletecollection |
| `batch` | `jobs/status` | get, list, watch |
| `batch` | `cronjobs` | create, get, list, watch, update, patch, delete, deletecollection |
| `""` | `pods` | get, list, watch |
| `""` | `pods/log` | get |
| `""` | `namespaces` | get |

## 8. Helm chart layout (reference; full files in JSM-9)

```
chart/
├── Chart.yaml              name: job-scheduler-mcp, v0.1.0
├── values.yaml             image/runnerImage/replicaCount=1/service/ingress/authToken/
│                           config{…§5.3 camelCase…}/resources/probes
└── templates/
    ├── _helpers.tpl        standard name/labels helpers
    ├── serviceaccount.yaml
    ├── role.yaml           §7 rules
    ├── rolebinding.yaml
    ├── configmap.yaml      config.* → §5.3 env keys
    ├── secret.yaml         MCP_AUTH_TOKEN (values or randAlphaNum 32)
    ├── deployment.yaml     env (NAMESPACE via fieldRef, MY_SERVICE_ACCOUNT_NAME,
    │                       RESULT_SERVICE_URL, RUNNER_IMAGE) + envFrom(CM, Secret)
    │                       + probes + resources + "keep at 1 replica" comment
    ├── service.yaml        ClusterIP :8080
    ├── ingress.yaml        optional (nginx long-timeout annotations)
    └── notes.txt           URLs, token retrieval, client config snippet, warnings
```

## 9. Ticket board

Jira-style. **Each ticket is self-contained:** it inlines everything needed to implement it (models, schemas, env keys, code sketches, test plans, commands) and makes no references to other documents. Dependency arrows are ticket IDs only. Ticket IDs map 1:1 to GitHub issues in this repo (`#n = JSM-n` for n = 1…11; `#12` = JSM-0 epic).

| Ticket | Title | Type | Points | Depends on |
|---|---|---|---|---|
| JSM-0 | Epic: Job/Cronjob MCP server on k8s | Epic | 53 | — |
| JSM-1 | Project scaffold: repo, config module, MCP app shell, server Dockerfile | Task | 3 | — |
| JSM-2 | Runner: the job-payload executor (single-file image) | Story | 8 | JSM-1 |
| JSM-3 | k8s object mapping: Job/CronJob build + validation (incl. SSRF guard) | Story | 8 | JSM-1 |
| JSM-4 | Scheduler loop (start due one-shots) + result-recording endpoint | Story | 5 | JSM-3 |
| JSM-5 | MCP tool surface (10 tools) | Story | 8 | JSM-3, JSM-4 |
| JSM-6 | Bearer auth middleware + redaction | Story | 3 | JSM-1, JSM-4 |
| JSM-7 | Observability: structured logs, Prometheus metrics, probes | Story | 3 | JSM-4, JSM-5 |
| JSM-8 | Local dev environment: images, compose, fake k8s API, e2e script, Makefile | Task | 3 | JSM-1…JSM-7 |
| JSM-9 | Helm chart | Task | 5 | JSM-1, JSM-6 |
| JSM-10 | Deploy on the k3s cluster + end-to-end verification | Task | 5 | JSM-2, JSM-3, JSM-4, JSM-5, JSM-6, JSM-7, JSM-9 |
| JSM-11 | Stretch: step chaining, MCP resources, `wait_for_run` | Story | 5 | JSM-5 |

---

### JSM-0 · Epic: Job/Cronjob MCP server on k8s

| | |
|---|---|
| Type | Epic |
| Story points | 53 (sum of children) |

**Description.** Build an MCP server (Python, FastMCP over streamable-HTTP) that runs as a single-replica Deployment on Kubernetes and manages **native `batch/v1` Jobs and CronJobs**: one-shots that run at a later date (suspended Job + `scheduled-start` annotation, unsuspended by an in-server tick loop), one-shots that run immediately, async and long-running (plain Job — the create call returns right after the k8s API call), and recurring CronJobs (native controller-scheduled, optional timezone, Forbid concurrency, TTL GC). Job payloads are **restricted to HTTP API calls and/or MCP tool calls**, executed by a small runner image that is the container of every created Job/CronJob; the runner reports captured results back to the server's `POST /api/results`, which records them as a Job annotation (pod-log `RESULT_JSON=` line as fallback) — so results are queryable at any later time. The k8s API is the source of truth (no database); the server's ServiceAccount carries a namespaced Role (batch jobs/cronjobs CRUD+patch, pods, pods/log, namespaces get). Surface: 10 MCP tools (list/create/get/delete/trigger/pause/resume/list_runs/get_run/overview) + bearer auth + SSRF guard at create time + JSON logs + Prometheus metrics. Deliverables: implementation repo with server + runner (two images) + in-repo **Helm chart** (SA/Role/RoleBinding/Deployment/Service/ConfigMap/Secret/optional Ingress/NOTES) + local dev env (compose + fake k8s API + e2e script) + **deployment on the home k3s cluster with an 11-check end-to-end verification** (build & image-import both images onto all nodes, `helm install`, run the check suite, write the report into this plan's task directory). Build order = ticket order JSM-1 → JSM-10 (JSM-6/7 may interleave after JSM-4; JSM-11 is stretch). The tickets are filed in this repo as issues — #1…#11 = JSM-1…JSM-11 (board order), #12 = this epic.

---

### JSM-1 · Project scaffold: repo, config module, MCP app shell, server Dockerfile

| | |
|---|---|
| Type | Task |
| Story points | 3 |
| Depends on | — |

**Goal.** Implementable skeleton of the implementation repo `github.com/MelvinKl/job-scheduler-mcp` (create it empty first if the owner has not): the package layout, the full configuration module (every env key the server uses, so later tickets only *use* keys), a bootable ASGI app with the MCP endpoint mounted and a health endpoint, the server Dockerfile, and a green test baseline.

**Repo layout (create exactly this):**

```
job-scheduler-mcp/
├── pyproject.toml
├── Dockerfile                      # server image
├── Makefile                        # JSM-8 fills in
├── docker-compose.yml              # JSM-8 fills in
├── README.md
├── runner/
│   ├── runner.py                   # JSM-2
│   └── Dockerfile                  # JSM-2
├── mocks/                          # JSM-8
├── scripts/                        # JSM-8
├── src/job_scheduler_mcp/
│   ├── __init__.py
│   ├── __main__.py
│   ├── config.py                   # this ticket
│   ├── log.py                      # this ticket
│   ├── http/
│   │   └── app.py                  # this ticket (routes + app factory)
│   ├── mcp/
│   │   └── server.py               # FastMCP instance, streamable-http (tools: JSM-5)
│   ├── k8s/                        # JSM-3/JSM-4 (client.py, build.py)
│   └── scheduler/                  # JSM-4 (loop.py)
└── tests/
    ├── conftest.py
    ├── test_config.py
    └── test_app.py
```

**`pyproject.toml`** — `[project]` name `job-scheduler-mcp`, version `0.1.0`, `requires-python = ">=3.12"`, dependencies: `mcp>=1.9,<2`, `kubernetes-asyncio>=0.15`, `croniter>=2.0`, `pydantic>=2.7`, `pydantic-settings>=2.2`, `prometheus-client>=0.20`, `uvicorn>=0.30`. `[dependency-groups] dev`: `pytest`, `pytest-asyncio`, `httpx`, `ruff`. `[tool.pytest.ini_options] asyncio_mode = "auto"`. `[tool.ruff] line-length = 120`. `[build-system]` hatchling; `[tool.hatch.build.targets.wheel] packages = ["src/job_scheduler_mcp"]`.

**`config.py`** — `class Settings(BaseSettings)` with `model_config = SettingsConfigDict(env_file=".env", extra="ignore")`. Fields (env name = field name, all string-typed unless noted, with these defaults; validate with field validators where noted):

| Field | Default | Validation |
|---|---|---|
| `NAMESPACE` | `Field(min_length=1)` — required | missing ⇒ `Settings` construction raises |
| `K8S_API_URL` | `""` | |
| `K8S_API_TOKEN` | `""` | |
| `MCP_HTTP_HOST` | `"0.0.0.0"` | |
| `MCP_HTTP_PORT` | `8080` (int) | |
| `MCP_AUTH_TOKEN` | `""` | |
| `SERVER_TIMEZONE` | `"UTC"` | must be a valid IANA zone (`zoneinfo.available_timezones()`) |
| `CRON_TIMEZONE_SUPPORTED` | `True` (bool) | |
| `CRON_CONCURRENCY_POLICY` | `"Forbid"` | one of `Allow`, `Forbid`, `Replace` |
| `SCHEDULER_TICK_SECONDS` | `10` (float) | ≥ 1 |
| `SCHEDULER_ENABLED` | `True` (bool) | |
| `RUNNER_IMAGE` | `""` | empty ⇒ log a warning at startup; job *creation* will fail with a clear error (JSM-3) |
| `MY_SERVICE_ACCOUNT_NAME` | `"default"` | |
| `RESULT_SERVICE_URL` | `""` | if set, must be an absolute http(s) URL |
| `DEFAULT_TTL_SECONDS` | `604800` (int) | ≥ 0 |
| `DEFAULT_BACKOFF_LIMIT` | `0` (int) | 0..16 |
| `DEFAULT_BACKOFF_LIMIT_SECONDS` | `10` (int) | ≥ 1 |
| `DEFAULT_ACTIVE_DEADLINE_SECONDS` | `""` | `""` or int ≥ 60 |
| `DEFAULT_STEP_TIMEOUT_SECONDS` | `1800` (int) | |
| `MAX_STEP_TIMEOUT_SECONDS` | `3600` (int) | ≥ `DEFAULT_STEP_TIMEOUT_SECONDS` |
| `CAPTURE_MAX_BYTES` | `65536` (int) | |
| `PAYLOAD_MAX_BYTES` | `262144` (int) | ≥ 1024 |
| `MAX_STEPS` | `10` (int) | 1..50 |
| `RESULT_ANNOTATION_CAP` | `65536` (int) | |
| `ALLOWED_HOSTS` | `""` | comma list |
| `ALLOW_PRIVATE_NETS` | `False` (bool) | |
| `LOG_LEVEL` | `"INFO"` | one of DEBUG/INFO/WARNING/ERROR |
| `LOG_JSON` | `True` (bool) | |
| `METRICS_ENABLED` | `True` (bool) | |

`def get_settings() -> Settings` (lru_cache).

**`log.py`** — `setup_logging(settings)`: root logger at `LOG_LEVEL`; when `LOG_JSON`, a handler emitting one JSON object per record: `{"ts": iso8601-utc, "level", "logger", "event": record.msg if isinstance(str), "fields": record.args if dict}` (dict `fields` keyword convention: `logger.info("job.created", {"id": …})`); otherwise a plain one-line format.

**`http/app.py`** — `def create_app(settings) -> Starlette`: routes `GET /healthz` → `200 {"status":"ok","namespace":…, "runner_image":…, "auth": "on"|"off", "scheduler": "on"|"off"}`; mount the FastMCP app: `mcp = FastMCP("job-scheduler")` in `mcp/server.py` (no tools yet — JSM-5 adds them) mounted at `/mcp` via `mcp.streamable_http_app()`; `GET /readyz` → `200 {"ready": true}` placeholder (JSM-4 makes it real: k8s API reachability); `GET /metrics` → `404` placeholder (JSM-7). **`__main__.py`**: `main()` = `setup_logging(get_settings())` → `create_app(settings)` → `uvicorn.run(app, host=settings.MCP_HTTP_HOST, port=settings.MCP_HTTP_PORT, log_level="warning")`.

**`Dockerfile` (server):** multi-stage — stage 1 `python:3.12-slim`: `pip install uv`, copy project, `uv venv /opt/venv && uv sync --frozen --no-dev`; stage 2 `python:3.12-slim`: `COPY --from=0 /opt/venv /opt/venv` + copy `src/`, `ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1`, `USER 65534`, `EXPOSE 8080`, `CMD ["python", "-m", "job_scheduler_mcp"]`.

**Tests.** `tests/test_config.py`: defaults match the table; env overrides work (monkeypatch env, fresh `Settings()`); missing `NAMESPACE` raises; bad `SERVER_TIMEZONE` raises; `DEFAULT_ACTIVE_DEADLINE_SECONDS` accepts `""` and `3600`, rejects `5`. `tests/test_app.py`: ASGI-transport httpx — `GET /healthz` → 200 with all five fields; `GET /readyz` → 200; `GET /metrics` → 404; `POST /mcp` without session init → 4xx (endpoint mounted).

**Acceptance criteria.**
- [ ] `uv sync` + `uv run pytest` green on Python 3.12 (CI: ruff check + pytest).
- [ ] `NAMESPACE=default uv run python -m job_scheduler_mcp` boots; `curl -s localhost:8080/healthz` returns the five-field JSON; the process logs a JSON line on startup and a warning that `RUNNER_IMAGE` is empty.
- [ ] `docker build -t job-scheduler-mcp:local .` succeeds; `docker run --rm -e NAMESPACE=default job-scheduler-mcp:local` boots and serves `/healthz` on 8080.

---

### JSM-2 · Runner: the job-payload executor (single-file image)

| | |
|---|---|
| Type | Story |
| Story points | 8 |
| Depends on | JSM-1 (repo skeleton only — the runner is otherwise standalone) |

**Goal.** The container image of every Job/CronJob the server creates: one Python file (`runner/runner.py`, no project of its own) that executes a job payload — an ordered list of **HTTP API calls and/or MCP tool calls** — and reports the captured result back. No k8s client inside the runner (its only external reporting path is the server's result endpoint).

**Env contract (read exactly these, in this file):**

| Env | Required | Default | Meaning |
|---|---|---|---|
| `JOB_SPEC` | yes | — | JSON `{"fail_fast": bool (default true), "steps": [step, …(1..N)]}` |
| `JOB_NAME` | no | `""` | logical job name (log lines) |
| `STEP_TIMEOUT_SECONDS` | no | `1800` | per-step default timeout (s) |
| `CAPTURE_MAX_BYTES` | no | `65536` | truncation cap for every captured text |
| `RESULT_ENDPOINT` | no | `""` | if set: POST the final result to `{RESULT_ENDPOINT}/api/results` |
| `RESULT_TOKEN` | no | `""` | if set: `Authorization: Bearer <token>` on that POST |
| `POD_NAME` | no | `""` | (downward API) → the runner's own Job name = `POD_NAME.rsplit("-", 1)[0]` |
| `POD_NAMESPACE` | no | `""` | (downward API) |

**`JOB_SPEC` step schema (validated by the runner; the server validates the same schema at create time):**

```jsonc
{"fail_fast": true, "steps": [
  {"type": "api", "name": "free label ≤64", "method": "GET|POST|PUT|PATCH|DELETE (default GET)",
   "url": "http(s) URL", "headers": {"k": "v"}, "query": {"k": "v"},
   "body": <any JSON-serializable value | null>, "timeout_seconds": 120,
   "fail_on_status": 400},                       // step fails iff status >= fail_on_status
  {"type": "mcp", "name": "…", "url": "target MCP server streamable-HTTP endpoint",
   "tool": "tool name ≤128", "arguments": {"k": "v"}, "headers": {"k": "v"},
   "timeout_seconds": 120}
]}
```

**Behavior (exact):**
1. Parse env + `JOB_SPEC`. Invalid JSON / unknown `type` / zero steps / bad field types ⇒ print `RUNNER_ERROR <reason>` to stderr, **exit 2**.
2. Execute steps **sequentially** in one `asyncio.run(main())`, per step with `asyncio.timeout(step timeout or STEP_TIMEOUT_SECONDS)`:
   - **api**: `httpx.AsyncClient(follow_redirects=False)`; `await client.request(method, url, headers=…, params=query or None, json=body if body is not None else None)`. Capture: `http_status` (int), `headers` (dict, all), `body` — if content-type starts with `text/`, `json/` or `xml/`: decoded text truncated to `CAPTURE_MAX_BYTES` (add `"truncated": true` when cut); else `{"note": "<N bytes, <content-type> or unknown>"}`. Step is **ok** iff no exception AND `status < fail_on_status` (default 400). Exceptions (`ConnectError`, `TimeoutException`, `HTTPError`, `InvalidURL`) ⇒ step failed with `error: "<ExcType>: <msg>"`.
   - **mcp**: `mcp` client SDK: `async with streamablehttp_client(url, headers=headers or {}) as (r, w, _):` then `async with ClientSession(r, w) as s:` `await s.initialize()`; `res = await s.call_tool(tool, arguments or {})`. Capture: `is_error` (bool), `result` = `res.structuredContent` if present else the list of content blocks (text blocks → their text; image blocks → `"<image N bytes>"`), the whole capture truncated to `CAPTURE_MAX_BYTES`. Step is **ok** iff connected AND NOT `is_error`. Any exception ⇒ failed with `error`.
   - Print one progress line to stdout per step, e.g. `[job e2e-now step 1/2] api GET https://host/echo -> 200 (123 bytes, 45 ms) OK` / `... FAILED (<reason>)`.
   - `fail_fast=true`: stop at the first failed step (later steps simply don't appear in the result). `fail_fast=false`: continue.
3. Build the **final result JSON** (this exact shape):
```json
{"pod": "<POD_NAME>", "namespace": "<POD_NAMESPACE>", "job": "<POD_NAME.rsplit('-',1)[0]>",
 "logical_name": "<JOB_NAME>", "exit": 0|1, "finished_at": "<RFC3339Z>",
 "steps": [{"index": 1, "type": "api"|"mcp", "name": "…", "ok": true, "duration_ms": 45,
            "api": {"http_status": 200, "headers": {}, "body": "…", "truncated": false}}
           | {"index": 2, "type": "mcp", "ok": false, "error": "…"}]}
```
(`exit` = 0 iff every executed step ok, else 1.)
4. If `RESULT_ENDPOINT` non-empty: POST the JSON `{"job": <as above>, "namespace": <POD_NAMESPACE>, "pod": <POD_NAME>, "result": <result>}` with `Authorization: Bearer <RESULT_TOKEN>` when the token is set — **3 attempts**, sleep 2/5/10 s between; log each attempt's outcome to stdout; failure is **non-fatal**.
5. **Always** print a final stdout line `RESULT_JSON=<the full result JSON, one line>` (durable fallback readable via `kubectl logs`).
6. Exit code: `0` (all ok) / `1` (any step failed) / `2` (spec error) / `3` (unexpected internal error — still attempt steps 4–5 where possible).

**`runner/Dockerfile`:** `FROM python:3.12-slim` → `RUN pip install --no-cache-dir httpx mcp` → `COPY runner.py /opt/runner/runner.py` → `USER nobody` → `ENTRYPOINT ["python", "/opt/runner/runner.py"]`. Target < 60 MB.

**Tests (`tests/test_runner.py`, no k8s involved; run the runner as a subprocess):** fixtures — (a) mock target: stdlib `http.server` in a thread on 127.0.0.1:9100 with `GET|POST /echo` (200, JSON `{"method","path","content-type","body": <parsed json or raw text>}`), `GET /status/<code>` (that code, body `{"status": <code>}`), `GET /sleep?sec=N` (N ≤ 30), `GET /big` (200, ~1 MB of repeated text); (b) mock MCP server: a FastMCP app with tool `echo(text: str) -> f"echo: {text}"` and tool `boom()` (raises), served via `mcp.streamable_http_app()` + uvicorn in a thread on 127.0.0.1:9101; (c) a result sink: `/api/results` handler on the mock target recording POSTs (auth-checked) to a list file. Cases: **(a)** single api step (POST /echo, json body) → exit 0, `RESULT_JSON` parses, step ok, `http_status` 200, body echo round-trips; **(b)** api step to `/status/500` → exit 1, step `ok: false`, capture shows `http_status` 500; **(c)** two-step spec, first fails, `fail_fast` true → only one step in result; **(d)** `fail_fast` false → both present, exit 1; **(e)** mcp step `echo` → result step contains `echo: hi`; **(f)** mcp step `boom` → `is_error`/failed; **(g)** invalid spec (bad type) → exit 2, `RUNNER_ERROR` on stderr; **(h)** with `RESULT_ENDPOINT` pointed at the sink (+ token) → sink received exactly one POST with matching `pod`/`job`/`result`, and the `Authorization` header carried the token; **(i)** `/big` body truncated to `CAPTURE_MAX_BYTES` with `truncated: true`; **(j)** last stdout line starts with `RESULT_JSON=` and parses as case (a)'s result.

**Acceptance criteria.**
- [ ] All cases (a)–(j) pass via `uv run pytest` (subprocess runner; mocks in-thread).
- [ ] `docker build -t job-scheduler-mcp-runner:local runner/` succeeds, image < 60 MB; `docker run --rm -e JOB_SPEC='{"steps":[{"type":"api","url":"https://httpbingo.org/get"}]}' job-scheduler-mcp-runner:local` prints a progress line, a `RESULT_JSON=` line with `http_status` 200, exits 0.

---

### JSM-3 · k8s object mapping: Job/CronJob build + validation (incl. SSRF guard)

| | |
|---|---|
| Type | Story |
| Story points | 8 |
| Depends on | JSM-1 (config keys + package layout) |

**Goal.** The server's k8s layer: the payload/trigger/options **pydantic models** (the contract of `create_job`), **validation** (names, cron grammar, time, SSRF guard, size caps), the **`kubernetes-asyncio` client wrapper**, and the **object builders** that turn a job definition into a `batch/v1 Job` or `CronJob`.

**Payload models (`models.py`):**

```python
class ApiStep(BaseModel):
    type: Literal["api"]
    name: str | None = Field(None, max_length=64)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    url: str                                   # validated: http/https + guard below
    headers: dict[str, str] = {}
    query: dict[str, str] = {}
    body: Any | None = None                    # any JSON-serializable value
    timeout_seconds: float | None = None       # ≤ settings.MAX_STEP_TIMEOUT_SECONDS
    fail_on_status: int = Field(400, ge=100, le=599)

class McpStep(BaseModel):
    type: Literal["mcp"]
    name: str | None = Field(None, max_length=64)
    url: str                                   # target MCP server streamable-HTTP endpoint; same guard
    tool: str = Field(..., min_length=1, max_length=128)
    arguments: dict[str, Any] = {}
    headers: dict[str, str] = {}
    timeout_seconds: float | None = None

class JobPayload(BaseModel):
    steps: list[ApiStep | McpStep]            # 1..settings.MAX_STEPS
    fail_fast: bool = True

class JobTrigger(BaseModel):
    type: Literal["at", "now", "cron"]
    at: datetime | None = None                 # required iff type=at
    cron: str | None = None                    # required iff type=cron
    timezone: str | None = None                # IANA; default settings.SERVER_TIMEZONE

class JobOptions(BaseModel):
    ttl_seconds: int | None = Field(None, ge=0)            # else settings.DEFAULT_TTL_SECONDS
    active_deadline_seconds: int | None = Field(None, ge=60)  # else settings.DEFAULT_ACTIVE_DEADLINE_SECONDS
    backoff_limit: int | None = Field(None, ge=0, le=16)    # else settings.DEFAULT_BACKOFF_LIMIT
    backoff_limit_seconds: int | None = Field(None, ge=1)   # else settings.DEFAULT_BACKOFF_LIMIT_SECONDS
    suspend: bool | None = None                # cron: start paused; ignored for one-shots
```

`JobDefinition = {name: str, description: str | None, trigger, payload, options: JobOptions | None}`.

**Validation (`validate_definition(settings, d) -> ValidatedDefinition` — all failures raise `ValidationError` with one clear message; run before any k8s call):**
- `name`: regex `^[a-z0-9]([a-z0-9-]{0,61})[a-z0-9]$|^[a-z0-9]$`; length caps by kind: one-shot ≤ 63, **cron ≤ 48** (room for k8s' spawned-Job suffix and our manual-run suffix).
- `trigger.at`: required when `type=at`; **must be in the future** (else: "trigger 'at' is in the past — use type 'now', or create with a future time"); tz-aware or naive (naive ⇒ interpreted as `SERVER_TIMEZONE`); stored normalized to UTC.
- `trigger.cron`: required when `type=cron`. Grammar = k8s' 5-field vixie-cron subset (minute 0-59, hour 0-23, day-of-month 1-31, month 1-12, day-of-week 0-7 with 0 and 7 = Sunday; fields: `*`, numbers, `a-b`, `*/s`, `a-b/s`, comma lists). **Conversions the server performs before handing to k8s:** month names `JAN…DEC` → 1-12; day-of-week names `SUN…SAT` → 0-6 (case-insensitive); aliases `@yearly|@annually → "0 0 1 1 *"`, `@monthly → "0 0 1 * *"`, `@weekly → "0 0 * * 0"`, `@daily|@midnight → "0 0 * * *"`, `@hourly → "0 * * * *"`; `@reboot` ⇒ rejected ("not expressible as a k8s cron"). The final expression is parse-checked with `croniter` (friendly errors); the **converted** expression is what goes into `spec.schedule` and the `schedule` annotation. `trigger.timezone`: IANA-valid, else settings.SERVER_TIMEZONE.
- **Step URL guard (SSRF) — applied to every `api`/mcp step `url`:** scheme must be `http`/`https`; take the hostname: (1) if it is an IP literal: reject when it falls in loopback (`127/8`, `::1`), link-local (`169.254/16`, `fe80/10` — **this is what blocks the cloud metadata endpoint 169.254.169.254**), unspecified (`0.0.0.0`, `::`), RFC 1918 (`10/8`, `172.16/12`, `192.168/16`) or CGNAT (`100.64/10`) — **unless `settings.ALLOW_PRIVATE_NETS` is true** (error message names the blocked range); (2) if `settings.ALLOWED_HOSTS` is non-empty: hostname (lowercased) must equal an entry or be a dot-suffix of a `*.suffix` entry (`h == e` or `h.endswith("." + e[2:])`) — `*.example.com` matches `api.example.com` but NOT `example.com` nor `evil-example.com`; non-match ⇒ reject listing the configured allowlist. (Documented limitation: hostnames are not DNS-resolved at create time — a name that *resolves* to an internal IP is not caught; the trust boundary is the token-authenticated client, and the runner re-executes only server-approved specs. This is stated in the server README.)
- Payload sizing: `len(payload.model_dump_json()) ≤ settings.PAYLOAD_MAX_BYTES` (else "payload too large (N KB > cap) — shrink body/arguments"); step count ≤ `MAX_STEPS`; every step `timeout_seconds ≤ MAX_STEP_TIMEOUT_SECONDS`.
- `RUNNER_IMAGE` non-empty (else "RUNNER_IMAGE not configured on the server — set it before creating jobs").

**k8s client (`k8s/client.py`)** — async wrapper over `kubernetes_asyncio`: config resolution: `K8S_API_URL` set ⇒ direct `host=K8S_API_URL`, `token=K8S_API_TOKEN` (verify_ssl False); elif in-cluster; else kubeconfig. Methods (all scoped to `settings.NAMESPACE`): `create_job(job)`, `create_cron(cron)`, `get_job(name)`, `get_cron(name)`, `list_managed_jobs()` (labelSelector `job-scheduler.mcp/managed-by=job-scheduler-mcp`), `list_managed_crons()` (same selector), `list_jobs_of_cron(cron_name)` (labelSelector `batch.kubernetes.io/cronjob-name=<cron>` OR our `job-scheduler.mcp/cron=<cron>` — union, client-side dedupe by name), `patch_job(name, json_patch_body)` (merge-patch), `unsuspend_job(name)` / `suspend_job(name)` (patch `spec.suspend`), `patch_job_annotations(name, {k: v})`, `delete_job(name)` / `delete_cron(name)` (DELETE, `propagationPolicy=background`), `list_pods_of_job(job_name)` (labelSelector `batch.kubernetes.io/job-name=<job>`), `get_pod_logs(pod_name, tail_lines=200, container="runner")`, `get_namespace(name)`. Typed errors: `K8sNotFound` / `K8sConflict` / `K8sBadRequest` (wrapping 404/409/422 with the API server's message).

**Object builders (`k8s/build.py`) — exact mapping:**

- **Common labels** (on the Job or CronJob metadata, and on `cronjob.jobTemplate.metadata.labels` so spawned run-Jobs inherit): `job-scheduler.mcp/managed-by: job-scheduler-mcp`, `job-scheduler.mcp/name: <name>`, `job-scheduler.mcp/trigger: at|now|cron`. Optional `description` ⇒ annotation `job-scheduler.mcp/description` (≤ 1 KB, truncate).
- **Runner pod template** (identical for Jobs and the cron jobTemplate): `spec.serviceAccountName = settings.MY_SERVICE_ACCOUNT_NAME`; `spec.restartPolicy = "Never"`; `spec.ttlSecondsAfterFinished = options.ttl_seconds or settings.DEFAULT_TTL_SECONDS`; `spec.backoffLimit = options.backoff_limit or settings.DEFAULT_BACKOFF_LIMIT`; when backoffLimit > 0: `spec.backoffLimitSeconds = options.backoff_limit_seconds or settings.DEFAULT_BACKOFF_LIMIT_SECONDS`; when an active deadline resolves non-empty: `spec.activeDeadlineSeconds`; one container, name `runner`, `image = settings.RUNNER_IMAGE`, env: `JOB_SPEC = payload.model_dump_json()`; `JOB_NAME = <name>`; `STEP_TIMEOUT_SECONDS = str(settings.DEFAULT_STEP_TIMEOUT_SECONDS)`; `CAPTURE_MAX_BYTES = str(settings.CAPTURE_MAX_BYTES)`; `RESULT_ENDPOINT = settings.RESULT_SERVICE_URL` (omit when empty); `RESULT_TOKEN = settings.MCP_AUTH_TOKEN` (omit when empty); `POD_NAME`/`POD_NAMESPACE` via downward API (`fieldPath: metadata.name` / `metadata.namespace`). No ports, volumes, or resources.
- **`now`** ⇒ `batchv1.Job(metadata.name=<name>, labels, annotations), spec.suspend=False` + template.
- **`at`** ⇒ same, `spec.suspend=True`, plus annotation `job-scheduler.mcp/scheduled-start = <at as RFC3339 UTC, second precision>`.
- **`cron`** ⇒ `batchv1.CronJob(metadata.name=<name>, labels, annotation job-scheduler.mcp/schedule = converted expression), spec.schedule=<converted>, spec.timezone=<resolved>` (set only when `settings.CRON_TIMEZONE_SUPPORTED`), `spec.suspend = options.suspend or False`, `spec.startingDeadlineSeconds = 60`, `spec.successfulJobsHistoryLimit = 10`, `spec.failedJobsHistoryLimit = 10`, `spec.concurrencyPolicy = settings.CRON_CONCURRENCY_POLICY`, `jobTemplate` = common labels + template above.

**Tests** with an in-process fake API server (`tests/fake_k8s.py`, an `http.server` in a thread; the client is pointed at it via `K8S_API_URL`/`K8S_API_TOKEN`): it implements `POST /apis/batch/v1/namespaces/{ns}/jobs`, `…/cronjobs`, `GET` (list, honoring `labelSelector` `k=v[,k=v]` and by-name), `PATCH` (merge), `DELETE` (cascading to fake owned objects), `GET /api/v1/namespaces/{ns}/pods(/{name}/log)?labelSelector=`, `GET /api/v1/namespaces/{ns}`; stores objects in memory; 404/409 semantics. The fake is reused as-is by JSM-8 (lifted into `mocks/fake_k8s.py`). Cases: **(a)** `now` job → captured Job body: `suspend=false`, runner container env `JOB_SPEC` parses back to the payload, SA, ttl, labels; **(b)** `at` job → `suspend=true` + `scheduled-start` = expected UTC string; **(c)** cron `@daily` + `timezone: "Europe/Berlin"` → `spec.schedule="0 0 * * *"`, `spec.timezone="Europe/Berlin"`, `concurrencyPolicy="Forbid"`, ttl inside jobTemplate, `successfulJobsHistoryLimit=10`; **(d)** past `at` rejected; **(e)** bad name rejected; **(f)** `http://169.254.169.254/latest/meta-data/` rejected (default config); same URL accepted with `ALLOW_PRIVATE_NETS=true`; **(g)** `ALLOWED_HOSTS="*.example.com"`: `https://api.example.com/x` accepted, `https://example.com/x` rejected, `https://evil-example.com/x` rejected; **(h)** oversize payload rejected with the cap in the message; **(i)** `@reboot` rejected; month name `JAN` converted to `1`; **(j)** cron `name` of 49 chars rejected, 48 accepted.

**Acceptance criteria.**
- [ ] All cases (a)–(j) pass; `uv run pytest` green.
- [ ] `create_job`/`create_cron` against the fake leave exactly the objects specified (assert full body equality on the key fields, not just substrings).

---

### JSM-4 · Scheduler loop (start due one-shots) + result-recording endpoint

| | |
|---|---|
| Type | Story |
| Story points | 5 |
| Depends on | JSM-3 (client + label/annotation keys + models) |

**Goal.** The two pieces of server-side *time*: (1) the loop that starts "run at a later date" jobs when their moment arrives; (2) the HTTP endpoint where runners deliver their captured results, which the server records onto the Job as an annotation (making results queryable after the pod is gone). All state lives on the k8s objects ⇒ the server is restart-safe.

**Scheduler loop (`scheduler/loop.py`), started as an asyncio task from the app lifespan (when `SCHEDULER_ENABLED`):**
- Every `SCHEDULER_TICK_SECONDS`: list managed Jobs in `NAMESPACE`; a Job is **due** iff `spec.suspend is True` AND it has annotation `job-scheduler.mcp/scheduled-start` AND that time (UTC) ≤ now. For each due job, sequentially, in `scheduled-start` order: re-`GET` it (optimistic check — if `spec.suspend` is already `False`, skip: already started); else **one** merge-PATCH: `{"spec": {"suspend": false}, "metadata": {"annotations": {"job-scheduler.mcp/started-at": <now RFC3339Z>}}}`. If `now - scheduled-start > 60 s` log `job.started_late {job, scheduled_at, started_at, lag_s}` and count a metric (this is also the catch-up path after a server outage — the job starts as soon as the loop sees it).
- On startup (before the first tick) log `scheduler.start {namespace, managed_jobs, due_now}`.
- **Single-writer assumption:** the deployment runs exactly one replica (the chart pins `replicaCount: 1`). If an operator scales to > 1, double-attempts are harmless (the re-GET before PATCH makes unsuspend idempotent); document this in the chart NOTES.
- The loop never creates cron runs — the k8s cronjob controller owns cron scheduling.
- `GET /readyz` becomes real here: 200 `{"ready": true}` iff `get_namespace(NAMESPACE)` succeeds within 2 s, else 503 `{"ready": false, "reason": …}`. `/healthz` stays a process-liveness check.

**Result endpoint `POST /api/results`:**
- Guard: when `MCP_AUTH_TOKEN` is set, require `Authorization: Bearer <token>` (constant-time compare; full middleware is JSM-6 — the check exists here so the route is never unguarded).
- Body (from the runner, §JSM-2): `{"job": <k8s Job object name — derived by the runner as POD_NAME.rsplit("-",1)[0], valid for one-shot Jobs and cron-spawned Jobs alike>, "namespace": str, "pod": str, "result": object}`.
- Checks: `body.namespace == settings.NAMESPACE` else 403; `GET /jobs/<body.job>` → 404 if missing; the object must carry label `job-scheduler.mcp/managed-by: job-scheduler-mcp` else 403 (a runner of a foreign job cannot write onto it).
- Serialize `body.result` to compact JSON; if it exceeds `RESULT_ANNOTATION_CAP`, truncate deepest captured strings first (step `body`/`result` fields, in reverse step order) until it fits, and set `result.truncated = true`. Then merge-PATCH the Job annotations: `job-scheduler.mcp/result = <json string>`, `job-scheduler.mcp/result-at = <now RFC3339Z>` (last write wins — with `backoffLimit > 0`, a retried pod re-POSTs and the latest attempt is recorded).
- Respond 200 `{"recorded": true}`; k8s errors ⇒ 502 (the runner retries either way; the stdout fallback remains).
- Log `results.post {job, pod, bytes, status}`.

**App wiring:** lifespan starts/stops the loop task; the route is added to `http/app.py`.

**Tests** (reusing JSM-3's fake, which here also serves `GET /api/v1/namespaces/{ns}` and records PATCHes; seed it with a suspended managed Job):
- (a) job with `scheduled-start = now - 1s` → after one tick: fake received a PATCH with `spec.suspend=false` **and** the `started-at` annotation; (b) job with `scheduled-start = now + 3600s` → untouched; (c) a job the fake has already flipped to `suspend=false` → no second PATCH; (d) results endpoint: valid POST (matching namespace, managed label, bearer token) → fake records an annotation patch whose `result` JSON round-trips the posted result; (e) namespace mismatch → 403; unknown job → 404; unmanaged job → 403; wrong/missing token → 401; (f) an 80 KB result is truncated to `RESULT_ANNOTATION_CAP` with `truncated: true`; (g) `/readyz` → 200 with the fake up, 503 with it down.

**Acceptance criteria.**
- [ ] Cases (a)–(g) pass; `uv run pytest` green.
- [ ] Manual smoke: `SCHEDULER_TICK_SECONDS=1` against the fake; a seed job with `scheduled-start` = now+2s is unsuspended within ~3 s of server start (including the "server was down" variant: seed with a past time, start server, unsuspended within the first tick).

---

### JSM-5 · MCP tool surface (10 tools)

| | |
|---|---|
| Type | Story |
| Story points | 8 |
| Depends on | JSM-3 (models/client/builders), JSM-4 (loop + results) |

**Goal.** The MCP tools — the entire user-facing surface — implemented on the FastMCP instance from JSM-1 (`mcp/tools.py`, registered in `mcp/server.py`). All tool I/O is JSON-serializable pydantic models; every k8s 404 becomes a clean tool error; every call is logged (JSM-7 instruments).

**ID grammar (used by every tool):** `job/<name>` = one-shot; `cron/<name>` = cron job; `run/<job-name>` = one run, where `<job-name>` is a k8s Job name (a one-shot's own Job, or a cron's spawned/manual run-Job). Run entries always additionally carry the logical name (`job-scheduler.mcp/name` label). **State vocabulary:** one-shot → `scheduled` (suspended, start pending or due) / `running` / `succeeded` / `failed`; cron → `active` / `paused`.

**Shared helper — result resolution** (used by `get_job`, `get_run`, `list_runs`): for a Job, (1) annotation `job-scheduler.mcp/result` present ⇒ `{"source": "annotation", "result": <parsed>}`; (2) else a terminated pod exists ⇒ fetch logs (tail 200 lines), find a line starting with `RESULT_JSON=` ⇒ `{"source": "logs", "result": <parsed json after the prefix>}`; (3) else a pod exists ⇒ `{"source": "logs", "raw": <log tail, ≤ 16 KB>}`; (4) else `null` (still running, or no pod yet).

**Tools:**

1. **`list_jobs(kind: Literal["one_shot","cron","all"] = "all", include_finished: bool = True, limit: int = 50 (1..200), offset: int = 0)`**
   Lists managed Jobs + managed CronJobs. Classification: a Job with an ownerReference to a CronJob is a **cron run** — excluded from the one-shot list (it appears under the cron's `recent_runs`); a Job with label `trigger=at` and `suspend=true` ⇒ `scheduled`; `at`/`now` unsuspended ⇒ from Job conditions (`running`/`succeeded`/`failed`); a CronJob ⇒ `active`/`paused` (`spec.suspend`). `include_finished=false` hides terminal one-shots (`succeeded`/`failed`) and keeps crons. Output: `{"jobs": [{"id", "name", "kind": "one_shot"|"cron", "state", "trigger": <human string: "at 2026-10-05T09:00:00Z (in 2d 4h)" | "immediate" | "cron: 0 9 * * * (Europe/Berlin)" | "cron (paused): …">, "next_start": <RFC3339 | null — for `at`: the annotation; for `now`: null; for cron: next occurrence computed with croniter from now in the cron's timezone — display only, k8s is authoritative>, "started_at"/"finished_at": <from conditions | null>, "pod": <name|null>, "has_result": bool}], "counts": {"one_shot": n, "cron": n, "running": n, "failed": n, "total": n}, "limit"/"offset"}`.
2. **`create_job(name: str, trigger: JobTrigger, payload: JobPayload, options: JobOptions | None = None, description: str | None = None)`**
   Run `validate_definition` (JSM-3 — name/cron/at/URL-guard/size; any failure ⇒ tool error, no k8s call). Build + `create_job`/`create_cron` (JSM-3 builders; `options.suspend` honored for crons). 409 ⇒ "a job/cron named 'X' already exists — delete it first or pick another name". Output: `{"id": "job/…"|"cron/…", "kind", "name", "state": <scheduled|running|active|paused>, "next_start": <as in list_jobs | "immediate">, "k8s_object": {"kind": "Job"|"CronJob", "name", "namespace"}}`.
3. **`get_job(id: str)`**
   Parse id. One-shot: GET Job (404 ⇒ "no job named X (checked one-shots and crons)"). Output: `{"id", "name", "kind": "one_shot", "state", "trigger": <human string from labels/annotations>, "payload": <JobPayload parsed back from the runner container env JOB_SPEC>, "options": {"ttl_seconds", "active_deadline_seconds", "backoff_limit"}, "description": <annotation|null>, "scheduled_start"/"started_at": <annotations|null>, "conditions": <list of {type, status, reason, message, last_transition_at}>, "pod": {"name", "phase", "container": {"state", "reason", "message", "exit_code"} | null}, "result": <result-resolution helper>, "annotations": {scheduled-start, started-at, result-at}}`. Cron: GET CronJob; same core fields (`state` = active/paused, `trigger` = `cron: <expr> (<tz>)`, payload/options from the jobTemplate) + `{"schedule", "timezone", "concurrency_policy", "starting_deadline_seconds", "history_limits": [s, f], "last_scheduled_time", "recent_runs": [last 10: {"run_id", "job_name", "state", "started_at", "finished_at", "manual": bool, "has_result"}]}`.
4. **`delete_job(id: str)`**
   One-shot: note `result_was_recorded` (annotation present?) → DELETE Job (background propagation — a running pod is terminated with it). Cron: count owned run-Jobs (JSM-3 `list_jobs_of_cron`) → DELETE CronJob (the controller's ownerReferences GC the run-Jobs and their pods; TTL also cleans finished ones). Output: `{"deleted": id, "k8s_kind", "result_was_recorded": bool, "owned_jobs_deleted": int|null (cron only)}`. Deleting a *scheduled* one-shot = cancelling it; say so in the output `details` string.
5. **`trigger_job(id: str)`**
   One-shot `scheduled` ⇒ unsuspend now (start early) ⇒ `{"started": true, "run_id": "run/<job-name>", "started_late": false, "note": "started before its scheduled time"}`. One-shot `running`/terminal ⇒ error "already started/finished — create a new job" (point at `get_job` for the result). Cron (active **or** paused — an explicit manual override) ⇒ create a manual run-Job: name `<cronname>-m<6 lowercase hex rand>` (fits the ≤ 63 cap given JSM-3's cron name ≤ 48); metadata labels = managed-by + `trigger: cron` + `name: <cronname>` + `cron: <cronname>` + `manual: "true"`; annotation `trigger-reason: manual`; spec = clone of the CronJob's `jobTemplate.spec` (env/JOB_SPEC/ttl/backoff/SA as-is); **no ownerReference** (it must not count against the cron's history limits or be GC'd by the cron controller — its own `ttlSecondsAfterFinished` cleans it; listing picks it up via the `job-scheduler.mcp/cron` label). Output: `{"run_id": "run/<manual-job-name>", "state": "running", "manual": true, "cron_name": "<cronname>"}` (the manual job name already embeds the cron name, so the run id follows the single `run/<job-object-name>` grammar).
6. **`pause_job(id: str)`** / 7. **`resume_job(id: str)`**
   Cron ⇒ merge-PATCH `spec.suspend` true/false ⇒ output `{"paused": true|false, "state": "paused"|"active", "next_start": <after resume: next croniter occurrence | null>}`. One-shot `scheduled` ⇒ pause: `suspend=true` (defer — the loop skips suspended jobs); resume: unsuspend ⇒ job starts **now** (possibly late) ⇒ output `{"started": true, "started_late": bool, "lag_s"}`. One-shot `running`/terminal ⇒ error "cannot pause a running/completed one-shot — delete it instead".
8. **`list_runs(job_id: str, status: Literal["running","succeeded","failed"] | None = None, limit: int = 20 (1..100), offset: int = 0)`**
   `job/<one-shot>` ⇒ the Job itself is the run (its pods = attempts) → one entry. `cron/<name>` ⇒ all Jobs with ownerRef-CronJob-`<name>` **or** label `job-scheduler.mcp/cron=<name>` (manual), newest first (sort `creationTimestamp` desc). Entry: `{"run_id": "run/<job-object-name>", "job_name": <logical, from label>, "cron_name": <for cron runs>, "kind": "one-shot"|"cron-spawned"|"manual", "state": <from Job conditions: Active⇒running, Succeeded, Failed>, "attempts": <pod count / backoff info>, "started_at", "finished_at": <from conditions | null>, "has_result": bool}`. `status` filters by `state`. Output `{"runs": […], "total"}`.
9. **`get_run(run_id: str)`**
   Resolve to a Job (strip `run/`; for cron runs the job name may carry the cron prefix — look it up directly, then read its labels for `cron_name`). Output: `{"run_id", "job_name", "cron_name": str|null, "kind", "state", "attempts": [{"pod", "phase", "exit_code", "reason"}], "started_at", "finished_at", "result": <result-resolution helper>}`.
10. **`get_overview()`**
    One-call dashboard: `{"namespace", "runner_image", "auth": "on"|"off", "counts": {"one_shot": {"total", "scheduled", "running", "succeeded", "failed"}, "cron": {"total", "active", "paused"}, "runs": {"total_jobs_in_ns_managed", "failed_last_24h"}}, "due_soon": [{"id", "next_start"} — scheduled one-shots within the next hour], "alerts": [e.g. "job X running > 24 h (no activeDeadline)", "N jobs failed in the last hour"], "scheduler": {"tick_seconds", "enabled", "last_tick_at"}}` — computed from the two list calls + croniter.

**Tests.** (i) Direct function tests against the JSM-3/4 fake, seeded with objects: empty `list_jobs`; create a `now` job (fake records it) → `get_job` returns the payload parsed from env + `result.source == "logs"` when the fake's pod is terminated with a `RESULT_JSON=` log line; delete → gone; create an `at` job (future) → `list_jobs` shows `scheduled` with the right `next_start`; `trigger_job` on it → fake got the unsuspend PATCH; create a cron → `list_runs` empty → fake injects a spawned Job (ownerRef + labels, Succeeded, with result annotation) + a manual Job → `list_runs` returns 2 entries sorted newest-first with correct `kind`; `get_run` on the spawned one resolves the annotation result; `pause_job`/`resume_job` on the cron → PATCHes observed; `delete_job` on the cron → DELETE recorded; duplicate name → 409-derived error message; unparseable id → clean error. (ii) Protocol test: serve `create_app` with uvicorn in a thread; real `mcp` client session over streamable-HTTP (token when set) → `list_tools` returns exactly the 10 tool names; one full round-trip (`create_job` now → `get_job`) over the wire.

**Acceptance criteria.**
- [ ] All (i) scenarios pass; the (ii) protocol test passes (10 tools, names as specified).
- [ ] `uv run pytest` green; every tool's output model matches the shapes above exactly (schema-assert a recorded response of each tool in tests).

---

### JSM-6 · Bearer auth middleware + redaction

| | |
|---|---|
| Type | Story |
| Story points | 3 |
| Depends on | JSM-1 (app), JSM-4 (`/api/results` exists to guard) |

**Goal.** Authentication for the server's HTTP surface and a consistent redaction rule so the auth token never appears in logs, tool outputs, or recorded results.

**Middleware (Starlette, wraps the whole app in `http/app.py`):**
- Guarded: everything **except** `GET /healthz`, `GET /readyz`, `GET /metrics`. In practice that means `/mcp*` (all streamable-HTTP traffic) and `POST /api/results`.
- When `MCP_AUTH_TOKEN` is empty: allow all requests; on first startup log `auth.open "MCP_AUTH_TOKEN not set — the server is UNAUTHENTICATED; set it in production"`.
- When set: require header `Authorization` to equal `Bearer <token>` compared with `hmac.compare_digest`; else **401** `{"error": "unauthorized"}` (for `/mcp` this rejects the connection before session init — standard for token-guarded streamable-HTTP servers; SDK clients pass `headers={"Authorization": …}`).
- The same token is what the server injects into runner pods as `RESULT_TOKEN` (JSM-3 mapping) and what `/api/results` expects — one token guards both directions.
- The token value must never reach logs: a logging filter drops/replaces any occurrence of the raw token string in any log payload; header dicts in any logged/recorded structure redact keys `Authorization`, `Proxy-Authorization`, `Cookie` (case-insensitive) to `"REDACTED"`. The runner applies the same header-redaction rule to captured response headers before POSTing results (JSM-2's capture is the place — add: response header dict with those keys redacted). The token also must never appear in any MCP tool output (the result annotation is built from redacted captures).

**Tests:** (a) token unset → `/mcp` + `/api/results` reachable without auth; startup log contains the warning; (b) token set, request without header → 401 on both; wrong token → 401; correct → passes (200-ish downstream); (c) `/healthz`, `/readyz`, `/metrics` reachable without a token while `MCP_AUTH_TOKEN` is set; (d) end-to-end capture: run a flow whose logged/annotated result contains an `Authorization` response header → assert the value is `REDACTED` in the annotation and nowhere in the captured log stream (caplog scan for the raw token = zero hits).

**Acceptance criteria.**
- [ ] Cases (a)–(d) pass; `uv run pytest` green.
- [ ] A client speaking MCP with `Authorization: Bearer <token>` completes initialize + a tool call; the same client without it gets 401.

---

### JSM-7 · Observability: structured logs, Prometheus metrics, probes

| | |
|---|---|
| Type | Story |
| Story points | 3 |
| Depends on | JSM-4 (loop + results endpoint), JSM-5 (tools) |

**Goal.** Operability: every significant event as a structured JSON log line with a stable `event` name, a Prometheus `/metrics` endpoint, and final probe semantics for the chart.

**Log events (name + fields; emitted at the sites named):**
`server.startup` {port, namespace, runner_image, auth, scheduler} — boot; `scheduler.tick` {jobs_seen, due, started, skipped, tick_ms} — each loop iteration; `job.started_late` {job, scheduled_at, started_at, lag_s} — loop; `job.created` {id, kind, trigger, steps, payload_bytes} / `job.deleted` {id, kind, result_was_recorded} / `cron.created` / `cron.deleted` {owned_jobs} — tool layer; `run.manual` {cron, job} — `trigger_job`; `results.post` {job, pod, bytes, http_status} — endpoint; `tool.call` {tool, id, duration_ms, ok, error} — wrapper around every tool dispatch; `k8s.error` {op, kind, name, code, message} — client wrapper (every non-2xx).

**Prometheus `/metrics`** (prometheus-client default registry; mounted when `METRICS_ENABLED`; unauthenticated like the health endpoints — it contains no secrets, the token is excluded by JSM-6):
- `jsm_jobs_total{kind="one_shot"|"cron", state="…"}` — gauge, refreshed on every `list_jobs`/`get_overview` (and the scheduler tick).
- `jsm_runs_total{state, kind="one-shot"|"cron-spawned"|"manual"}` — gauge, same refresh points (from the label-filtered Job lists).
- `jsm_tool_calls_total{tool, ok="true"|"false"}` — counter + `jsm_tool_call_duration_seconds{tool}` histogram — the tool dispatch wrapper.
- `jsm_scheduler_tick_seconds` histogram, `jsm_scheduler_due_jobs` gauge, `jsm_scheduler_late_starts_total` counter — the loop.
- `jsm_results_posts_total{status}` counter (200/4xx/5xx) + `jsm_result_bytes` histogram — the endpoint.
- `jsm_k8s_requests_total{op, status}` counter + `jsm_k8s_request_seconds{op}` histogram — the client wrapper.
- `jsm_up` gauge (1 while the process serves).

**Probes (final semantics; the chart sets the parameters):** `GET /healthz` → 200 `{"status":"ok","uptime_s"}` (process alive) — liveness: initialDelay 10 s, period 10 s, failure 3; `GET /readyz` → 200 only while the k8s API is reachable (JSM-4), 503 `{"ready":false,"reason"}` otherwise — readiness: initialDelay 5 s, period 10 s, failure 3; startup probe on `/healthz`: failure 3 × 10 s.

**Tests:** scripted sequence against the fakes (create job → tick unsuspends → runner-POST result → tool calls) then scrape `/metrics` (via ASGI transport): assert each family above exists with the expected label values; assert `jsm_tool_calls_total{tool="create_job",ok="true"}` ≥ 1 and a `jsm_results_posts_total{status="200"}` hit; caplog: each JSON line parses; the sequence contains `server.startup`, `job.created`, `scheduler.tick`, `job.started_late` (seed a late job), `results.post`, `tool.call`; the raw auth token appears in zero lines.

**Acceptance criteria.**
- [ ] All metric families present with the labels specified; log-event test passes; `uv run pytest` green.
- [ ] `curl -s localhost:8080/metrics` on a running dev instance (compose, JSM-8) shows the families after a create/delete cycle.

---

### JSM-8 · Local dev environment: images, compose, fake k8s API, e2e script, Makefile

| | |
|---|---|
| Type | Task |
| Story points | 3 |
| Depends on | JSM-1…JSM-7 (a complete server to run; the runner image of JSM-2) |

**Goal.** A one-command local environment that exercises the *whole* server against a fake k8s API — including the create → schedule → unsuspend → result-recording → tool-query flow — without a cluster, plus the runner's image and the build/test entry points.

**`mocks/fake_k8s.py`** — lift JSM-3's in-process test fake into a standalone `http.server` (port 8099, in-memory store, persistent across requests). Endpoint behavior (superset of JSM-3's): `POST /apis/batch/v1/namespaces/{ns}/jobs` and `…/cronjobs` (store; **409** on duplicate name); `GET …/jobs?labelSelector=` / `…/cronjobs?labelSelector=` (selector `k=v[,k=v]`); `GET/PATCH/DELETE …/jobs/{name}` and `…/cronjobs/{name}` (merge-patch; DELETE cascades to fake-owned children); `GET /api/v1/namespaces/{ns}` (200 canned); `GET /api/v1/namespaces/{ns}/pods?labelSelector=`; `GET …/pods/{name}/log`. **Runner simulation:** on Job create the fake auto-creates a pod `<job>-abcde` (labels `batch.kubernetes.io/job-name=<job>`, phase Running) and a background thread flips it to Succeeded after 5 s (and the Job to Succeeded with a finished condition); the pod log endpoint then returns canned lines including `[job <JOB_NAME> step 1/1] api GET … -> 200 OK` and a `RESULT_JSON={"pod":"…","namespace":"…","job":"<job>","exit":0,"finished_at":"…","steps":[{"index":1,"type":"api","ok":true,"duration_ms":12,"api":{"http_status":200,"headers":{},"body":"<echo of the JOB_SPEC first step url>"}}]}` line (i.e. the fake *pretends* the runner ran). For CronJobs: every `FAKE_CRON_INTERVAL` seconds (env, default 30) spawn a Job `<cron>-<5-char hash>` with ownerReference→CronJob, labels incl. `batch.kubernetes.io/cronjob-name=<cron>` + the managed-by/trigger/name labels, same 5 s auto-success.

**`mocks/mock_target.py`** — stdlib `http.server` on 9100: `GET|POST /echo` (200 JSON: method, selected request headers `content-type`/`x-test`, body parsed-or-raw); `GET /status/<code>`; `GET /sleep?sec=N` (N ≤ 30, then 200 `{"slept": N}`); `GET /big` (~1 MB text body).

**`mocks/mock_mcp.py`** — FastMCP app, tools `echo(text: str) -> f"echo: {text}"` and `boom()` (raises `RuntimeError("boom")`), served via `uvicorn` on 9101 (entrypoint `sh -c "pip install -q mcp uvicorn httpx && exec python /mocks/mock_mcp.py"` on `python:3.12-slim`).

**`docker-compose.yml`** — default network; services:
- `server`: build `.`; ports `8080:8080`; env: `NAMESPACE=default`, `MCP_AUTH_TOKEN=localtest`, `K8S_API_URL=http://fake-k8s:8099`, `K8S_API_TOKEN=dummy`, `RESULT_SERVICE_URL=http://server:8080`, `RUNNER_IMAGE=job-scheduler-mcp-runner:local`, `SCHEDULER_TICK_SECONDS=2`.
- `fake-k8s`: image `python:3.12-slim`; volumes `./mocks:/mocks`; command `python /mocks/fake_k8s.py`; env `FAKE_CRON_INTERVAL=30`.
- `mock-target`: image `python:3.12-slim`; volumes `./mocks:/mocks`; command `python /mocks/mock_target.py`.
- `mock-mcp`: as above (9101).

**`scripts/local_e2e.py`** — real `mcp` client (streamable-HTTP `http://localhost:8080/mcp`, `Authorization: Bearer localtest`); steps, each printing `PASS/FAIL <step>` (exit non-zero on any FAIL):
- **S1** `list_jobs` → zero items.
- **S2** `create_job(name="e2e-now", trigger={type:"now"}, payload=api step GET `http://mock-target:9100/echo` with header `x-test: 1` + json body)` → id `job/e2e-now`; poll `get_job` ≤ 30 s until `state` terminal → `succeeded`; `result.source` in {annotation, logs} and its step capture shows `http_status` 200 and the `x-test` header echo.
- **S3** `create_job(name="e2e-at", trigger={type:"at", at=now+3s}, payload=api step GET `http://mock-target:9100/sleep?sec=1`)` → `list_jobs` shows `scheduled` with `next_start` ≈ that time; after ~6 s `get_job` is `running`/`succeeded` and exposes `scheduled_start` **and** `started_at` annotations with `started_at - scheduled_start` < ~10 s (tick is 2 s).
- **S4** `create_job(name="e2e-cron", trigger={type:"cron", cron:"* * * * *"}, payload=api step GET `http://mock-target:9100/echo`)` → `list_jobs` shows an `active` cron; wait up to `FAKE_CRON_INTERVAL + 10` s → `list_runs("cron/e2e-cron")` ≥ 1 run, `kind` `cron-spawned`, terminal; `get_run` resolves a result.
- **S5** `trigger_job("cron/e2e-cron")` → new run with `kind` `manual` appears in `list_runs`; `trigger_job("job/e2e-at")` after completion → clean error (already finished).
- **S6** `create_job` with an api step url `http://169.254.169.254/latest/meta-data/` → rejected with the private-network message; then `delete_job` on `e2e-now`, `e2e-at`, `e2e-cron` → final `list_jobs` empty and `list_runs` for the cron shows the spawned run as deleted/gone.

**`Makefile`:** `build` (both docker images), `test` (`uv run pytest`), `run` (`uv run python -m job_scheduler_mcp` with a dev `.env`), `up`/`down` (compose), `e2e-local` (`make up` wait-healthy then `uv run scripts/local_e2e.py`).

**Acceptance criteria.**
- [ ] `make build` succeeds (server + runner images).
- [ ] `make test` green.
- [ ] `make up && make e2e-local` → **S1–S6 all PASS** from a clean docker state.

---

### JSM-9 · Helm chart

| | |
|---|---|
| Type | Task |
| Story points | 5 |
| Depends on | JSM-1 (the env-key names the ConfigMap must populate), JSM-6 (the token secret contract) |

**Goal.** The deployable chart `chart/` (in the implementation repo) that installs the server on any k8s cluster: ServiceAccount + Role + RoleBinding, single-replica Deployment, Service, ConfigMap, Secret, optional Ingress, NOTES.txt. **No subcharts** — the server has no database (k8s is the source of truth).

**`Chart.yaml`:** `name: job-scheduler-mcp`, `type: application`, `version: 0.1.0`, `appVersion: "0.1.0"`, description: "MCP server managing k8s Jobs/CronJobs whose payloads are HTTP API and/or MCP calls; native k8s batch resources as source of truth; runner image executes payloads."

**`values.yaml` (complete, with comments):**
```yaml
image:
  repository: job-scheduler-mcp
  tag: ""                 # empty ⇒ "latest"; the k3s import flow (JSM-10) sets the exact tag
  pullPolicy: IfNotPresent
imagePullSecrets: []
runnerImage:
  repository: job-scheduler-mcp-runner
  tag: ""                 # REQUIRED non-empty for job creation (server fails creation with a clear error otherwise)
  pullPolicy: IfNotPresent
replicaCount: 1           # MUST stay 1 — single writer for the unsuspend loop (see NOTES)
service:
  type: ClusterIP
  port: 8080
ingress:
  enabled: false
  className: ""
  host: ""
  annotations: {}
  tls: []
authToken: ""             # empty ⇒ chart generates randAlphaNum(32); NOTE: unpinned tokens rotate on every helm upgrade
config:                   # camelCase here → env keys below via the ConfigMap (JSM-1 master table)
  serverTimezone: "UTC"
  cronTimezoneSupported: true
  cronConcurrencyPolicy: "Forbid"
  schedulerTickSeconds: 10
  schedulerEnabled: true
  defaultTtlSeconds: 604800
  defaultBackoffLimit: 0
  defaultBackoffLimitSeconds: 10
  defaultActiveDeadlineSeconds: ""
  defaultStepTimeoutSeconds: 1800
  maxStepTimeoutSeconds: 3600
  captureMaxBytes: 65536
  payloadMaxBytes: 262144
  maxSteps: 10
  resultAnnotationCap: 65536
  allowedHosts: ""
  allowPrivateNets: false
  logLevel: "INFO"
  logJson: true
  metricsEnabled: true
resources:
  requests: {cpu: 50m, memory: 128Mi}
  limits:  {cpu: 500m, memory: 512Mi}
probes:
  livenessInitialDelay: 10
  readinessInitialDelay: 5
  startupFailureThreshold: 3
podAnnotations: {}
```
Values→env mapping (ConfigMap keys, 1:1 upper-snake): `serverTimezone→SERVER_TIMEZONE`, `cronTimezoneSupported→CRON_TIMEZONE_SUPPORTED`, `cronConcurrencyPolicy→CRON_CONCURRENCY_POLICY`, `schedulerTickSeconds→SCHEDULER_TICK_SECONDS`, `schedulerEnabled→SCHEDULER_ENABLED`, `defaultTtlSeconds→DEFAULT_TTL_SECONDS`, `defaultBackoffLimit→DEFAULT_BACKOFF_LIMIT`, `defaultBackoffLimitSeconds→DEFAULT_BACKOFF_LIMIT_SECONDS`, `defaultActiveDeadlineSeconds→DEFAULT_ACTIVE_DEADLINE_SECONDS`, `defaultStepTimeoutSeconds→DEFAULT_STEP_TIMEOUT_SECONDS`, `maxStepTimeoutSeconds→MAX_STEP_TIMEOUT_SECONDS`, `captureMaxBytes→CAPTURE_MAX_BYTES`, `payloadMaxBytes→PAYLOAD_MAX_BYTES`, `maxSteps→MAX_STEPS`, `resultAnnotationCap→RESULT_ANNOTATION_CAP`, `allowedHosts→ALLOWED_HOSTS`, `allowPrivateNets→ALLOW_PRIVATE_NETS`, `logLevel→LOG_LEVEL`, `logJson→LOG_JSON`, `metricsEnabled→METRICS_ENABLED`.

**Templates** (standard `_helpers.tpl` with name/fullname/labels/selector):
- `serviceaccount.yaml` — name `{{ include "job-scheduler-mcp.fullname" . }}-server`.
- `role.yaml` — Role in the release namespace, exactly: `batch/jobs` [create, get, list, watch, update, patch, delete, deletecollection]; `batch/jobs/status` [get, list, watch]; `batch/cronjobs` [create, get, list, watch, update, patch, delete, deletecollection]; `""/pods` [get, list, watch]; `""/pods/log` [get]; `""/namespaces` [get].
- `rolebinding.yaml` — binds the SA to the Role.
- `configmap.yaml` — the mapping table above (every `config.*` key).
- `secret.yaml` — `stringData: MCP_AUTH_TOKEN: {{ .Values.authToken | default (randAlphaNum 32) }}` (comment: pin `authToken` for a stable token across upgrades).
- `deployment.yaml` — `replicas: {{ .Values.replicaCount }}` + comment "keep at 1"; SA; container port 8080; env: `NAMESPACE` via downward API `fieldRef: metadata.namespace`; `MY_SERVICE_ACCOUNT_NAME` = the SA name; `RESULT_SERVICE_URL = http://<fullname>:<svc port>`; `RUNNER_IMAGE = <runnerImage.repository>:<runnerImage.tag or image.tag>`; `envFrom: [configMapRef, secretRef]`; probes (liveness `/healthz` initialDelay `probes.livenessInitialDelay`, readiness `/readyz` initialDelay `probes.readinessInitialDelay`, startup `/healthz` failureThreshold `probes.startupFailureThreshold`, all period 10 s); `resources` from values; `imagePullSecrets`; `podAnnotations`.
- `service.yaml` — `type`/`port` from values → targetPort 8080.
- `ingress.yaml` — conditional; path `/` (Prefix) → service; ships with commented nginx annotations for long-lived streamable-HTTP responses (`proxy-read-timeout: "3600"`, `proxy-send-timeout: "3600"`).
- `notes.txt` — service URL; token retrieval `kubectl -n <ns> get secret <fullname>-server-token -o jsonpath='{.data.MCP_AUTH_TOKEN}' | base64 -decode` (secret named `…-server-token`); an MCP client config snippet `{"url": "http://<fullname>.<ns>.svc.cluster.local:8080/mcp", "headers": {"Authorization": "Bearer <token>"}}`; warnings: replicaCount must be 1; `runnerImage` must be pullable by the nodes that may schedule runner pods; unpinned authToken rotates on upgrade.

**Acceptance criteria.**
- [ ] `helm lint chart/` clean.
- [ ] `helm template job-scheduler chart/ -n job-scheduler | kubectl apply --dry-run=client -f -` succeeds.
- [ ] Rendered manifests contain: the Role with exactly the six rule lines above; the Deployment with `replicas: 1`, the four direct env entries, both `envFrom` refs, the three probes with the configured delays, and the SA name; the Secret template's randAlphaNum fallback.
- [ ] `helm template … --set authToken=pinned --set config.allowedHosts='*.example.com' --set config.allowPrivateNets=true` renders those values into ConfigMap/Secret verbatim.

---

### JSM-10 · Deploy on the k3s cluster + end-to-end verification

| | |
|---|---|
| Type | Task |
| Story points | 5 |
| Depends on | JSM-2 (runner image), JSM-3…JSM-7 (complete server), JSM-9 (chart) |

**Goal.** Run it for real on the home k3s cluster and prove every capability end-to-end, leaving a written report in this plan's task directory (`cluster/` repo, `job-scheduler-mcp/`). The cluster has **no usable registry** for ad-hoc images ⇒ both images are built locally and imported onto the nodes with `k3s ctr`.

**Procedure (exact):**
1. Build on the agent box (Docker or podman present): `make build` ⇒ local tags `job-scheduler-mcp:local` and `job-scheduler-mcp-runner:local`.
2. Import onto **every** k3s node (runner pods may schedule anywhere): `docker save job-scheduler-mcp:local job-scheduler-mcp-runner:local | gzip | ssh <node> 'gunzip | k3s ctr images import'` (repeat per node; verify with `k3s ctr images ls | grep job-scheduler`).
3. `helm install job-scheduler-mcp ./chart -n job-scheduler --create-namespace \
   --set image.tag=local --set image.pullPolicy=Never \
   --set runnerImage.tag=local --set runnerImage.pullPolicy=Never \
   --set config.serverTimezone=Europe/Berlin`
   (release name = chart name ⇒ fullname/service/secret/deployment all `job-scheduler-mcp`, namespace `job-scheduler`; authToken left empty ⇒ generated; retrieve it per NOTES.txt).
4. Verification: `kubectl -n job-scheduler port-forward svc/job-scheduler-mcp 8080:8080 &`, then run `scripts/cluster_e2e.py` (implementation repo; a real `mcp` client against `http://localhost:8080/mcp` with the retrieved token). Checks:
   - **C1** `GET /healthz` → 200; `list_tools` → exactly the 10 tools.
   - **C2** MCP initialize **without** token → 401; with token → OK.
   - **C3** `create_job(name="e2e-now", trigger=now, payload=api GET https://httpbingo.org/headers)` → poll `get_job` ≤ 60 s → `succeeded`; `result` present (the runner's in-cluster POST to the service URL worked) and the capture shows httpbingo headers.
   - **C4** `create_job(name="e2e-mcp", trigger=now, payload=mcp step url=http://job-scheduler-mcp.job-scheduler.svc.cluster.local:8080/mcp, tool=get_overview, arguments={}, headers={Authorization: Bearer <token>})` → succeeds; `get_run` shows the `get_overview` JSON inside the result (the runner calling the server's own MCP endpoint).
   - **C5** `create_job(name="e2e-at", trigger=at now+2min, payload=api GET https://httpbingo.org/get)` → `list_jobs` shows `scheduled` with `next_start` ≈ 2 min out; after ≈ 2.5 min `get_job` terminal-success with `started_at - scheduled_start` within ~2 ticks (the unsuspend loop fired on time).
   - **C6** `create_job(name="e2e-cron", trigger=cron "* * * * *", payload=api GET https://httpbingo.org/get)` → `active`; `kubectl -n job-scheduler get cronjob e2e-cron -o yaml` shows `spec.timezone: Europe/Berlin`; wait > 2 min → `list_runs("cron/e2e-cron")` ≥ 2 runs, both terminal-success, `get_run` resolves results.
   - **C7** `trigger_job("cron/e2e-cron")` → a `manual` run appears in `list_runs`.
   - **C8** SSRF guard: `create_job` with api url `http://169.254.169.254/latest/meta-data/` **and** `https://kubernetes.default.svc` → both rejected with the private-network message; nothing is created.
   - **C9** failure path: `create_job(name="e2e-fail", trigger=now, payload=api GET https://httpbingo.org/status/500)` → `failed`; `get_job` shows the failure; the result annotation still recorded the 500 response (runner POSTs on failure too).
   - **C10** cleanup: `delete_job` on `e2e-now`, `e2e-at`, `e2e-fail`, `cron/e2e-cron` → `kubectl get jobs,cronjobs -n job-scheduler -l job-scheduler.mcp/managed-by=job-scheduler-mcp` → empty (spawned cron runs GC'd); `list_jobs` empty.
   - **C11** observability: `kubectl -n job-scheduler logs deploy/job-scheduler-mcp` shows JSON events (`job.created` ×5, `scheduler.tick`, `results.post` with 200s); `curl -s localhost:8080/metrics` (via the port-forward) contains `jsm_jobs_total` and `jsm_results_posts_total`.
5. Write the report (`job-scheduler-mcp/deployment-k3s.md` in the `cluster/` repo): commands run, token retrieval, per-check PASS/FAIL with the key outputs, the cleanup one-liner `kubectl -n job-scheduler delete jobs,cronjobs -l job-scheduler.mcp/managed-by=job-scheduler-mcp` (leftover manual), rollback note (`helm uninstall job-scheduler-mcp -n job-scheduler`; imported images remain — `k3s ctr images rm` per node), and current live state (leave the deployment installed, no jobs).

**Acceptance criteria.**
- [ ] C1–C11 all PASS (any FAIL ⇒ debug, fix, re-run the full suite).
- [ ] `job-scheduler-mcp/deployment-k3s.md` committed to the `cluster/` repo with the outputs; task-dir AGENTS.md updated.

---

### JSM-11 · Stretch: step chaining, MCP resources, `wait_for_run`

| | |
|---|---|
| Type | Story |
| Story points | 5 |
| Depends on | JSM-5 (tool surface; runner contract from JSM-2) |

**Goal.** The three usability upgrades, after the core is deployed:
- **(a) Step chaining.** Any string field of a step (`url`, `headers` values, `query` values, `body` leaves, `mcp` `arguments` leaves) may contain a template `{{steps.<i>.<path>}}` where `<i>` indexes an *earlier* step and `<path>` is a dot-path into that step's captured result (e.g. `{{steps.0.api.body.token}}`, `{{steps.1.mcp.result}}`, `{{steps.0.api.status}}`). **The runner resolves** templates just before executing a step (it holds all captures in memory; a missing path fails that step with `template path not found: …`); the **server validates** at create time that indices point to earlier steps and the syntax is well-formed. Test: two-step spec — step 1 `api GET /token` (mock target returns `{"token": "t-123"}`), step 2 `api GET /secret?token={{steps.0.api.body.token}}` (mock asserts it received `t-123`).
- **(b) MCP resources** (FastMCP `@mcp.resource`): `jobs://` — a markdown table of all managed jobs/crons (the `list_jobs` output, prompt-shaped, refreshed on read) and `runs://<run_id>` — the run's result JSON as resource text (fetched at read time via `get_run` resolution).
- **(c) `wait_for_run(run_id, timeout_seconds ≤ 1800, poll_seconds ≥ 5, default 10)`** — poll the k8s state until the run is terminal or the timeout: return `{"finished": true, "state", "result": <resolved>}` or `{"finished": false, "state": "running", "note": "still running after <n>s — poll again or use get_run"}`. Lets an LLM say "start the job and report the result" in one turn for runs up to 30 min.

**Acceptance criteria.**
- [ ] (a): the chaining test above passes (runner-level subprocess test + server validation rejects forward indices); (b): an MCP client can list resources (`jobs://`, `runs://…`) and read both with the expected content; (c): against the fake (5 s auto-success) `wait_for_run` returns `finished: true` with the result; with `timeout_seconds` < the success delay it returns `finished: false` promptly.
- [ ] `uv run pytest` still fully green.

---

## 10. Open items / out of scope (deliberately)

- **Image registry pipeline** for the two images (JSM-10 imports via `k3s ctr` on each node). A `registry:2` in-cluster + `crane push` (or GHCR) is the follow-up if this becomes a regularly updated service.
- **Multi-replica server** (leader election for the unsuspend loop) — the idempotent re-check makes >1 replicas merely redundant, not wrong; ticket it if ever needed.
- **Bodies > 256 KB** (`PAYLOAD_MAX_BYTES` cap on the env-carried spec) — the extension would mount a per-job ConfigMap as a file; not needed for typical API/MCP calls.
- **Runner pod resource limits** from server config (the template currently ships none — the runner is trivially light).
- **Alerting** — metrics are exposed (JSM-7); Prometheus rules/Alertmanager wiring into the cluster monitoring stack is a follow-up.
- **Multi-namespace management** (one server watching several namespaces) — the design is single-namespace by construction.
- **k8s version gating** — `spec.timezone` (≥ 1.27) and `backoffLimitSeconds` are the only version-sensitive fields; both degrade gracefully (pruned ⇒ UTC / k8s default 5 s), `CRON_TIMEZONE_SUPPORTED` makes it explicit.
- The stretch ticket JSM-11 is not part of the deploy-to-cluster path.
