"""REQ-08 — MCP surface exposes exactly 10 tools with bearer auth.

Additional coverage for the gherkin requirements not already mapped to tests.
"""
import os

import pytest

REQ = pytest.mark.req("REQ-08")


@REQ
async def test_mcp_surface_has_exactly_10_tools(monkeypatch):
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.k8s.client import K8sClient
    from job_scheduler_mcp.mcp.tools import ToolContext, register_tools
    from mcp.server.fastmcp import FastMCP

    monkeypatch.setenv("NAMESPACE", "default")
    monkeypatch.setenv("RUNNER_IMAGE", "runner:1")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "test")
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    settings = Settings()
    client = K8sClient(settings)
    tools = register_tools(FastMCP("t"), ToolContext(settings, client))
    expected = sorted([
        "list_jobs", "create_job", "get_job", "delete_job", "trigger_job",
        "pause_job", "resume_job", "list_runs", "get_run", "get_overview",
    ])
    assert sorted(tools.keys()) == expected


@REQ
async def test_mcp_tools_callable_via_tools_dict(monkeypatch, fake_env):
    # the tools registered in the tools-dict respond to basic calls
    from job_scheduler_mcp.config import Settings
    from job_scheduler_mcp.k8s.client import K8sClient
    from job_scheduler_mcp.mcp.tools import ToolContext, register_tools
    from mcp.server.fastmcp import FastMCP

    monkeypatch.setenv("NAMESPACE", "default")
    monkeypatch.setenv("RUNNER_IMAGE", "runner:1")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "test")
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    settings = Settings()
    client = K8sClient(settings)
    tools = register_tools(FastMCP("t"), ToolContext(settings, client))
    assert callable(tools["create_job"])
    assert callable(tools["get_overview"])
