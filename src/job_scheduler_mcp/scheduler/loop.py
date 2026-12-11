"""The tick loop that unsuspends due one-shot jobs."""
import asyncio
from datetime import datetime, timezone

from job_scheduler_mcp.log import get_logger
from job_scheduler_mcp.k8s.build import SCHEDULED_START_ANNOTATION, STARTED_AT_ANNOTATION

log = get_logger()


def _parse_rfc3339(s: str):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def is_due(job, now: datetime) -> tuple[bool, datetime | None]:
    if not job.spec or job.spec.suspend is not True:
        return False, None
    annotations = (job.metadata.annotations or {}) if job.metadata else {}
    start = _parse_rfc3339(annotations.get(SCHEDULED_START_ANNOTATION, ""))
    if start is None:
        return False, None
    return start <= now, start


async def tick(client, settings) -> dict:
    """One scheduler iteration. Returns a stats dict."""
    import time
    start = time.monotonic()
    jobs = await client.list_managed_jobs()
    now = datetime.now(timezone.utc)
    due = []
    for j in jobs:
        d, scheduled_at = is_due(j, now)
        if d:
            due.append((j, scheduled_at))
    due.sort(key=lambda x: x[1])

    started = 0
    skipped = 0
    started_late = 0

    for j, scheduled_at in due:
        try:
            # optimistic re-check
            fresh = await client.get_job(j.metadata.name)
            if fresh.spec and fresh.spec.suspend is not True:
                skipped += 1
                continue
            fresh = await client.patch_job(fresh.metadata.name, {
                "spec": {"suspend": False},
                "metadata": {"annotations": {STARTED_AT_ANNOTATION: now.strftime("%Y-%m-%dT%H:%M:%SZ")}},
            })
            started += 1
            if scheduled_at and (now - scheduled_at).total_seconds() > 60:
                started_late += 1
                log.warning("job.started_late", {
                    "job": j.metadata.name,
                    "scheduled_at": scheduled_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "lag_s": round((now - scheduled_at).total_seconds(), 1),
                })
        except Exception as e:
            log.error("scheduler.error", {"job": j.metadata.name, "error": str(e)[:200]})

    elapsed = time.monotonic() - start
    log.info("scheduler.tick", {
        "jobs_seen": len(jobs),
        "due": len(due),
        "started": started,
        "skipped": skipped,
        "tick_ms": round(elapsed * 1000, 1),
    })
    try:
        from job_scheduler_mcp.observability import metrics
        metrics.scheduler_tick_seconds.observe(elapsed)
        metrics.scheduler_due_jobs.set(len(due))
        if started_late:
            metrics.scheduler_late_starts_total.inc(started_late)
    except Exception:
        pass
    return {"jobs_seen": len(jobs), "due": len(due), "started": started, "skipped": skipped, "started_late": started_late}


async def run_loop(client, settings, stop_event: asyncio.Event) -> None:
    jobs = await client.list_managed_jobs()
    due_now = 0
    now = datetime.now(timezone.utc)
    for j in jobs:
        d, _ = is_due(j, now)
        if d:
            due_now += 1
    log.info("scheduler.start", {"namespace": settings.NAMESPACE, "managed_jobs": len(jobs), "due_now": due_now})
    while not stop_event.is_set():
        try:
            await tick(client, settings)
        except Exception as e:
            log.error("scheduler.tick_failed", {"error": str(e)[:300]})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.SCHEDULER_TICK_SECONDS)
        except asyncio.TimeoutError:
            pass
