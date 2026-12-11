"""Result intake: POST /api/results — runner reports back; recorded as a Job annotation."""
import json
from datetime import datetime, timezone

from job_scheduler_mcp.k8s.build import RESULT_ANNOTATION, RESULT_AT_ANNOTATION, MANAGED_BY_LABEL
from job_scheduler_mcp.log import get_logger

log = get_logger()


def truncate_result(result: dict, cap: int) -> tuple[dict, bool]:
    """Deep-string truncation until JSON fits; sets truncated=True."""
    result = json.loads(json.dumps(result))
    if len(json.dumps(result, default=str)) <= cap:
        return result, False

    # truncate every string field longer than 1000 chars (deepest first)
    def clip(v, min_len=1000):
        if isinstance(v, str):
            if len(v) > min_len:
                return v[:min_len] + "…[truncated]"
            return v
        if isinstance(v, dict):
            return {k: clip(x, min_len) for k, x in v.items()}
        if isinstance(v, list):
            return [clip(x, min_len) for x in v]
        return v

    for _ in range(5):
        result = clip(result, 1000)
        if len(json.dumps(result, default=str)) <= cap:
            result["truncated"] = True
            return result, True
        result = clip(result, 200)
        if len(json.dumps(result, default=str)) <= cap:
            result["truncated"] = True
            return result, True
    # last resort: metadata + note
    return {"truncated": True, "note": "result exceeded annotation cap"}, True


async def record_result(client, settings, body: dict) -> tuple[int, dict]:
    namespace = body.get("namespace", "")
    if namespace != settings.NAMESPACE:
        return 403, {"recorded": False, "reason": "namespace mismatch"}
    job_name = body.get("job")
    if not job_name:
        return 400, {"recorded": False, "reason": "missing job"}
    try:
        job = await client.get_job(job_name)
    except Exception:
        return 404, {"recorded": False, "reason": "unknown job"}
    labels = (job.metadata.labels or {}) if job.metadata else {}
    if labels.get(MANAGED_BY_LABEL) != "job-scheduler-mcp":
        return 403, {"recorded": False, "reason": "not a managed job"}

    result = body.get("result")
    if not isinstance(result, dict):
        return 400, {"recorded": False, "reason": "missing result"}

    cap = settings.RESULT_ANNOTATION_CAP
    truncated = False
    result, truncated = truncate_result(result, cap)
    result_json = json.dumps(result, default=str)
    if len(result_json) > cap:
        result = {"truncated": True, "note": "result exceeded annotation cap"}
        result_json = json.dumps(result)
        truncated = True

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        await client.patch_job_annotations(job_name, {
            RESULT_ANNOTATION: result_json,
            RESULT_AT_ANNOTATION: now,
        })
    except Exception as e:
        log.error("results.post", {"job": job_name, "pod": body.get("pod", ""), "status": 502, "error": str(e)[:200]})
        return 502, {"recorded": False, "reason": "k8s error"}

    log.info("results.post", {"job": job_name, "pod": body.get("pod", ""), "bytes": len(result_json), "status": 200})
    try:
        from job_scheduler_mcp.observability import metrics
        metrics.results_posts_total.labels(status="200").inc()
        metrics.result_bytes.observe(len(result_json))
    except Exception:
        pass
    return 200, {"recorded": True, "truncated": truncated}
