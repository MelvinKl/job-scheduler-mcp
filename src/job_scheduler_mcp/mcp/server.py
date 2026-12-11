"""FastMCP instance + streamable-HTTP app."""
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from job_scheduler_mcp.mcp.tools import ToolContext, register_tools


def create_mcp(settings, client) -> FastMCP:
    mcp = FastMCP(
        "job-scheduler",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_hosts_list,
        ),
    )
    ctx = ToolContext(settings, client)
    register_tools(mcp, ctx)
    return mcp
