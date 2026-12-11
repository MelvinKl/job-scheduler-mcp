# Server surface requirements (MCP tools, auth, observability, results)
# Linked from tests via: @pytest.mark.req("REQ-xx")

@REQ-08
Feature: MCP tool surface with bearer auth

  @REQ-08
  Scenario: The server exposes exactly 10 tools over streamable-HTTP
    Given the MCP endpoint is reachable with the valid bearer token
    When I list the tools
    Then the tool names are exactly: list_jobs, create_job, get_job, delete_job, trigger_job,
        pause_job, resume_job, list_runs, get_run, get_overview

  @REQ-08
  Scenario: An unauthenticated request to /mcp is rejected with 401
    Given MCP_AUTH_TOKEN is set
    When a client calls initialize without an Authorization header
    Then the response is rejected with 401

  @REQ-08
  Scenario: Health endpoints are not bearer-gated
    Given the server is reachable
    When I GET /healthz /readyz /metrics without a token
    Then /healthz and /readyz respond (not 401), and /metrics responds when enabled

@REQ-12
Feature: Inspect a job, run, or cron

  @REQ-12
  Scenario: get_job returns definition, state, pod and result
    Given a one-shot job with a result recorded on its annotation
    When I call get_job with the job id
    Then the response carries the payload re-serialized, state "succeeded", the pod, and the recorded result

  @REQ-12
  Scenario: get_job falls back to pod logs when the annotation is absent
    Given a one-shot job whose terminal pod printed a RESULT_JSON= line but has no annotation
    When I call get_job with the job id
    Then the response carries the parsed result from the pod log

  @REQ-12
  Scenario: Listing runs via list_runs and filtering by status
    Given a cron with one succeeded run and one still running
    When I call list_runs with a status filter of "succeeded"
    Then only the succeeded run is returned

  @REQ-12
  Scenario: get_run resolves a cron spawned run
    Given a cron with a completed run-Job
    When I call list_runs with the cron id and get_run for the run
    Then the returned run carries state, kind (manual or cron-spawned) and result presence

  @REQ-12
  Scenario: Unknown jobs raise a clear error
    Given no such job or cron exists
    When I call get_job / delete_job / get_run for the id
    Then the call fails with a "no job named" error

@REQ-13
Feature: get_overview dashboard

  @REQ-13
  Scenario: Overview carries counts, due-soon jobs and alerts
    Given one one-shot job and one cron (plus a scheduled one-shot due within an hour)
    When I call get_overview
    Then the response carries counts by kind and state
    And scheduler info (tick seconds, enabled flag)
    And the due-soon entry carries the id and the next start time
    And no stale running alerts when everything is fresh

@REQ-14
Feature: Observability

  @REQ-14
  Scenario: /healthz is always ok and /readyz probes the k8s API
    Given the server is up
    Then /healthz responds 200 with status ok and uptime
    And /readyz responds 200 when the namespace is reachable and 503 when it is not

  @REQ-14
  Scenario: /metrics serves Prometheus families
    Given METRICS_ENABLED is true
    When I GET /metrics
    Then the body contains jsm_health_up / jsm_jobs_total-style families
    And when METRICS_ENABLED is false the endpoint returns 404

  @REQ-14
  Scenario: Logs are JSON lines (or plain) per LOG_JSON
    Given LOG_LEVEL=INFO and LOG_JSON=true
    Then log output is JSON lines with a timestamp and level
    And LOG_JSON=false switches to plain text

@REQ-18
Feature: Results intake guards

  @REQ-18
  Scenario: A result for a namespace mismatch is rejected
    Given a POST /api/results with a namespace different from NAMESPACE
    Then the response is 403 with recorded false

  @REQ-18
  Scenario: A result for an unknown job is rejected
    Given a POST /api/results naming a job that does not exist
    Then the response is 404 with recorded false

  @REQ-18
  Scenario: A result for a non-managed job is rejected
    Given a POST /api/results naming a Job that does not carry the managed-by label
    Then the response is 403 with recorded false

  @REQ-18
  Scenario: A result is recorded on the Job annotation and is truncated past the cap
    Given a POST /api/results with a valid result for a managed one-shot
    Then the Job carries the result annotation and a result-at timestamp
    And when the result payload exceeds RESULT_ANNOTATION_CAP the stored annotation is truncated and flags truncated=true

@REQ-07
Feature: Result recording

  @REQ-07
  Scenario: A valid result POST is recorded on the Job
    Given a runner reports {job, namespace, pod, result}
    When the POST arrives at /api/results
    Then the response is 200 with recorded true
    And the Job carries the result annotation (JSON, <= cap) and the result-at timestamp
