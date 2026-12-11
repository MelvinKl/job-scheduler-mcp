# 5. Building Block View

## 5.1 Module map

```
job_scheduler_mcp/
├── __main__.py          process entrypoint (uvicorn)
├── config.py           pydantic-settings: Settings + get_settings (lru_cache)
├── log.py              JSON/plain formatters + get_logger
├── results.py          POST /api/results intake → annotation recorder
├── observability/
│   └── metrics.py      jsm_* Prometheus families
├── http/
│   └── app.py          create_app(): routes, AuthMiddleware, lifespan
├── mcp/
│   ├── server.py       create_mcp(settings, client): FastMCP + tools + host guard
│   └── tools.py        ToolContext + register_tools(): the 10 tools
├── k8s/
│   ├── client.py       K8sClient — async API access (in-cluster/kubeconfig)
│   ├── build.py        V1Job/V1CronJob/V1JobTemplate builders + label/annotation constants
│   ├── models.py       pydantic payload model (ApiStep/McpStep/JobTrigger/Payload/Options)
│   └── validation.py   validate_definition + validate_url (SSRF guard) + convert_cron
└── scheduler/
    └── loop.py         tick() + run_loop(): unsuspend due one-shots
runner/runner.py        single-file payload executor (httpx + mcp client)
mocks/fake_k8s.py       in-process fake k8s API (tests/dev)
tests/                  pytest suite (99 tests, ~81% branch coverage)
```

## 5.2 Building block responsibilities

### config.py — settings
- `Settings` (pydantic-settings): every env key the server uses (§5.3 of PLAN.md) — NAMESPACE (required), K8S_API_URL/TOKEN, MCP_HTTP_HOST/PORT, MCP_AUTH_TOKEN, SERVER_TIMEZONE, CRON_TIMEZONE_SUPPORTED, CRON_CONCURRENCY_POLICY, SCHEDULER_TICK_SECONDS, SCHEDULER_ENABLED, RUNNER_IMAGE, MY_SERVICE_ACCOUNT_NAME, RESULT_SERVICE_URL, DEFAULT_TTL_SECONDS, DEFAULT_BACKOFF_LIMIT(_SECONDS), DEFAULT_ACTIVE_DEADLINE_SECONDS, DEFAULT_STEP_TIMEOUT_SECONDS, MAX_STEP_TIMEOUT_SECONDS, CAPTURE_MAX_BYTES, PAYLOAD_MAX_BYTES, MAX_STEPS, RESULT_ANNOTATION_CAP, ALLOWED_HOSTS, ALLOW_PRIVATE_NETS, MCP_ALLOWED_HOSTS, LOG_LEVEL, LOG_JSON, METRICS_ENABLED.
- Fail-fast validation: missing NAMESPACE or invalid timezone raises at startup.

### log.py — logging
- JSON formatter (default) or plain (LOG_JSON=false); one JSON object per line with timestamp/level/event/attrs.

### results.py — result intake
- `POST /api/results`: namespace match (403), job exists (404), managed-by check (403), result present (400), then truncate to the annotation cap and record `job-scheduler.mcp/result` + `job-scheduler.mcp/result-at` on the Job (`patch_job_annotations`).

### observability/metrics.py
- jsm_* families: `jsm_health_up`, `jsm_jobs_total`, `jsm_tool_calls_total`, `jsm_tool_call_duration_seconds`, `scheduler_due_jobs`, `scheduler_late_starts_total`, `scheduler_tick_seconds`, `results_posts_total`, `result_bytes`.

### http/app.py — ASGI app
- `create_app(settings)`: builds Starlette app with routes `/healthz`, `/readyz`, `/metrics`, `/api/results`, mounts `/` → the FastMCP streamable-HTTP app.
- `AuthMiddleware`: bearer check on everything except `/healthz`, `/readyz`, `/metrics` (open mode when token unset + warning).
- Lifespan: session-manager start, scheduler task start/stop, client close. `/readyz` 503 when the namespace cannot be read (2 s timeout).

### mcp/server.py — FastMCP
- Creates the FastMCP instance (stateless HTTP, hosts per `MCP_ALLOWED_HOSTS`), registers the 10 tools, and owns the host-header guard.

### mcp/tools.py — the 10 tools
- `list_jobs`, `create_job`, `get_job`, `delete_job`, `trigger_job`, `pause_job`, `resume_job`, `list_runs`, `get_run`, `get_overview` — the full tool surface (see PLAN §6 for the grammar: ids `job/<name>`/`cron/<name>`/`run/<name>`).

### k8s/client.py — K8sClient
- Async API access: `create_job/get_job/list_managed_jobs/patch_job/delete_job`, `create_cron/get_cron/list_managed_crons/patch_cron/delete_cron`, `list_jobs_of_cron/list_pods_of_job/get_pod_logs`, `get_namespace`, `patch_job_annotations`.
- `load_kube_config` (kubeconfig) and `load_incluster_config` (in-cluster); explicit pydantic `Configuration` object to avoid the SSL error; K8sApiClient with connection pooling.
- Exceptions: `K8sNotFound`, `K8sConflict` (from the API) — both translated to user-facing ValueErrors at the tool boundary.

### k8s/build.py — object builders
- `build_job(settings, d)` — `now` → plain Job, `at` → suspended Job + annotation. `build_cron(...)` — native CronJob (history limits, Forbid concurrency, TTL, startingDeadlineSeconds 60). `build_manual_run_job(...)` — jobTemplate clone labeled `cron`+`manual`.
- All labels/annotations (see PLAN §5.1) are created here.

### k8s/models.py — pydantic shapes
- `ApiStep`, `McpStep`, `JobPayload`, `JobTrigger`, `JobOptions`, `JobDefinition`, `ValidatedDefinition`, `PayloadValidationError`.

### k8s/validation.py — validation + SSRF guard
- `validate_definition` — names (≤63 one-shot / ≤48 cron), steps (1..MAX_STEPS), payload cap, scheme check, `convert_cron` (aliases + month/name → 5-field), tz resolution (naive → server tz), future-time check.
- `validate_url` — http/https scheme; host allowlist (exact + `*.suffix`); IP-literal guard: metadata (`169.254.169.254` incl. v4-mapped) **always blocked**, loopback/RFC1918/CGNAT/link-local (and their v4-mapped families) **blocked unless ALLOW_PRIVATE_NETS=true**; hostnames checked against the allowlist.
- `convert_cron` — `@reboot` rejected, `@daily`/`@hourly`/`JAN`/`MON` conversions.

### scheduler/loop.py — tick loop
- `tick(client, settings)`: list managed jobs → `is_due` (suspend=true && scheduled-start <= now) → optimistic re-check (get + patch if still suspended) → set `started-at` annotation; late starts (> 60 s) logged + counted.
- `run_loop(client, settings, stop_event)`: logs start; tick + wait tick interval; cancellable cleanly.

### runner/runner.py — payload executor
- Single file, stdlib + httpx + mcp. Reads `JOB_SPEC` (fail_fast + steps), `JOB_NAME`, `STEP_TIMEOUT_SECONDS`, `CAPTURE_MAX_BYTES`, `RESULT_ENDPOINT`, `RESULT_TOKEN`, `POD_NAME`/`POD_NAMESPACE` (downward API).
- Executes `api` steps (httpx, follow_redirects=False, capture ≤ cap) and `mcp` steps (streamable-HTTP, initialize → call_tool → read structuredContent/blocks); streams progress per step; on exit prints `RESULT_JSON=<json>` and exits 0 (all ok) / 1 (any failed) / 2 (spec error) / 3 (internal).
- POSTs the final result to `RESULT_ENDPOINT/api/results` (bearer token) with namespace + job (derived from `POD_NAME.rsplit("-", 1)[0]`) + pod; failures are logged and the stdout line is the fallback.

## 5.3 Deployment-time building blocks (chart)

| Template | Responsibility |
|---|---|
| serviceaccount.yaml | SA `<release>-server` |
| role.yaml | namespaced Role: batch jobs/cronjobs (create/get/list/watch/update/patch/delete/deletecollection), jobs/status, pods, pods/log, namespaces get |
| rolebinding.yaml | binds the Role to the SA |
| configmap.yaml | `config.*` (camelCase) → upper-snake env keys |
| secret.yaml | `MCP_AUTH_TOKEN` (values or randAlphaNum 32) |
| deployment.yaml | env wiring (NAMESPACE via fieldRef, MY_SERVICE_ACCOUNT_NAME, RESULT_SERVICE_URL, RUNNER_IMAGE), envFrom CM/Secret, probes, resources, `replicas: {{ .Values.replicaCount }}` (1), selector labels |
| service.yaml | ClusterIP :8080 |
| ingress.yaml (optional) | nginx long-timeout annotations |
| notes.txt | token retrieval + client snippet |

## 5.4 Cross-module dependency rule

```
tools.py → k8s/client, k8s/build, k8s/validation, k8s/models, observability, results
server.py → tools.py, app.py (FastMCP wiring)
app.py → server.py, k8s/client, results, scheduler/loop, observability, log, config
scheduler/loop.py → k8s/build (constants), k8s/client, log, observability
runner/runner.py → (self-contained)
```
