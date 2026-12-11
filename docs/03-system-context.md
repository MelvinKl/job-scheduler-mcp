# 3. System Context and Scope

## 3.1 Context diagram

```
        ┌──────────────────────┐
        │  MCP clients         │  (LLM agents, Open WebUI, scripts,
        │  (any streamable-    │   the pi agent, the house cluster's
        │   HTTP client)       │   helper tools)
        └─────────┬────────────┘
                  │ streamable-HTTP + Bearer token
                  ▼
┌────────────────────────────────────────────────┐
│  job-scheduler-mcp (server Deployment, 1 replica) │
│  apiVersion: batch/v1                            │
│  /mcp  /healthz  /readyz  /metrics  /api/results │
│                                                  │
│   FastMCP server: 10 tools                       │
│   Scheduler loop: unsuspend due one-shot Jobs    │
│   Result recorder: POST /api/results → annotation│
└─────────┬────────────────────────────────────────┘
          │ k8s API (in-cluster or K8S_API_URL)
          ▼
┌────────────────────────────────────────────────┐
│  k8s:  batch/v1  Job (one-shots)  CronJob (recur) │
│         │ runner pod                            │
│         ▼                                       │
│   HTTP API endpoints / MCP servers              │
└────────────────────────────────────────────────┘
```

## 3.2 System boundary

In scope:
- The server process, its HTTP surface, the scheduler loop, the runner pods it creates.
- The k8s API calls the server makes (jobs, cronjobs, pods, pods/log, namespaces).

Out of scope (other systems):
- The k8s control-plane and controller-manager.
- The cronjob controller (it schedules runs; the server only creates/deletes CronJobs).
- The MCP/HTTP targets jobs call inside payloads (external services).
- The fleet of job clients (the MCP caller is an external system).

## 3.3 Actors and permissions

| Actor | Notes |
|---|---|
| MCP client (LLM agent) | authenticated with `MCP_AUTH_TOKEN`; calls tools; the trust boundary for create-time validation |
| MCP server (this app) | single-replica Deployment; SA with namespaced Role (§5.3 RBAC); in-cluster API client with 2 s readiness probe |
| Runner pods (per job) | reuse the server SA; execute `JOB_SPEC` (api/mcp steps); POST results to `/api/results` |
| k8s control plane | source of truth; serves jobs/cronjobs/pods/logs/namespaces |
| Scheduler (in-server) | tick loop with optimistic re-check; single writer |

## 3.4 Data flow summary

1. Client → `/mcp` (authenticated) → `create_job` → validate → build → POST k8s.
2. Server → k8s (suspend a job, or list/get/patch/delete/list-log) → results back to tools.
3. Runner pod → (payload steps) → POST `/api/results` → server patches the Job annotation.
4. Clients read results via `get_job`/`get_run` (annotation first, pod-log fallback).
