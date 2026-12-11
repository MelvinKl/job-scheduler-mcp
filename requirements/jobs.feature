# Job management requirements (one-shot jobs)
# Linked from tests via: @pytest.mark.req("REQ-xx")

@REQ-01
Feature: List managed jobs

  @REQ-01
  Scenario: Listing one-shots and crons with state classification
    Given one one-shot job "now-job" in state "succeeded" and one cron "cron-job" active
    When I call list_jobs with kind "all"
    Then the returned jobs contain one entry of kind "one_shot" with id "job/now-job"
    And the returned jobs contain one entry of kind "cron" with id "cron/cron-job"
    And both entries carry a state of the known vocabulary (scheduled|running|succeeded|failed|active|paused)
    And cron-spawned run Jobs are not listed as separate one-shot jobs

  @REQ-01
  Scenario: Listing with include_finished=false filters terminal one-shots
    Given a one-shot job "finished-job" in state "succeeded"
    When I call list_jobs with include_finished "false"
    Then the job "finished-job" is not in the returned list

@REQ-02
Feature: Create an immediate one-shot job

  @REQ-02
  Scenario: Creating a "now" job creates a running k8s Job
    Given the server has NAMESPACE set and a RUNNER_IMAGE configured
    When I call create_job with trigger "now" and a single http step
    Then the server returns id "job/<name>", state "running" and next_start "immediate"
    And the created k8s object is a Job with restartPolicy "Never" and no suspend flag
    And the Job carries the managed-by/name/trigger labels

  @REQ-02
  Scenario: Creating an immediate job whose name already exists is rejected
    Given a job "dup-job" already exists
    When I call create_job with the same name
    Then the call fails with an "already exists" error and no second object is created

@REQ-03
Feature: Create a scheduled one-shot job

  @REQ-03
  Scenario: Creating a "at" job creates a suspended Job with a scheduled-start annotation
    Given the trigger "at" names a future UTC time
    When I call create_job with trigger type "at"
    Then the server returns state "scheduled" and a next_start close to the requested time
    And the created k8s object is a Job with spec.suspend true
    And the Job carries the scheduled-start annotation in RFC3339 UTC

  @REQ-03
  Scenario: A past "at" time is rejected
    Given a trigger "at" in the past
    When I call create_job with trigger type "at"
    Then the call fails with an error mentioning the past time

  @REQ-03
  Scenario: Naive "at" input is interpreted in the server timezone
    Given a naive "at" datetime with no timezone suffix
    When I call create_job with trigger type "at"
    Then the server interprets the naive time in SERVER_TIMEZONE and normalizes it to UTC

@REQ-11
Feature: Delete a job or cron

  @REQ-11
  Scenario: Deleting a one-shot removes the k8s object
    Given a one-shot job "del-job"
    When I call delete_job with the job id
    Then the response reports the deletion and the Job no longer exists

  @REQ-11
  Scenario: Deleting a cron removes the CronJob and its owned run-Jobs
    Given an active cron "cron-to-delete"
    When I call delete_job with the cron id
    Then the response reports the deletion with the number of owned run-Jobs removed
    And the CronJob no longer exists

  @REQ-11
  Scenario: Deleting an unknown id fails with a clear error
    Given no job or cron named "nope"
    When I call delete_job with id "job/nope"
    Then the call fails with a "no job named 'nope'" error
