"""REQ-15 — Helm chart is valid, lints and renders."""
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REQ = pytest.mark.req("REQ-15")
CHART_DIR = Path(__file__).resolve().parent.parent / "chart"


@REQ
def test_chart_files_exist_and_parse():
    chart = yaml.safe_load((CHART_DIR / "Chart.yaml").read_text())
    assert chart["name"] == "job-scheduler-mcp"
    assert chart["version"], "Chart.yaml needs a version"
    values = yaml.safe_load((CHART_DIR / "values.yaml").read_text())
    assert values["replicaCount"] == 1
    assert values["image"]["repository"]
    assert values["runnerImage"]["repository"]
    assert isinstance(values["config"], dict)
    assert isinstance(values["resources"], dict)
    assert isinstance(values["probes"], dict)
    assert (CHART_DIR / "templates" / "deployment.yaml").exists()
    assert (CHART_DIR / "templates" / "serviceaccount.yaml").exists()
    assert (CHART_DIR / "templates" / "role.yaml").exists()
    assert (CHART_DIR / "templates" / "rolebinding.yaml").exists()
    assert (CHART_DIR / "templates" / "configmap.yaml").exists()
    assert (CHART_DIR / "templates" / "secret.yaml").exists()
    assert (CHART_DIR / "templates" / "service.yaml").exists()


@REQ
def test_chart_values_are_camel_case_config_block():
    values = yaml.safe_load((CHART_DIR / "values.yaml").read_text())
    # every camelCase config key must map to an upper-snake env var
    # (spot-check the common ones the server reads)
    cfg = values["config"]
    for key in ("serverTimezone", "cronTimezoneSupported", "cronConcurrencyPolicy",
                "schedulerTickSeconds", "schedulerEnabled", "defaultTtlSeconds",
                "defaultBackoffLimit", "defaultStepTimeoutSeconds",
                "maxStepTimeoutSeconds", "captureMaxBytes", "payloadMaxBytes",
                "maxSteps", "resultAnnotationCap", "logLevel", "logJson", "metricsEnabled"):
        assert key in cfg, f"missing config key {key}"


@REQ
def test_chart_deployment_wires_env_from_configmap_and_secret():
    t = (CHART_DIR / "templates" / "deployment.yaml").read_text()
    assert "envFrom" in t
    assert "ConfigMap" in t or "config" in t.lower()
    assert "Secret" in t
    assert "MY_SERVICE_ACCOUNT_NAME" in t
    assert "RESULT_SERVICE_URL" in t
    assert "RUNNER_IMAGE" in t
    assert "NAMESPACE" in t
    # fieldRef wiring for NAMESPACE
    assert "fieldRef" in t


@REQ
def test_chart_role_grants_namespaced_batch_and_core():
    role = (CHART_DIR / "templates" / "role.yaml").read_text()
    assert role.count("batch") >= 1
    assert "jobs" in role and "cronjobs" in role
    assert "pods" in role and "pods/log" in role
    assert "namespaces" in role
    # verbs include delete/patch/update and get/list
    assert "patch" in role or "update" in role
    assert "get" in role


@REQ
def test_chart_service_is_clusterip_and_replicas_one():
    values = yaml.safe_load((CHART_DIR / "values.yaml").read_text())
    assert values["replicaCount"] == 1
    assert values["service"]["type"] == "ClusterIP"
    assert values["service"]["port"] == 8080
    deploy = (CHART_DIR / "templates" / "deployment.yaml").read_text()
    assert "replicas: {{ .Values.replicaCount }}" in deploy


@REQ
def test_helm_lint_and_template():
    if not shutil.which("helm"):
        pytest.skip("helm not installed")
    lint = subprocess.run(["helm", "lint", "chart"], capture_output=True, text=True, timeout=120)
    assert lint.returncode == 0, lint.stdout + lint.stderr
    tpl = subprocess.run(["helm", "template", "job-scheduler", "chart", "-n", "job-scheduler"],
                         capture_output=True, text=True, timeout=120)
    assert tpl.returncode == 0, tpl.stdout + tpl.stderr
    for kind in ("ServiceAccount", "Role", "RoleBinding", "ConfigMap", "Secret", "Deployment", "Service"):
        assert f"kind: {kind}" in tpl.stdout, f"rendered manifest missing {kind}"
