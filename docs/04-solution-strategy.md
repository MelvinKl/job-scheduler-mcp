# 4. Solution Strategy

## 4.1 Technology stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 (server + runner) | fast to iterate, good async story, ubiquitous |
| MCP framework | `mcp` (FastMCP, streamable-HTTP), pinned `>=1.9,<2` | the official SDK; streamable-HTTP transport is the chosen wire protocol |
| HTTP client | `httpx` (server-side transport + runner) | async + sync use; used by `mcp` and the runner |
| k8s client | `kubernetes-asyncio` | async-native; works in-cluster and via `K8S_API_URL` |
| Validation | `pydantic` v2 + `pydantic-settings` | typed config, validated at startup, precise validation error messages |
| Config | env vars, `pydantic-settings` (defaults + `.env` in local dev) | 12-factor; no files to manage in k8s |
| Cron conversion | `croniter` | 5-field + aliases/names |
| Metrics | `prometheus-client` | standard, already in-cluster stack |
| Logging | stdlib `logging` + custom JSON formatter | no heavy deps; single sink |
| Docs | arc42 | per request, docs are first-class |

## 4.2 Architecture patterns used

- **Outbox-to-k8s**: the server never calls a "job queue" service; it creates the k8s object directly (the user direction).
- **Suspend-as-scheduler**: `spec.suspend` is the only mutable field of an otherwise-immutable Job — used (with a `scheduled-start` annotation) for "run at a later date".
- **Result-recording via annotation**: the runner posts the payload result to `/api/results`; the server patches it onto the Job (the k8s object is the durable store).
- **Single-writer**: the chart pins replicaCount 1; the scheduler loop is idempotent.
- **Guard at the boundary**: validation runs at create time in the server; the runner only executes approved payloads.

## 4.3 Alternatives considered

| Alternative | Verdict | Why not |
|---|---|---|
| Custom DB for job state | Rejected | explicit user direction: k8s API is the source of truth; "no database" |
| CronJob for one-shot-at-later-date | Rejected | k8s has no "run once at T" CronJob; suspended-Job is an explicit, observable, restart-safe mechanism |
| `airflow`/`argo` workflows | Rejected | heavy; user wants native k8s resources via MCP tools |
| Runner as a CronJob instead of Job | Rejected | Jobs have the suspend/TTL semantics we need |
| Leader-elected multi-replica server | Open item | not needed for a single-user home cluster |

## 4.4 Strategy priorities

1. Correctness + observability of job lifecycle (k8s-first).
2. Small attack surface (payload restriction, SSRF guard, host-header check).
3. Local dev parity (fake k8s API, no cluster needed).
4. Deployment by GitOps (in-repo chart, Argo CD in the private repo).
