# 9. Architecture Decisions

Each entry documents the decision, its context, and its consequences.

## ADR-01 — Native k8s resources as the source of truth

- **Context:** user wants jobs managed as k8s objects (not a database).
- **Decision:** Jobs/CronJobs are created directly via the k8s API; no state store, no queue.
- **Consequences:** list/get/delete are direct API operations; everything is inspectable with `kubectl`; cluster GC (TTL + history limits) cleans finished work; the server cannot compute derived state — it derives it from the API on every call (idempotent reads).

## ADR-02 — "Run later" = suspended Job + scheduled-start annotation

- **Context:** k8s has no "start at time T" for jobs.
- **Decision:** create a Job with `spec.suspend=true` carrying `job-scheduler.mcp/scheduled-start` (RFC3339 UTC); a single-writer tick loop unsuspends when due.
- **Consequences:** restart-safe, durable, inspectable with `kubectl`; requires the single-replica chart; late starts are logged and counted.

## ADR-03 — Separate tiny runner image

- **Context:** the server must return immediately; jobs may run for hours.
- **Decision:** runner executes the payload (httpx + mcp client); one container per Job; server does zero per-job work.
- **Consequences:** tiny server, simple runner (~300 lines, `python:3.12-slim` + httpx + mcp, `nobody`); the runner reuses the server SA (no extra RBAC); the payload is passed via the `JOB_SPEC` env var (cap ≤ PAYLOAD_MAX_BYTES).

## ADR-04 — Result recording via POST + annotation, logs as fallback

- **Context:** results must be queryable long after the pod is gone (and the pod may die).
- **Decision:** runner POSTs `{job, namespace, pod, result}` to `/api/results`; server patches the Job with `job-scheduler.mcp/result` (≤ RESULT_ANNOTATION_CAP) + `result-at`. If the annotation is absent, `get_job`/`get_run` parse the pod log for the runner's final `RESULT_JSON=` line.
- **Consequences:** results survive pod death and pod GC only while the Job object survives (TTL default 7 d).

## ADR-05 — Single replica, enforced by the chart

- **Context:** the unsuspend loop must have exactly one writer.
- **Decision:** chart sets `replicaCount: 1` and the deployment comments as such; `SCHEDULER_ENABLED` toggles the loop for deliberate second replicas.
- **Consequences:** no leader election; single point of failure for the unsuspend loop (acceptable for the home cluster).

## ADR-06 — Trust boundary at create time (SSRF guard)

- **Context:** jobs execute payloads of arbitrary schemes (api: any http/https URL; mcp: any MCP URL).
- **Decision:** all validation happens server-side at create time (scheme, SSRF, allowlist, caps); the runner re-validates nothing.
- **Consequences:** the runner is only reachable through the server; private targets are only allowed when the operator explicitly sets `ALLOW_PRIVATE_NETS=true`; the metadata endpoint is blocked unconditionally.

## ADR-07 — Result-annotation as the annotation of record

- **Context:** pods may be GC'd; the annotation survives the pod.
- **Decision:** the annotation (≤64 KB) is the primary source; the pod-log line is a fallback.
- **Consequences:** `get_job` answers from k8s state in O(1), never from logs, when the annotation is present.

## ADR-08 — No registry: images imported on-node

- **Context:** home k3s has no registry.
- **Decision:** build on beryllium, `k3s ctr images import` on every node; `imagePullPolicy: IfNotPresent`.
- **Consequences:** images pinned by digest is not available; the chart documents the pinning story (values.yaml image+tag).

## ADR-09 — GitOps deployment via private repo

- **Context:** the public repo must not carry deployment-specific config.
- **Decision:** public repo carries generalized code + chart + values reference (empty defaults); private `MelvinKl/kubernetes` repo carries the vendored chart + specific values (token, timezone, network allowlists).
- **Consequences:** the public repo never contains secrets; the private repo carries the single source of truth for this deployment.

## ADR-10 — FastMCP (stateless streamable-HTTP) + host-header guard

- **Context:** MCP requests hit the network; DNS-rebinding defense is needed.
- **Decision:** mount FastMCP at `/` with `TransportSecuritySettings` (hosts from `MCP_ALLOWED_HOSTS`, default bare-localhost + wildcard forms).
- **Consequences:** bare `Host: localhost` is explicitly allowed (bare + `:*` forms); production values must pin the real intranet host.

## ADR-11 — Integer releases (no semver)

- **Context:** the user wants automatic releases with increasing integer tags.
- **Decision:** `.github/workflows/release.yml` — compute next integer tag from existing git tags (`[0-9]*`), push tag, create a release.
- **Consequences:** releases are not semantic-versioned (explicitly requested); every main push produces a new release.

## ADR-12 — Fake in-process k8s API for tests

- **Context:** tests must run without a cluster (fast, deterministic, offline).
- **Decision:** `mocks/fake_k8s.py` — in-process aiohttp server; per-server `FakeStore`; programmatic auto-success jobs (FAKE_SUCCESS_DELAY) and cron spawners (FAKE_CRON_INTERVAL).
- **Consequences:** ~99 tests need no cluster; the e2e script runs the same checks against the real cluster; the fake does not simulate pod-log truncation or real scheduling latency.
