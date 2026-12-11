# Requirements

Gherkin specifications for the job-scheduler-mcp. Each feature file holds the requirements of one theme; every
scenario is tagged `@REQ-NN`.

**Linking:** each requirement is linked to at least one test via the `@pytest.mark.req("REQ-NN")` marker
(registered in `pyproject.toml`). The linkage test `tests/test_requirements_linkage.py` parses every
`requirements/*.feature` file, extracts every `@REQ-NN` tag, and asserts that at least one test in `tests/` is
marked with that id — so a gherkin scenario can never exist without a covering test.

**Conventions:**
- REQ ids are stable within a release: `REQ-01`…`REQ-18`.
- A scenario describes one behavior; a single scenario may cover several sub-behaviors.
- A test may cover several requirements (it carries one marker per requirement it implements).
- The gherkin scenarios are *specification*, not an executable test suite — the executable tests are pytest
  tests in `tests/`.

| File | Theme | REQs |
|---|---|---|
| `jobs.feature` | one-shot jobs (list, now, at), deletion | REQ-01, REQ-02, REQ-03, REQ-11 |
| `cron.feature` | cron jobs, trigger, pause/resume | REQ-04, REQ-09, REQ-10 |
| `payloads.feature` | payloads, validation, scheduler loop, labeling | REQ-05, REQ-06, REQ-16 |
| `server.feature` | MCP surface, results, observability, inspect, overview | REQ-07, REQ-08, REQ-12, REQ-13, REQ-14, REQ-18 |
| `deployment.feature` | Helm chart | REQ-15 |
| `auth.feature` | bearer auth | REQ-17 |
