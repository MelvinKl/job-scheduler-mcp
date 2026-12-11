# Cron requirements
# Linked from tests via: @pytest.mark.req("REQ-xx")

@REQ-04
Feature: Create a cron job

  @REQ-04
  Scenario: Creating a cron job creates a native CronJob
    Given I call create_job with trigger "cron" and a valid 5-field schedule
    Then the server returns id "cron/<name>" and state "active"
    And the created object is a CronJob with spec.schedule converted (aliases/names),
        spec.timezone set to the server timezone, concurrencyPolicy Forbid and
        successfulJobsHistoryLimit/failedJobsHistoryLimit of 10

  @REQ-04
  Scenario: A cron schedule that cannot be converted is rejected
    Given an invalid cron expression such as "@reboot"
    When I call create_job with trigger "cron"
    Then the call fails with a conversion error

  @REQ-04
  Scenario: A cron may be created paused
    Given options.suspend is true
    When I call create_job with trigger "cron"
    Then the server returns state "paused"
    And the created CronJob carries spec.suspend true

@REQ-09
Feature: Trigger a job early / manually

  @REQ-09
  Scenario: Triggering a scheduled one-shot unsuspends it immediately
    Given a scheduled one-shot job whose start time is in the future
    When I call trigger_job with the job id
    Then the job becomes unsuspended (state "running")

  @REQ-09
  Scenario: Triggering a cron creates a manual run-Job
    Given an active cron job "cron-job"
    When I call trigger_job with the cron id
    Then the server returns a manual run job labeled with the cron name and the manual flag
    And the run job is a Job cloned from the cron jobTemplate, runnable on its own

@REQ-10
Feature: Pause and resume

  @REQ-10
  Scenario: Pausing a cron sets suspend true, resuming clears it
    Given an active cron job
    When I call pause_job then resume_job
    Then the CronJob carries spec.suspend true after pause and is unsuspended after resume

  @REQ-10
  Scenario: Pausing a scheduled one-shot defers it, resuming starts it
    Given a scheduled one-shot job
    When I call pause_job
    Then the job stays suspended
    When I call resume_job
    Then the job is unsuspended (state "running")
