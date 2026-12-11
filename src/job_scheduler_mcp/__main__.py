"""Entrypoint: python -m job_scheduler_mcp"""
from job_scheduler_mcp.config import get_settings
from job_scheduler_mcp.log import setup_logging, get_logger


def main() -> None:
    settings = get_settings()
    setup_logging(settings)
    log = get_logger()
    log.info(
        "server.startup",
        {
            "port": settings.MCP_HTTP_PORT,
            "namespace": settings.NAMESPACE,
            "runner_image": settings.RUNNER_IMAGE,
            "auth": "on" if settings.MCP_AUTH_TOKEN else "off",
            "scheduler": "on" if settings.SCHEDULER_ENABLED else "off",
        },
    )
    if not settings.RUNNER_IMAGE:
        log.warning("runner_image.missing", {"note": "RUNNER_IMAGE is empty — job creation will fail until it is set"})
    import uvicorn
    from job_scheduler_mcp.http.app import create_app

    app = create_app(settings)
    uvicorn.run(app, host=settings.MCP_HTTP_HOST, port=settings.MCP_HTTP_PORT, log_level="warning")


if __name__ == "__main__":
    main()
