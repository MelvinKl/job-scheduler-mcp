# Deployment + chart requirements
# Linked from tests via: @pytest.mark.req("REQ-xx")

@REQ-15
Feature: Helm chart renders a self-contained deployment

  @REQ-15
  Scenario: chart/ is valid and lints clean
    Given the chart directory contains Chart.yaml, values.yaml and templates
    When helm lint chart/ is run
    Then the lint passes
    And values.yaml parses as YAML with the expected structure (images, config block, resources, probes)
    And templates render without errors

  @REQ-15
  Scenario: The chart pins replicaCount 1 and a namespaced Role
    Given the values file
    Then replicaCount is 1 (single writer for the unsuspend loop)
    And a ServiceAccount + Role (batch jobs/cronjobs CRUD/patch, pods, pods/log, namespaces get) + RoleBinding are rendered to the release namespace

  @REQ-15
  Scenario: Config values become env vars, MCP_AUTH_TOKEN comes from the Secret
    Given values.yaml sets image, runnerImage, config.*, authToken
    Then the ConfigMap renders upper-snake env keys from the camelCase config block
    And the Secret renders MCP_AUTH_TOKEN from authToken (or a generated token)
    And the Deployment wires NAMESPACE via fieldRef, MY_SERVICE_ACCOUNT_NAME, RESULT_SERVICE_URL and the RUNNER_IMAGE
