# 10. Quality Requirements

## 10.1 Performance

| Scenario | Requirement |
|---|---|
| `create_job` latency | Returns in ≪10 s (the k8s API call + the validation only) |
| Scheduler tick | ≤ 1 s for a handful of due jobs (optimistic re-check, batched list) |
| `get_job` latency | ≤ 2 s for a single Job (1 k8s read + 1 list + log tail) |
| `get_overview` | ≤ 2 s for a small fleet |
| Runner step timeout | default 1800 s, hard cap MAX_STEP_TIMEOUT_SECONDS (3600) |
| Payload cap | ≤ PAYLOAD_MAX_BYTES (256 KB) |
| Result annotation cap | ≤ RESULT_ANNOTATION_CAP (64 KB) — truncated to fit |
| In-process memory | single replica, 1 CPU/512 Mi memory limits in the default chart |

## 10.2 Security / privacy

| Requirement | Mechanism |
|---|---|
| Authentication on the MCP + results surface | Bearer token (constant-time compare); 401 when missing/wrong |
| Host-header guard | TransportSecuritySettings from `MCP_ALLOWED_HOSTS` |
| SSRF guard | blocked ranges (private/loopback/link-local/CGNAT/metadata) + allowlist; ALLOW_PRIVATE_NETS opt-in |
| Secret hygiene | token never logged or echoed; `Authorization` redacted in runner captures |
| RBAC | namespaced Role (no cluster-scoped verbs) |
| Container isolation | runner runs as `nobody`, no volumes/ports/resources |

## 10.3 Reliability

- Single writer with optimistic re-check (the scheduler loop is idempotent).
- Result recording is durable: annotation survives pod death; pod-log line is the fallback.
- Server restart: state is on the k8s object — the loop restarts and picks up due/past-due jobs.
- Failure-safe reads: `is_due` and state derivation tolerate missing/malformed annotations (never crash the loop).

## 10.4 Maintainability

- Public repo = generalized code + configs; private repo = deployment values (no secrets in the public tree).
- ~99 tests (≈81 % branch coverage) covering every exported unit + the tool surface.
- CI: every PR + main push — pytest + helm lint.

## 10.5 Portability

- Any k8s ≥ 1.27 (spec.timezone support); `CRON_TIMEZONE_SUPPORTED=false` on older clusters (tz pruned, cron runs UTC).
- Images import onto nodes without registry (k3s ctr).
- Works against fake k8s (tests/dev) and the real API (in-cluster or K8S_API_URL).

## 10.6 Observability

- JSON logs (or plain), lifecycle events, late-start logging, results.post logging.
- Prometheus families (jsm_*): up, jobs_total, tool_calls_total, tool_call_duration, scheduler_tick_seconds, scheduler_due_jobs, scheduler_late_starts_total, results_posts_total, result_bytes.
- `/healthz` (liveness) + `/readyz` (readiness — namespace reachable, 2 s timeout → 503).

## 10.7 Deployability / configurability

- Everything configurable via env (see .env.example and chart values); nothing hard-coded in the image.
- Horizontal scale: server 1 replica (single-writer); runner pods scale with the job fleet.
