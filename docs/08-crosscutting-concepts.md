# 8. Crosscutting Concepts

## 8.1 Authentication

- Bearer token (`MCP_AUTH_TOKEN`) — the only guard on `/mcp` and `/api/results`.
- Uniform check: `AuthMiddleware` runs on every HTTP request except `/healthz`, `/readyz`, `/metrics`.
- Empty token = open mode: requests pass; a startup warning is logged and the health endpoint records `auth: off`.
- Constant-time comparison (`hmac.compare_digest`).

## 8.2 Authorization / RBAC

The server's ServiceAccount gets a namespaced Role (in the release namespace) — see §5.3 RBAC table in PLAN.md. No cluster-scoped verbs, no secrets read. The runner pods reuse the same SA.

## 8.3 Validation & SSRF guard

The only enforcement point on payloads is the server at create time:
- `validate_definition`: name rules (one-shot ≤63, cron ≤48), steps 1..MAX_STEPS, scheme http/https, tz handling, future-time for `at`, size caps (payload ≤ PAYLOAD_MAX_BYTES).
- `validate_url`: exact/suffix allowlist (ALLOWED_HOSTS); IP-literal guard (metadata `169.254.169.254` incl. v4-mapped always blocked; loopback/RFC1918/CGNAT/link-local blocked unless ALLOW_PRIVATE_NETS=true); hostnames checked against the allowlist.

## 8.4 Error model

- Tool-level errors: domain errors raise `ValueError`; the MCP tool layer surfaces them as tool errors with the message preserved (e.g. "a job/cron named 'x' already exists", "no job named 'x'", "trigger 'at' is in the past").
- k8s API errors are mapped to domain errors: `K8sNotFound` → "no job named", `K8sConflict` → "already exists". The server never forwards raw k8s errors to MCP clients.
- HTTP endpoints return structured JSON (`{"recorded": false, "reason": ...}`) with status 400/403/404/502.

## 8.5 Logging

JSON lines (default) or plain (LOG_JSON=false); every lifecycle event emits a structured line (`server.startup`, `scheduler.tick`, `scheduler.start`, `job.started_late`, `results.post`, `tool.call`, `cron.created`, `cron.deleted`, `job.deleted`, `auth.open`).

## 8.6 Metrics

Prometheus in `/metrics` (Jsm* families), metric updates are best-effort and never block a tool call (`try/except` around every metric).

## 8.7 Lifecycle management

- Server startup: config validation, then `python -m job_scheduler_mcp` → uvicorn binds → lifespan starts the MCP session manager + scheduler task.
- Server shutdown: stop event → scheduler task cancellation (5 s grace, else cancel) → HTTP client close.
- Readiness: `/readyz` 503 when the namespace can't be read within 2 s.
- The `/metrics` endpoint is unauthenticated (monitoring scrape).

## 8.8 Redaction

- `Authorization` headers are redacted in step captures (runner) and never logged.
- The bearer token is never logged or echoed in responses — health endpoints report `auth: on|off`, never the value.

## 8.9 ID and state grammar

- Ids: `job/<name>` (one-shot), `cron/<name>` (cron), `run/<job-name>` (a run).
- One-shot states: `scheduled` | `running` | `succeeded` | `failed`. Cron states: `active` | `paused`.
- Every result is normalized to UTC RFC3339 in tool responses.
