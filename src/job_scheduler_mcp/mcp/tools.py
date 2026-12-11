"""The 10 MCP tools (spec: plan.md §6/§JSM-5)."""
import json
import random
import time
from datetime import datetime, timedelta, timezone

from croniter import croniter

from job_scheduler_mcp.k8s.client import K8sNotFound, K8sConflict
from job_scheduler_mcp.k8s.build import (
    MANAGED_BY_LABEL, NAME_LABEL, TRIGGER_LABEL, CRON_LABEL, MANUAL_LABEL,
    SCHEDULED_START_ANNOTATION, STARTED_AT_ANNOTATION, RESULT_ANNOTATION, RESULT_AT_ANNOTATION,
    SCHEDULE_ANNOTATION, DESCRIPTION_ANNOTATION, build_job, build_cron, build_manual_run_job,
)
from job_scheduler_mcp.k8s.models import (
    JobDefinition, JobTrigger, JobOptions, JobPayload, ValidatedDefinition, ApiStep, McpStep,
)
from job_scheduler_mcp.k8s.validation import validate_definition
from job_scheduler_mcp.log import get_logger

log = get_logger()


def _fmt_utc(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _tool_errors(tool):
    return lambda e: (log.error("tool.call", {"tool": tool, "ok": False, "error": str(e)[:200]}), None)[1]


class ToolContext:
    def __init__(self, settings, client):
        self.settings = settings
        self.client = client


def register_tools(mcp, ctx: ToolContext):
    settings = ctx.settings
    client = ctx.client

    def _task_id():
        return str(random.randint(0, 10**16))

    def get_job_state(job):
        """Returns (state, started_at, finished_at)."""
        if job.spec and job.spec.suspend:
            return "scheduled", None, None
        status = job.status
        if status is None or status.conditions is None:
            return "running", None, None
        started_at = finished_at = None
        for cond in status.conditions or []:
            if cond.type == "Complete" and cond.status == "True":
                finished_at = _parse(cond.last_transition_time) or finished_at
        # derive from conditions
        t = ""
        failed = False
        succeeded = False
        for cond in status.conditions or []:
            tp = (cond.type or "")
            if tp == "Failed" and cond.status == "True":
                failed = True
                finished_at = _parse(cond.last_transition_time) or finished_at
            if tp == "Complete" and cond.status == "True":
                succeeded = True
                finished_at = _parse(cond.last_transition_time) or finished_at
        # started_at from active condition
        for cond in status.conditions or []:
            if cond.type == "Active" and cond.status == "True":
                started_at = _parse(cond.last_transition_time) or started_at
        if succeeded:
            return "succeeded", started_at, finished_at
        if failed:
            return "failed", started_at, finished_at
        return "running", started_at, None

    def next_start_for_at(job):
        ann = (job.metadata.annotations or {}) if job.metadata else {}
        return ann.get(SCHEDULED_START_ANNOTATION)

    def next_start_for_cron(cron):
        # next croniter occurrence (display only)
        try:
            tz = cron.spec.time_zone or settings.SERVER_TIMEZONE
            zone = __import__("zoneinfo").ZoneInfo(tz)
            nxt = croniter(cron.spec.schedule, datetime.now(zone)).get_next(datetime)
            return nxt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            return None

    def cron_trigger_human(cron, paused):
        tz = cron.spec.time_zone or settings.SERVER_TIMEZONE
        name = "cron"
        sched = cron.spec.schedule
        if paused:
            return f"cron (paused): {sched} ({tz})"
        return f"cron: {sched} ({tz})"

    def one_shot_trigger_human(job):
        labels = job.metadata.labels or {}
        trigger = labels.get(TRIGGER_LABEL, "now")
        if trigger == "at":
            ann = (job.metadata.annotations or {})
            at = ann.get(SCHEDULED_START_ANNOTATION)
            if at:
                return f"at {at}"
            return "at"
        return "immediate"

    def resolve_result(job):
        """result resolution: annotation -> logs (RESULT_JSON=) -> raw tail -> null"""
        ann = (job.metadata.annotations or {}) if job.metadata else {}
        res_json = ann.get(RESULT_ANNOTATION)
        if res_json:
            try:
                return {"source": "annotation", "result": json.loads(res_json)}
            except Exception:
                pass
        try:
            pods = getattr(job, "_pods", None) or []
        except Exception:
            pods = []
        return None  # async pod fetch handled by caller

    def pods_of_job(job):
        return getattr(job, "_pods", [])

    # ---------- tools ----------

    @mcp.tool(name="list_jobs", description="List managed one-shot jobs and cron jobs (classified by state).")
    async def list_jobs(kind: str = "all", include_finished: bool = True, limit: int = 50, offset: int = 0) -> dict:
        start = time.monotonic()
        try:
            return await _list_jobs(kind, include_finished, limit, offset)
        finally:
            _duration("list_jobs", start, None)

    async def _list_jobs(kind, include_finished, limit, offset):
        jobs = await client.list_managed_jobs()
        crons = await client.list_managed_crons()

        # find owned cron-runs to exclude (ownerRef or label cron=)
        owned = set()
        all_cron_jobs = {}
        for cron in crons:
            try:
                cron_jobs = await client.list_jobs_of_cron(cron.metadata.name)
                for cj in cron_jobs:
                    owned.add(cj.metadata.name)
                    all_cron_jobs[cj.metadata.name] = cron.metadata.name
            except Exception:
                pass

        entries = []
        for j in jobs:
            name = j.metadata.name
            labels = j.metadata.labels or {}
            if name in owned:
                continue
            labels = j.metadata.labels or {}
            trigger = labels.get(TRIGGER_LABEL, "now")
            state, started_at, finished_at = get_job_state(j)
            if state in ("succeeded", "failed") and not include_finished:
                continue
            entries.append({
                "id": f"job/{name}",
                "name": name,
                "kind": "one_shot",
                "state": state,
                "trigger": one_shot_trigger_human(j),
                "next_start": next_start_for_at(j) if trigger == "at" else None,
                "started_at": _fmt_utc(started_at),
                "finished_at": _fmt_utc(finished_at),
                "pod": None,  # filled in by get_job path if needed
                "has_result": bool((j.metadata.annotations or {}).get(RESULT_ANNOTATION)),
            })

        for c in crons:
            paused = bool(c.spec.suspend)
            entries.append({
                "id": f"cron/{c.metadata.name}",
                "name": c.metadata.name,
                "kind": "cron",
                "state": "paused" if paused else "active",
                "trigger": cron_trigger_human(c, paused),
                "next_start": None if paused else next_start_for_cron(c),
                "started_at": None,
                "finished_at": None,
                "pod": None,
                "has_result": False,
            })

        # filter
        if kind == "one_shot":
            entries = [e for e in entries if e["kind"] == "one_shot"]
        elif kind == "cron":
            entries = [e for e in entries if e["kind"] == "cron"]

        counts = {
            "one_shot": sum(1 for e in entries if e["kind"] == "one_shot"),
            "cron": sum(1 for e in entries if e["kind"] == "cron"),
            "running": sum(1 for e in entries if e["state"] == "running"),
            "failed": sum(1 for e in entries if e["state"] == "failed"),
            "total": len(entries),
        }
        total = len(entries)
        page = entries[offset:offset + limit]
        # metrics refresh
        try:
            from job_scheduler_mcp.observability import metrics
            for e in entries:
                metrics.jsm_jobs_total.labels(kind=e["kind"], state=e["state"]).set(1)
        except Exception:
            pass
        return {"jobs": page, "counts": counts, "limit": limit, "offset": offset, "total": total}

    def _duration(tool, start, ok):
        try:
            from job_scheduler_mcp.observability import metrics
            metrics.jsm_tool_calls_total.labels(tool=tool, ok="true" if ok is not False else "false").inc()
            metrics.jsm_tool_call_duration_seconds.labels(tool=tool).observe(time.monotonic() - start)
        except Exception:
            pass

    @mcp.tool(name="create_job", description="Create a managed job (one-shot 'now'/'at' or 'cron').")
    async def create_job(name: str, trigger: dict, payload: dict, options: dict | None = None, description: str | None = None) -> dict:
        start = time.monotonic()
        try:
            result = await _create_job(name, trigger, payload, options, description)
            _duration("create_job", start, True)
            log.info("job.created" if result["kind"] == "one_shot" else "cron.created", {
                "id": result["id"], "kind": result["kind"], "trigger": trigger.get("type"),
                "steps": len(payload.get("steps", [])), "payload_bytes": 0,
            })
            return result
        except Exception as e:
            _duration("create_job", start, False)
            log.error("tool.call", {"tool": "create_job", "ok": False, "error": str(e)[:200]})
            raise

    async def _create_job(name, trigger, payload, options, description):
        trig = JobTrigger(**trigger)
        pay = JobPayload(**payload)
        opts = JobOptions(**options) if options else None
        d = JobDefinition(name=name, description=description, trigger=trig, payload=pay, options=opts)
        try:
            v = validate_definition(settings, d)
        except Exception as e:
            raise ValueError(str(e))

        if v.kind == "cron":
            job = build_cron(settings, v)
            try:
                await client.create_cron(job)
            except K8sConflict as e:
                raise ValueError(f"a job/cron named '{name}' already exists — delete it first or pick another name")
            return {
                "id": f"cron/{name}", "kind": "cron", "name": name,
                "state": "paused" if (opts and opts.suspend) else "active",
                "next_start": "immediate" if False else None,
                "k8s_object": {"kind": "CronJob", "name": name, "namespace": settings.NAMESPACE},
            }
        else:
            job = build_job(settings, v)
            try:
                await client.create_job(job)
            except K8sConflict as e:
                raise ValueError(f"a job/cron named '{name}' already exists — delete it first or pick another name")
            state = "scheduled" if trig.type == "at" else "running"
            return {
                "id": f"job/{name}", "kind": "one_shot", "name": name,
                "state": state,
                "next_start": v.at.strftime("%Y-%m-%dT%H:%M:%SZ") if v.at else "immediate",
                "k8s_object": {"kind": "Job", "name": name, "namespace": settings.NAMESPACE},
            }

    @mcp.tool(name="get_job", description="Get a job/cron definition, state, pod and result.")
    async def get_job(id: str) -> dict:
        return await _get_job(id)

    async def _get_job(id: str):
        start = time.monotonic()
        try:
            return await _get_job_impl(id)
        except Exception:
            _duration("get_job", start, False)
            raise
        finally:
            _duration("get_job", start, True)

    async def _get_job_impl(id: str):
        kind, _, name = id.partition("/")
        if kind == "job":
            try:
                job = await client.get_job(name)
            except K8sNotFound:
                raise ValueError(f"no job named '{name}' (checked one-shots and crons)")
            state, started_at, finished_at = get_job_state(job)
            ann = (job.metadata.annotations or {}) if job.metadata else {}
            pods = await client.list_pods_of_job(name)
            pod_info = None
            if pods:
                pod = pods[0]
                pod_phase = pod.status.phase if pod.status else None
                cstate = None
                if pod.status and pod.status.container_statuses:
                    for c in pod.status.container_statuses:
                        if c.name == "runner":
                            cs = c.state
                            if cs and cs.terminated:
                                cstate = {"state": "terminated", "reason": cs.terminated.reason or "", "message": cs.terminated.message or "", "exit_code": cs.terminated.exit_code}
                            elif cs and cs.running:
                                cstate = {"state": "running", "reason": "", "message": "", "exit_code": None}
                            break
                pod_info = {"name": pod.metadata.name, "phase": pod_phase, "container": cstate}
            result_info = None
            res_json = ann.get(RESULT_ANNOTATION)
            if res_json:
                try:
                    result_info = {"source": "annotation", "result": json.loads(res_json)}
                except Exception:
                    pass
            if result_info is None and pods:
                logs = await client.get_pod_logs(pods[0].metadata.name, tail_lines=200)
                for line in logs.splitlines():
                    if line.startswith("RESULT_JSON="):
                        try:
                            result_info = {"source": "logs", "result": json.loads(line[len("RESULT_JSON="):])}
                        except Exception:
                            break
                        break
                if result_info is None and logs:
                    result_info = {"source": "logs", "raw": logs[-16000:]}
            # payload from env
            env = {}
            try:
                template = job.spec.template
                for e in (template.spec.containers[0].env or []):
                    if e.name == "JOB_SPEC" and e.value:
                        env["job_spec"] = e.value
            except Exception:
                pass
            payload = None
            if env.get("job_spec"):
                try:
                    payload = json.loads(env["job_spec"])
                except Exception:
                    payload = None
            trigger_human = one_shot_trigger_human(job)
            return {
                "id": id, "name": name, "kind": "one_shot", "state": state,
                "trigger": trigger_human,
                "payload": payload,
                "options": {
                    "ttl_seconds": job.spec.ttl_seconds_after_finished,
                    "active_deadline_seconds": job.spec.active_deadline_seconds,
                    "backoff_limit": job.spec.backoff_limit,
                },
                "description": ann.get(DESCRIPTION_ANNOTATION),
                "scheduled_start": ann.get(SCHEDULED_START_ANNOTATION),
                "started_at": ann.get(STARTED_AT_ANNOTATION),
                "conditions": [{"type": c.type, "status": c.status, "reason": c.reason or "", "message": c.message or "", "last_transition_at": c.last_transition_time} for c in (job.status.conditions or [])] if job.status else [],
                "pod": pod_info,
                "result": result_info,
                "annotations": {
                    "scheduled-start": ann.get(SCHEDULED_START_ANNOTATION),
                    "started-at": ann.get(STARTED_AT_ANNOTATION),
                    "result-at": ann.get(RESULT_AT_ANNOTATION),
                },
            }
        elif kind == "cron":
            try:
                cron = await client.get_cron(name)
            except K8sNotFound:
                raise ValueError(f"no cron named '{name}' (checked one-shots and crons)")
            paused = bool(cron.spec.suspend)
            ann = (cron.metadata.annotations or {}) if cron.metadata else {}
            try:
                template = cron.spec.job_template.spec.template
                env = {}
                for e in (template.spec.containers[0].env or []):
                    if e.name == "JOB_SPEC" and e.value:
                        env["job_spec"] = e.value
                payload = json.loads(env["job_spec"]) if env.get("job_spec") else None
            except Exception:
                payload = None
            recent_runs = []
            try:
                cron_jobs = await client.list_jobs_of_cron(name)
                cron_jobs = sorted(cron_jobs, key=lambda j: j.metadata.creation_timestamp or "", reverse=True)
                for cj in cron_jobs[:10]:
                    state, started_at, finished_at = get_job_state(cj)
                    ann = (cj.metadata.annotations or {})
                    recent_runs.append({
                        "run_id": f"run/{cj.metadata.name}",
                        "job_name": name,
                        "state": state,
                        "started_at": _fmt_utc(started_at),
                        "finished_at": _fmt_utc(finished_at),
                        "manual": bool((cj.metadata.labels or {}).get(MANUAL_LABEL)),
                        "has_result": bool(ann.get(RESULT_ANNOTATION)),
                    })
            except Exception:
                pass
            return {
                "id": id, "name": name, "kind": "cron",
                "state": "paused" if paused else "active",
                "trigger": cron_trigger_human(cron, paused),
                "payload": payload,
                "options": {
                    "ttl_seconds": cron.spec.job_template.spec.ttl_seconds_after_finished,
                    "active_deadline_seconds": cron.spec.job_template.spec.active_deadline_seconds,
                    "backoff_limit": cron.spec.job_template.spec.backoff_limit,
                },
                "description": ann.get(DESCRIPTION_ANNOTATION),
                "schedule": cron.spec.schedule,
                "timezone": cron.spec.time_zone,
                "concurrency_policy": cron.spec.concurrency_policy,
                "starting_deadline_seconds": cron.spec.starting_deadline_seconds,
                "history_limits": [cron.spec.successful_jobs_history_limit, cron.spec.failed_jobs_history_limit],
                "last_scheduled_time": (cron.status.last_schedule_time if cron.status else None),
                "recent_runs": recent_runs,
            }
        else:
            raise ValueError(f"invalid id {id!r} — expected job/<name> or cron/<name>")

    @mcp.tool(name="delete_job", description="Delete a one-shot job or cron (cron delete cascades to run-Jobs).")
    async def delete_job(id: str) -> dict:
        start = time.monotonic()
        try:
            result = await _delete_job(id)
            _duration("delete_job", start, True)
            try:
                from job_scheduler_mcp.observability import metrics
            except Exception:
                pass
            kind = "cron" if id.startswith("cron/") else "one_shot"
            log.info("cron.deleted" if kind == "cron" else "job.deleted", {
                "id": id, "kind": kind,
                "result_was_recorded": result.get("result_was_recorded", False),
                "owned_jobs": result.get("owned_jobs_deleted"),
            })
            return result
        except Exception as e:
            _duration("delete_job", start, False)
            raise

    async def _delete_job(id: str):
        kind, _, name = id.partition("/")
        if kind == "job":
            try:
                job = await client.get_job(name)
            except K8sNotFound:
                raise ValueError(f"no job named '{name}' (checked one-shots and crons)")
            ann = (job.metadata.annotations or {})
            result_was_recorded = bool(ann.get(RESULT_ANNOTATION))
            await client.delete_job(name)
            return {
                "deleted": id, "k8s_kind": "Job",
                "result_was_recorded": result_was_recorded,
                "owned_jobs_deleted": None,
                "details": "scheduled one-shot cancelled" if (job.spec and job.spec.suspend) else "job deleted",
            }
        elif kind == "cron":
            try:
                cron = await client.get_cron(name)
            except K8sNotFound:
                raise ValueError(f"no cron named '{name}' (checked one-shots and crons)")
            owned = 0
            try:
                owned = len(await client.list_jobs_of_cron(name))
            except Exception:
                owned = 0
            await client.delete_cron(name)
            return {
                "deleted": id, "k8s_kind": "CronJob",
                "result_was_recorded": False,
                "owned_jobs_deleted": owned,
                "details": "cron deleted; owned run-Jobs will be GC'd",
            }
        raise ValueError(f"invalid id {id!r} — expected job/<name> or cron/<name>")

    @mcp.tool(name="trigger_job", description="Start a scheduled one-shot early, or create a manual run of a cron.")
    async def trigger_job(id: str) -> dict:
        start = time.monotonic()
        try:
            result = await _trigger_job(id)
            _duration("trigger_job", start, True)
            return result
        except Exception as e:
            _duration("trigger_job", start, False)
            raise

    async def _trigger_job(id: str):
        kind, _, name = id.partition("/")
        if kind == "job":
            try:
                job = await client.get_job(name)
            except K8sNotFound:
                raise ValueError(f"no job named '{name}' (checked one-shots and crons)")
            if not (job.spec and job.spec.suspend):
                raise ValueError("job is already started/finished — create a new job")
            ann = (job.metadata.annotations or {})
            start_time = _parse(ann.get(SCHEDULED_START_ANNOTATION))
            await client.unsuspend_job(name)
            log.info("run.manual", {"job": name})
            now = datetime.now(timezone.utc)
            started_late = False
            if start_time and (now - start_time).total_seconds() > 60:
                started_late = True
            return {
                "started": True, "run_id": f"run/{name}",
                "started_late": started_late,
                "note": "started before its scheduled time",
            }
        elif kind == "cron":
            try:
                cron = await client.get_cron(name)
            except K8sNotFound:
                raise ValueError(f"no cron named '{name}' (checked one-shots and crons)")
            now = datetime.now(timezone.utc)
            job = build_manual_run_job(settings, cron, name)
            try:
                await client.create_job(job)
            except K8sConflict as e:
                raise ValueError(f"a run named '{job.metadata.name}' already exists — try again")
            log.info("run.manual", {"cron": name, "job": job.metadata.name})
            return {
                "run_id": f"run/{job.metadata.name}",
                "state": "running", "manual": True, "cron_name": name,
            }
        raise ValueError(f"invalid id {id!r} — expected job/<name> or cron/<name>")

    @mcp.tool(name="pause_job", description="Pause a job (cron suspend / one-shot defer).")
    async def pause_job(id: str) -> dict:
        kind, _, name = id.partition("/")
        if kind == "cron":
            try:
                await client.patch_cron(name, {"spec": {"suspend": True}})
            except K8sNotFound:
                raise ValueError(f"no cron named '{name}' (checked one-shots and crons)")
            return {"paused": True, "state": "paused", "next_start": None}
        elif kind == "job":
            try:
                job = await client.get_job(name)
            except K8sNotFound:
                raise ValueError(f"no job named '{name}' (checked one-shots and crons)")
            state, _, _ = get_job_state(job)
            if state != "scheduled":
                raise ValueError("cannot pause a running/completed one-shot — delete it instead")
            await client.suspend_job(name)
            return {"paused": True, "state": "scheduled"}
        raise ValueError(f"invalid id {id!r}")

    @mcp.tool(name="resume_job", description="Resume a job (cron unsuspend / one-shot start now).")
    async def resume_job(id: str) -> dict:
        kind, _, name = id.partition("/")
        if kind == "cron":
            try:
                await client.patch_cron(name, {"spec": {"suspend": False}})
            except K8sNotFound:
                raise ValueError(f"no cron named '{name}' (checked one-shots and crons)")
            try:
                cron = await client.get_cron(name)
                next_start = next_start_for_cron(cron)
            except Exception:
                next_start = None
            return {"paused": False, "state": "active", "next_start": next_start}
        elif kind == "job":
            try:
                job = await client.get_job(name)
            except K8sNotFound:
                raise ValueError(f"no job named '{name}' (checked one-shots and crons)")
            state, _, _ = get_job_state(job)
            if state != "scheduled":
                raise ValueError("cannot resume a running/completed one-shot — create a new job")
            ann = (job.metadata.annotations or {})
            start_time = _parse(ann.get(SCHEDULED_START_ANNOTATION))
            await client.unsuspend_job(name)
            now = datetime.now(timezone.utc)
            lag_s = round((now - start_time).total_seconds(), 1) if start_time else 0
            return {"started": True, "started_late": lag_s > 60, "lag_s": lag_s}
        raise ValueError(f"invalid id {id!r}")

    @mcp.tool(name="list_runs", description="List runs (one-shot job itself, or cron's spawned/manual Jobs), newest first.")
    async def list_runs(job_id: str, status: str | None = None, limit: int = 20, offset: int = 0) -> dict:
        kind, _, name = job_id.partition("/")
        runs = []
        if kind == "job":
            try:
                job = await client.get_job(name)
            except K8sNotFound:
                raise ValueError(f"no job named '{name}'")
            state, started_at, finished_at = get_job_state(job)
            labels = job.metadata.labels or {}
            runs.append({
                "run_id": f"run/{name}", "job_name": labels.get(NAME_LABEL, name),
                "cron_name": labels.get(CRON_LABEL), "kind": "one-shot",
                "state": state, "attempts": 1,
                "started_at": _fmt_utc(started_at), "finished_at": _fmt_utc(finished_at),
                "has_result": bool((job.metadata.annotations or {}).get(RESULT_ANNOTATION)),
            })
        elif kind == "cron":
            try:
                cron = await client.get_cron(name)
            except K8sNotFound:
                raise ValueError(f"no cron named '{name}'")
            cron_jobs = await client.list_jobs_of_cron(name)
            cron_jobs = sorted(cron_jobs, key=lambda j: j.metadata.creation_timestamp or "", reverse=True)
            for cj in cron_jobs:
                state, started_at, finished_at = get_job_state(cj)
                labels = cj.metadata.labels or {}
                is_manual = bool(labels.get(MANUAL_LABEL))
                runs.append({
                    "run_id": f"run/{cj.metadata.name}",
                    "job_name": name,
                    "cron_name": name,
                    "kind": "manual" if is_manual else "cron-spawned",
                    "state": state, "attempts": 1,
                    "started_at": _fmt_utc(started_at), "finished_at": _fmt_utc(finished_at),
                    "has_result": bool((cj.metadata.annotations or {}).get(RESULT_ANNOTATION)),
                })
        else:
            raise ValueError(f"invalid id {job_id!r}")

        if status:
            runs = [r for r in runs if r["state"] == status]
        total = len(runs)
        page = runs[offset:offset + limit]
        return {"runs": page, "total": total}

    @mcp.tool(name="get_run", description="Get one run (a Job): state, attempts, result.")
    async def get_run(run_id: str) -> dict:
        kind, _, name = run_id.partition("/")
        if kind != "run":
            raise ValueError(f"invalid run id {run_id!r} — expected run/<job-name>")
        try:
            job = await client.get_job(name)
        except K8sNotFound:
            raise ValueError(f"no run named '{name}'")
        state, started_at, finished_at = get_job_state(job)
        labels = job.metadata.labels or {}
        cron_name = labels.get(CRON_LABEL)
        manual = bool(labels.get(MANUAL_LABEL))
        kind = "manual" if manual else ("cron-spawned" if cron_name else "one-shot")

        pods = await client.list_pods_of_job(name)
        attempts = []
        for pod in pods:
            cstate = None
            if pod.status and pod.status.container_statuses:
                for c in pod.status.container_statuses:
                    if c.name == "runner":
                        cs = c.state
                        if cs and cs.terminated:
                            cstate = {"exit_code": cs.terminated.exit_code, "reason": cs.terminated.reason or ""}
                        break
            attempts.append({"pod": pod.metadata.name, "phase": pod.status.phase if pod.status else None, "exit_code": cstate["exit_code"] if cstate else None, "reason": cstate["reason"] if cstate else ""})
        result_info = None
        ann = (job.metadata.annotations or {})
        res_json = ann.get(RESULT_ANNOTATION)
        if res_json:
            try:
                result_info = {"source": "annotation", "result": json.loads(res_json)}
            except Exception:
                pass
        if result_info is None and pods:
            logs = await client.get_pod_logs(pods[0].metadata.name, tail_lines=200)
            for line in logs.splitlines():
                if line.startswith("RESULT_JSON="):
                    try:
                        result_info = {"source": "logs", "result": json.loads(line[len("RESULT_JSON="):])}
                    except Exception:
                        break
                    break
            if result_info is None and logs:
                result_info = {"source": "logs", "raw": logs[-16000:]}
        return {
            "run_id": run_id,
            "job_name": labels.get(NAME_LABEL, name),
            "cron_name": cron_name,
            "kind": kind,
            "state": state,
            "attempts": attempts,
            "started_at": _fmt_utc(started_at),
            "finished_at": _fmt_utc(finished_at),
            "result": result_info,
        }

    @mcp.tool(name="get_overview", description="Single-call dashboard: counts, due-soon, alerts, scheduler info.")
    async def get_overview() -> dict:
        try:
            jobs = await client.list_managed_jobs()
            crons = await client.list_managed_crons()
        except Exception as e:
            raise ValueError(f"k8s API error: {e}")
        one_shot_total = scheduled = running = succeeded = failed = 0
        cron_total = active = paused = 0
        runs = {"total_jobs_in_ns_managed": 0, "failed_last_24h": 0}
        due_soon = []
        now = datetime.now(timezone.utc)
        try:
            from job_scheduler_mcp.scheduler.loop import is_due
        except Exception:
            is_due = None

        owned = set()
        for cron in crons:
            try:
                for cj in await client.list_jobs_of_cron(cron.metadata.name):
                    owned.add(cj.metadata.name)
            except Exception:
                pass

        for j in jobs:
            name = j.metadata.name
            if name in owned:
                continue
            state, _, finished_at = get_job_state(j)
            one_shot_total += 1
            if state == "scheduled":
                scheduled += 1
            elif state == "running":
                running += 1
            elif state == "succeeded":
                succeeded += 1
            elif state == "failed":
                failed += 1
                # failed_last_24h
                if finished_at and (now - finished_at) < timedelta(hours=24):
                    runs["failed_last_24h"] += 1
            if is_due:
                d, at = is_due(j, now)
                if d and at:
                    due_soon.append({"id": f"job/{name}", "name": name, "next_start": at.strftime("%Y-%m-%dT%H:%M:%SZ")})
                else:
                    # scheduled later but within the next hour — also worth surfacing
                    ann = (j.metadata.annotations or {}) if j.metadata else {}
                    future = _parse(ann.get(SCHEDULED_START_ANNOTATION))
                    if future and 0 < (future - now).total_seconds() < 3600:
                        due_soon.append({"id": f"job/{name}", "name": name, "next_start": future.strftime("%Y-%m-%dT%H:%M:%SZ")})
        for c in crons:
            cron_total += 1
            if c.spec.suspend:
                paused += 1
            else:
                active += 1
        all_jobs = jobs + [cj for c in crons for cj in []]  # cron runs count below
        runs["total_jobs_in_ns_managed"] = len(jobs)
        # alerts
        alerts = []
        for j in jobs:
            if j.metadata.name in owned:
                continue
            if j.spec and j.spec.suspend:
                continue
            state, _, finished_at = get_job_state(j)
            if state == "running":
                # check age
                try:
                    created = j.metadata.creation_timestamp
                    if created:
                        ctime = _parse(created)
                        if ctime and (now - ctime) > timedelta(hours=24):
                            alerts.append(f"job {j.metadata.name} running > 24 h")
                except Exception:
                    pass
        failed_last_hour = sum(1 for j in jobs if (j.metadata.name not in owned) and get_job_state(j)[0] == "failed" and (lambda f: f and (now - f) < timedelta(hours=1))(get_job_state(j)[2]))
        if failed_last_hour:
            alerts.append(f"{failed_last_hour} jobs failed in the last hour")

        return {
            "namespace": settings.NAMESPACE,
            "runner_image": settings.RUNNER_IMAGE,
            "auth": "on" if settings.MCP_AUTH_TOKEN else "off",
            "counts": {
                "one_shot": {"total": one_shot_total, "scheduled": scheduled, "running": running, "succeeded": succeeded, "failed": failed},
                "cron": {"total": cron_total, "active": active, "paused": paused},
                "runs": runs,
            },
            "due_soon": due_soon[:10],
            "alerts": alerts,
            "scheduler": {
                "tick_seconds": settings.SCHEDULER_TICK_SECONDS,
                "enabled": settings.SCHEDULER_ENABLED,
                "last_tick_at": None,
            },
        }

    return {
        "list_jobs": list_jobs,
        "create_job": create_job,
        "get_job": get_job,
        "delete_job": delete_job,
        "trigger_job": trigger_job,
        "pause_job": pause_job,
        "resume_job": resume_job,
        "list_runs": list_runs,
        "get_run": get_run,
        "get_overview": get_overview,
    }
