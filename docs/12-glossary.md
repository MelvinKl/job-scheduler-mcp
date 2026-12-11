# 12. Glossary

| Term | Meaning |
|---|---|
| Managed object | A k8s object created by this server (label `job-scheduler.mcp/managed-by=job-scheduler-mcp`) |
| Job (one-shot) | A `batch/v1` Job — a one-shot task, either `now` (immediate) or `at` (suspended, scheduled) |
| Cron (cron job) | A `batch/v1` CronJob — a recurring task |
| Run | A run of any job: the one-shot Job itself, or a cron's spawned/manual run-Job |
| Trigger | How a job was created: `now` "run immediately", `at` "run at this time", `cron` "run on schedule" |
| Payload | The ordered list of api/mcp steps — the executable contract of a job |
| Runner | The single-file image that executes the payload inside a Job pod |
| Scheduler loop | The in-server tick loop that unsuspends due one-shot Jobs |
| Suspend | `spec.suspend: true` on a Job — blocks scheduling until patched |
| Manual run | `trigger_job` on a cron: a standalone Job cloned from the cron jobTemplate, labeled manual |
| Result annotation | `job-scheduler.mcp/result` (+ `job-scheduler.mcp/result-at`) on the Job |
| SSRF guard | The create-time validation that blocks private/loopback/link-local/metadata targets and (optionally) non-allowlisted hosts |
| ALLOWED_HOSTS | Comma list of allowed hostnames (exact or `*.suffix`) for step URLs; empty = allow all |
| ALLOW_PRIVATE_NETS | Opt-in env var to allow private/loopback/link-local destinations |
| MCP_ALLOWED_HOSTS | Allowed `Host` headers for the MCP endpoint (DNS-rebinding guard) |
| FastMCP | The `mcp` SDK's high-level server framework; stateless HTTP transport |
| REQ-NN | Gherkin requirement marker (`requirements/*.feature`), linked to tests via `@pytest.mark.req` |
| Argo CD | The GitOps controller used for deployment; the private repo holds the application manifests |
| k3s | Lightweight Kubernetes distribution used on the home cluster |
| k3s ctr images import | The mechanism used to load images onto nodes (no registry) |
| results.post | A structured log/trace event emitted on `/api/results` intake |
| late start | A job started by the loop after its scheduled-start time by > 60 s |
