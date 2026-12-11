# job-scheduler-mcp

**MCP server (Python) that runs on Kubernetes and manages k8s `Job`s and `CronJob`s** — the native `batch/v1` resources are the source of truth (no database).

- **One-shot jobs** — *run at a later date* (suspended `Job` + `scheduled-start` annotation; an in-server tick loop unsuspends when due ⇒ restart-safe) and *run right now, async* (plain `Job`; the create call returns immediately, results stay queryable later)
- **Cron jobs** — native `CronJob` (5-field schedule, optional IANA timezone, `Forbid` concurrency, history limits, TTL GC)
- **Job payloads are restricted to HTTP API calls and/or MCP tool calls** — executed by a small runner image (`httpx` + `mcp` client) that is the container of every created Job/CronJob; the runner reports the captured result back to the server (`POST /api/results`) and it is recorded as a **Job annotation** (pod-log `RESULT_JSON=` line as fallback)
- Surface: **10 MCP tools** (list / create / get / delete / trigger / pause / resume / list_runs / get_run / overview) over streamable-HTTP, bearer-token auth, create-time SSRF guard, namespaced RBAC, JSON logs + Prometheus metrics
- **Helm chart** in-repo (`chart/`) — SA/Role/RoleBinding/Deployment/Service/ConfigMap/Secret/optional Ingress/NOTES; deployment on the home k3s cluster lives in the private `MelvinKl/kubernetes` repo (Argo CD)

## Quickstart (local dev, no cluster)

```sh
uv sync
uv run pytest -q                      # tests (fake k8s API, no cluster needed)
uv run pytest --cov=src/job_scheduler_mcp --cov-report=term-missing
```

The app speaks the real `batch/v1` API; for a live cluster set `K8S_API_URL` + `K8S_API_TOKEN`, or mount the in-cluster config and let the client fall back to `load_incluster_config`. Set `MCP_AUTH_TOKEN` for production — an empty token means open mode (dev only).

## Configuration

See [.env.example](.env.example) for every key (server port/host, namespace, timezone, scheduler tick, runner image, result service/token, auth token, allowlist/SSRF guards, resource limits, logging/metrics).

## Running

```sh
python -m job_scheduler_mcp
# MCP endpoint: http://<host>:<port>/mcp  (streamable HTTP)
# Health:       /healthz   Readiness: /readyz   Metrics: /metrics (jsm_*)
```

`/api/results` accepts the runner's result report and records it as a job annotation.

## Images

Two images build from this repo:

- server: multi-stage Dockerfile (`/opt/venv`, non-root user, `python -m job_scheduler_mcp`)
- runner: `runner/Dockerfile` (python:3.12-slim + httpx + mcp, `USER nobody`) — the container every created Job/CronJob runs

## Helm chart

```sh
helm lint chart/
helm template job-scheduler chart/ -n job-scheduler   # renders SA/Role/RoleBinding/Deployment/Service/ConfigMap/Secret/notes
```

`chart/values.yaml` is the full reference (images, runner image, replica count, service, ingress, auth token, config block → upper-snake env keys, resources, probes).

## Architecture & requirements

- **Architecture (arc42)** — [docs/](docs/) (one file per chapter, including introduction/goals, building-block view, runtime view, deployment view, decisions, quality requirements, risks).
- **Requirements (gherkin)** — [requirements/](requirements/) — each scenario tagged `@REQ-NN`; every requirement has at least one test (`@pytest.mark.req("REQ-NN")`), and `tests/test_requirements_linkage.py` proves the link.
- The full design, state model, configuration reference and Jira-style ticket board are in [PLAN.md](PLAN.md) (tickets #1–#11; epic #12).
