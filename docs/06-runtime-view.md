# 6. Runtime View

## 6.1 Runtime scenario: create a one-shot now/at/cron job

```
client                 server                  k8s API
  │  POST /mcp           │                          │
  │  (authenticate)      │                          │
  │ ─────────────────►   │  create_job tool         │
  │                      │  validate_definition ─►   │  (client)
  │                      │  build_job/build_cron     │
  │                      │  create_job ──────────►  │ POST
  │  ◄─────────────────   │  {id, kind, state, next_start}
  │  (create returned)    │                          │
```

- `now`: Job created immediately, `spec.suspend` false ⇒ job runs right away.
- `at`: Job created with `spec.suspend=true` + annotation; the **scheduler loop** unsuspends it when due.
- `cron`: CronJob created with converted schedule + timezone; the cronjob controller schedules runs.

## 6.2 Runtime scenario: result recording (runner → server → annotation)

```
client            server                k8s                       runner pod
  │  (create_job ─────────►  POST k8s ─────────►  Job + pod   ───┐
  │                                                            │
  │                                                       ┌────▼─────┐
  │                                                       │ runner:  │
  │                                                       │ api/mcp; │
  │                                                       │ exit 0/1 │
  │                                                       └────┬─────┘
  │                                                            │
  │                            POST /api/results   ◄────────────┘
  │                            (Bearer, JSON: {job, namespace, pod, result})
  │                            validate → truncate → patch_job_annotations
```

- The runner may die before POSTing — the runner also prints `RESULT_JSON=<json>` to stdout, so `get_job`/`get_run` can recover the result from pod logs.

## 6.3 Runtime scenario: scheduler tick (scheduled job fires)

```
loop              server                k8s API
  │ tick() ────────► list_managed_jobs()
  │                      │  is_due() → [j1, j2]
  │                      │  for j in due:
  │                      │    fresh = get_job(j.name)
  │                      │    if still suspended:
  │                      │      patch spec.suspend=false + started-at
  │                      │      (late > 60 s → log + metric)
```

- Idempotent: re-check before every patch; jobs unsuspended by an earlier tick are skipped without re-patching.

## 6.4 Runtime scenario: cron manual trigger

```
client ──trigger_job("cron/X")──► server: build_manual_run_job (clone jobTemplate,
                                    labels cron + manual, unique name X-m<suffix>)
                                       └─► create_job ──────────────────► Job (running)
```

## 6.5 Runtime scenario: query results after pods are gone

`get_job` / `get_run` / `list_runs` resolve state from the Job object and the pod logs (if the annotation is missing):

```
client ──get_job("job/X")──► server:
   1. get_job from k8s
   2. state from conditions/status (scheduled/running/succeeded/failed)
   3. pod info + tail from list_pods_of_job + get_pod_logs
   4. result from annotation → else parse pod log for RESULT_JSON= → else return the raw log tail
```

## 6.6 Failure-mode handling

| Situation | Handling |
|---|---|
| Runner fails (any step) | runner exits 1; Job fails; the server records the result POST (if the runner POSTs) — `get_job` returns state failed + result |
| Runner dies before POST | pod logs retain RESULT_JSON= (or the runner's stderr); `get_job` falls back to logs |
| Server restart | state persists on the k8s object; the scheduler loop starts fresh, un-suspends any jobs that became due |
| Server down at deadline | jobs become late; the loop picks them up on next tick and logs `job.started_late` |
| Namespace mismatch on /api/results | 403 — the runner cannot record results for other namespaces |
| Payload step fails | step `ok=false`, runner continues per fail_fast; HTTP step status ≥ fail_on_status is a failure; mcp tool `isError=true` is a failure |
