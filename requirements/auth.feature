# Auth requirements
# Linked from tests via: @pytest.mark.req("REQ-xx")

@REQ-17
Feature: Bearer auth middleware

  @REQ-17
  Scenario: An empty MCP_AUTH_TOKEN logs a warning and lets requests through (open mode)
    Given MCP_AUTH_TOKEN is not set
    When the server starts
    Then a warning is logged about the open mode
    And requests to /mcp and /api/results are not rejected with 401

  @REQ-17
  Scenario: /mcp and /api/results require the bearer token
    Given MCP_AUTH_TOKEN is set
    When a client calls /mcp or /api/results without the token
    Then the response is 401
    When a client calls /mcp or /api/results with the token
    Then the request passes

  @REQ-17
  Scenario: /healthz /readyz /metrics bypass the token gate
    Given MCP_AUTH_TOKEN is set
    When a client calls /healthz /readyz /metrics without the token
    Then the requests are served and never 401
