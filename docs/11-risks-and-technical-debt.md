# 11. Risks and Technical Debt

## Risks

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | Result annotation lost when the Job is GC'd (TTL default 7 d) | historical results unavailable (live data only) | TTL/history-limit knobs; cluster config |
| R2 | Server restart while jobs are due → long-lived jobs fire late | jobs run longer than the deadline | `started_late` logged + counted; alerts via overview |
| R3 | Multi-replica accidental deployment | double unsuspend patch (harmless) but unreliable single-writer guarantee | chart pins 1; loop is idempotent |
| R4 | k8s API unavailable → tools fail | can't list/create/get/patch | health/readiness probes (readyz 503); errors surfaced as tool errors |
| R5 | MCP_ALLOWED_HOSTS mismatch after ingress/LB changes | host 421 | chart value pinned; `.env.example` documents |
| R6 | Host-header guard false-positives in production | MCP 421 | values pin the real intranet host; localhost-only dev default |
| R7 | k3s ctr image import drift | stale server/runner on nodes | helm rollout restart + import per node |
| R8 | Fake k8s doesn't simulate real scheduling latency/pod logs | over-confidence in tests | e2e against the real cluster before GA |
| R9 | Runner package drifts from server mcp client behavior | mcp-step payloads fail | both pin mcp==1.30.0 (and httpx==0.29.0) |
| R10 | `/api/results` trust on the network segment | a rogue pod in the same namespace could POST results | namespace mismatch check (403); only managed-by jobs accepted |

## Technical debt / open items

| Item | Notes |
|---|---|
| Stretch tickets (JSM-11): step chaining, MCP resources, `wait_for_run` | not implemented (open by design) |
| `schemas` json-schema outputs on MCP tools | tools return plain dicts; could add output schema |
| Prometheus "stale running > 24h" alert threshold | threshold is config-free (24 h) — tune later |
| Helm chart unit test — CI uses helm lint + helm template; dashboard rendering is not tested | acceptable |
| No in-image helm lint (chart is chart-tested via helm lint step in CI) | acceptable |
| Scheduler tick every 10 s; metrics scrape frequency is operator-configured | acceptable |
| No history/pagination beyond limit/offset on list_jobs | acceptable |
