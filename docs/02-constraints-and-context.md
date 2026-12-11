# 2. Constraints and Context

## 2.1 Technical constraints

| # | Constraint | Source |
|---|---|---|
| C1 | Must use native `batch/v1` Jobs and CronJobs. The k8s API is the source of truth (per user direction). | PLAN §1, §4 |
| C2 | The server must run on k3s (existing cluster). No external database. | PLAN §1, §5 |
| C3 | Single writer for the unsuspend loop — single replica, enforced by the chart. | PLAN §4 decision 5 |
| C4 | Python 3.12 for server and runner (`pyproject.toml` requires-python >= 3.12). | PLAN §2 |
| C5 | Payloads strictly limited to HTTP API calls and/or MCP tool calls (`api` / `mcp` step types). | PLAN §2 table |
| C6 | Job/CronJob objects must carry the managed-by labels so the server can select exactly its own objects. | PLAN §5.1 |
| C7 | The runner must be a small single-file image (no server libs), running `nobody`. | PLAN §4 decision 3 |
| C8 | Secrets must never leave the private repo; the public repo ships generalized code/configs only. | user directive |
| C9 | Server must be deployable by re-importing two images on all nodes (no registry). | infra (home k3s) |
| C10 | All commands must carry a timeout (per workspace rules). | workspace rules |

## 2.2 Organizational / operational constraints

- The home k3s cluster is **private**; deployment config lives in the private `MelvinKl/kubernetes` repo (Argo CD), never in the public `job-scheduler-mcp` repo.
- The public repo contains **generalized** code + config (chart, values, README, docs) with no deployment-specific secrets; tokens are generated or injected by the private values file.
- CI runs on GitHub (ubuntu-latest) for every PR and every push to main; releases are automatic (`release.yml`) with integer tags (no semver).
- The home cluster has no registry; images are built on beryllium (host `192.168.5.202`) and imported via `k3s ctr images import`.

## 2.3 Architectural consequences

- Job state cannot be bulk-queried outside k8s — the server's `list_jobs` walks the API and classifies entries locally.
- The server cannot batch-update jobs it doesn't own — `managed-by` labels on objects are the only ownership marker.
- No server-side job queue: `create_job` returns after the k8s API call; no in-process long-running work.
- Result retention rides on the Job object's TTL (default 7 d) — results are lost when the object is GC'd (see Risks §11).
