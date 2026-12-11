"""ASGI app factory: routes + auth middleware + lifespan."""
import asyncio
import hmac
import time
from contextlib import asynccontextmanager

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from job_scheduler_mcp.log import get_logger

log = get_logger()


class AuthMiddleware:
    def __init__(self, app, token):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in ("/healthz", "/readyz", "/metrics"):
            await self.app(scope, receive, send)
            return
        if not self.token:
            # open mode
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode("latin-1")
        expected = f"Bearer {self.token}"
        ok = hmac.compare_digest(auth, expected) if auth else False
        if not ok:
            response = JSONResponse({"error": "unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_app(settings):
    from job_scheduler_mcp.mcp.server import create_mcp
    from job_scheduler_mcp.k8s.client import K8sClient
    from job_scheduler_mcp.results import record_result
    from job_scheduler_mcp.scheduler.loop import run_loop

    client = K8sClient(settings)
    mcp = create_mcp(settings, client)
    http_app = mcp.streamable_http_app()

    started_at = time.time()

    @asynccontextmanager
    async def lifespan(app):
        # startup
        if not settings.MCP_AUTH_TOKEN:
            log.warning("auth.open", {"note": "MCP_AUTH_TOKEN not set — the server is UNAUTHENTICATED; set it in production"})
        scheduler_task = None
        stop_event = asyncio.Event()
        try:
            from job_scheduler_mcp.observability import metrics
            metrics.jsm_up.set(1)
        except Exception:
            pass
        log.info("server.startup", {"port": settings.MCP_HTTP_PORT, "namespace": settings.NAMESPACE,
                                     "runner_image": settings.RUNNER_IMAGE,
                                     "auth": "on" if settings.MCP_AUTH_TOKEN else "off",
                                     "scheduler": "on" if settings.SCHEDULER_ENABLED else "off"})
        # Start the MCP session manager (its task group must run for requests)
        async with mcp.session_manager.run():
            if settings.SCHEDULER_ENABLED:
                scheduler_task = asyncio.create_task(run_loop(client, settings, stop_event))
            try:
                yield
            finally:
                stop_event.set()
                if scheduler_task:
                    try:
                        await asyncio.wait_for(scheduler_task, timeout=5)
                    except asyncio.TimeoutError:
                        scheduler_task.cancel()
                if client._api_client is not None:
                    await client._api_client.close()

    app = Starlette(
        debug=False,
        routes=None,  # -- replaced below
        middleware=[Middleware(AuthMiddleware, token=settings.MCP_AUTH_TOKEN)],
        lifespan=lifespan,
    )

    import starlette.routing as sr

    async def _healthz(request):
        return JSONResponse({"status": "ok", "namespace": settings.NAMESPACE, "runner_image": settings.RUNNER_IMAGE,
                             "auth": "on" if settings.MCP_AUTH_TOKEN else "off",
                             "scheduler": "on" if settings.SCHEDULER_ENABLED else "off",
                             "uptime_s": round(time.time() - started_at, 1)})

    async def _readyz(request):
        try:
            import asyncio
            await asyncio.wait_for(client.get_namespace(settings.NAMESPACE), timeout=2.0)
            return JSONResponse({"ready": True})
        except Exception as e:
            return JSONResponse({"ready": False, "reason": str(e)[:200]}, status_code=503)

    async def _metrics(request):
        if not settings.METRICS_ENABLED:
            return JSONResponse({"error": "disabled"}, status_code=404)
        from starlette.responses import PlainTextResponse
        from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
        import job_scheduler_mcp.observability.metrics  # noqa: F401 — ensure families exist
        body = generate_latest()
        return PlainTextResponse(body.decode("utf-8"), media_type=CONTENT_TYPE_LATEST)

    async def _results(request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"recorded": False, "reason": "invalid json"}, status_code=400)
        status, resp = await record_result(client, settings, body)
        try:
            from job_scheduler_mcp.observability import metrics
            metrics.results_posts_total.labels(status=str(status)).inc()
        except Exception:
            pass
        return JSONResponse(resp, status_code=status)

    app.router.routes.append(sr.Route("/healthz", _healthz, methods=["GET"]))
    app.router.routes.append(sr.Route("/readyz", _readyz, methods=["GET"]))
    app.router.routes.append(sr.Route("/metrics", _metrics, methods=["GET"]))
    app.router.routes.append(sr.Route("/api/results", _results, methods=["POST"]))
    app.router.routes.append(sr.Mount("/", app=http_app))
    return app
