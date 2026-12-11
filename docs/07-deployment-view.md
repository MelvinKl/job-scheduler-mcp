# 7. Deployment View

## 7.1 Running environments

| Environment | What runs | How |
|---|---|---|
| CI (GitHub Actions) | uv sync + pytest (branch coverage), helm lint | `.github/workflows/test.yml` — on every PR and push to main |
| Home k3s cluster (private, GitOps) | server Deployment (1 replica) + runner pods | Helm chart via Argo CD (private `MelvinKl/kubernetes` repo) |
| Local dev | server process on 127.0.0.1 | `python -m job_scheduler_mcp` against the in-process fake k8s API or a kubeconfig |

## 7.2 Chart objects (per release)

```
├── ServiceAccount  (<release>-server)
├── Role             (namespaced: batch jobs/cronjobs CRUD+patch, jobs/status, pods, pods/log, namespaces get)
├── RoleBinding      (SA ← Role)
├── Deployment       (1 replica, env: NAMESPACE via fieldRef, MY_SERVICE_ACCOUNT_NAME,
│                     RESULT_SERVICE_URL, RUNNER_IMAGE + envFrom ConfigMap/Secret,
│                     probes, resources)
├── Service          (ClusterIP :8080)
├── ConfigMap        (config.* → upper-snake env keys)
├── Secret           (MCP_AUTH_TOKEN: values.authToken or generated)
├── Ingress          (optional, nginx annotations for long timeouts)
└── NOTES.txt        (token retrieval + client snippet)
```

## 7.3 Deployment flow (home cluster)

1. Image build on beryllium (host 192.168.5.202): `docker build .` (server) + `docker build runner/` (runner).
2. `docker save` both images → `k3s ctr images import` on each node (k8s-manager .2, hydrogenium .3, lithium .4, beryllium .5).
3. Apply via Argo CD — the private repo's `gitops/values/job-scheduler.yaml` pins images, tokens, timezone, network allowlists; the public chart is vendored into the private repo (`gitops/charts/job-scheduler/`).
4. Server pod reports health via `/healthz` + `/readyz`; runner pods are spawned on demand by jobs.

## 7.4 Configuration lifecycle

The Deployment reads **everything** from ConfigMap + Secret env (§5.3 of PLAN.md) — no files in the image. The Helm values file is the single source for defaults; the private values file is the single source for the home cluster.

## 7.5 Scheduling-related failure recovery

The scheduler loop lives in the server process. If the server is down while a job is due: the Job stays suspended; on server restart the loop picks it up and unsuspends it (late start, logged). If the server is replaced by a second instance in the future, the `SCHEDULER_ENABLED=false` knob keeps the second replica from owning the loop (single-writer).
