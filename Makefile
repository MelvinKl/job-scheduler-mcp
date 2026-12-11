.PHONY: test coverage lint helm-lint docker-build docker-push helm-install helm-upgrade helm-uninstall clean

test:        ## run the test suite
	uv run pytest -q

coverage:    ## run tests with coverage (fail_under=80)
	uv run pytest -q --cov=src/job_scheduler_mcp --cov-report=term-missing

lint:        ## helm lint + optional ruff (if present)
	helm lint chart/
	helm template job-scheduler chart/ -n job-scheduler > /dev/null

docker-build: ## build both images (local docker; on the beryllium host via ssh)
	docker build -t job-scheduler-mcp:latest .
	docker build -t job-scheduler-mcp-runner:latest -f runner/Dockerfile runner/

helm-lint:   ## lint the helm chart
	helm lint chart/
	helm template job-scheduler chart/ -n job-scheduler > /dev/null

clean:
	rm -rf .coverage .pytest_cache **/__pycache__ src/*.egg-info
