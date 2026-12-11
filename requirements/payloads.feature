# Payload + scheduling requirements
# Linked from tests via: @pytest.mark.req("REQ-xx")

@REQ-05
Feature: Payload is restricted to HTTP API and MCP tool calls

  @REQ-05
  Scenario: A payload with an invalid step type is rejected at create time
    Given a step of type "shell" (or any unknown type)
    When I call create_job with the payload
    Then the call fails with a payload validation error

  @REQ-05
  Scenario: An MCP step is accepted as a step type
    Given a valid mcp step (url, tool, arguments) pointing at an MCP server
    When I call create_job with the payload
    Then the job is created and the runner env carries the mcp step

  @REQ-05
  Scenario: Steps are capped (1..MAX_STEPS, default 10)
    Given an empty step list
    Then the call fails with a "at least one step" error
    Given a step list with 11 steps
    Then the call fails with a "exceeds MAX_STEPS" error

  @REQ-05
  Scenario: Non-http(s) URLs are rejected
    Given a step URL with scheme "ftp://example.com/"
    When I call create_job with the payload
    Then the call fails with a scheme error

  @REQ-05
  Scenario: Cloud metadata endpoint is rejected even with private nets allowed
    Given ALLOW_PRIVATE_NETS is true
    And a step URL of http://169.254.169.254/latest/meta-data/
    When I call create_job with the payload
    Then the call fails mentioning the metadata endpoint

  @REQ-05
  Scenario: Private/loopback/link-local targets are rejected by default
    Given ALLOW_PRIVATE_NETS is not set
    And a step URL pointing at 127.0.0.1, 10.0.0.5, 172.16.0.1, 192.168.1.1, 100.64.1.1, 169.254.169.254 or [::1]
    When I call validate_url for each URL
    Then the call raises a blocked-range error

  @REQ-05
  Scenario: Hostnames are rejected when not on the allowlist
    Given ALLOWED_HOSTS is "*.example.com"
    And a step URL pointing at example.com and at other.evil.example.com
    Then example.com fails the suffix match
    And api.example.com is accepted
    And a different host is rejected

  @REQ-05
  Scenario: Private targets are allowed when ALLOW_PRIVATE_NETS is true
    Given ALLOW_PRIVATE_NETS is true
    And a step URL pointing at 127.0.0.1 or 10.0.0.5
    When I call validate_url for the URLs
    Then the calls succeed

  @REQ-05
  Scenario: Payload size is capped
    Given a payload serializing to more than PAYLOAD_MAX_BYTES (default 256 KB)
    When I call create_job with the payload
    Then the call fails mentioning the size cap

@REQ-06
Feature: Scheduler loop unsuspends due one-shots

  @REQ-06
  Scenario: The tick unsuspends every due suspended job
    Given a suspended job whose scheduled-start annotation is in the past
    When the scheduler tick runs
    Then the job is patched with spec.suspend false and a started-at annotation

  @REQ-06
  Scenario: The tick is idempotent and ignores already-unsuspended or future jobs
    Given a due job that is already unsuspended and one future job
    When the scheduler tick runs
    Then the due-but-unsuspended job is counted as skipped, not re-patched
    And the future job is untouched

  @REQ-06
  Scenario: A late start is logged and counted
    Given a suspended job whose scheduled-start is older than 60 seconds
    When the scheduler tick runs
    Then a late-start metric and a "job.started_late" log line are emitted

@REQ-16
Feature: k8s object labeling and namespacing

  @REQ-16
  Scenario: Created objects carry managed-by/name/trigger labels in the server namespace
    Given any job or cron object is created
    Then the object carries label job-scheduler.mcp/managed-by=job-scheduler-mcp
    And label job-scheduler.mcp/name=<logical name>
    And label job-scheduler.mcp/trigger=<now|at|cron>
    And the object is created in the server's namespace

  @REQ-16
  Scenario: Manual run-Jobs are marked with cron and manual labels
    Given a manual run job is created via trigger_job
    Then it carries label job-scheduler.mcp/cron=<cron name>
    And label job-scheduler.mcp/manual="true"

  @REQ-16
  Scenario: Cron jobTemplate carries the cron label so spawned run-Jobs match
    Given a CronJob is created
    Then the jobTemplate metadata carries label job-scheduler.mcp/cron=<cron name>
    So that list_jobs_of_cron can find spawned run-Jobs
