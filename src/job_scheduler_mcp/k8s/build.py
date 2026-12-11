"""Exact mapping: validated job definition -> batch/v1 Job / CronJob."""
from datetime import datetime, timezone

from kubernetes_asyncio.client.models.v1_cron_job import V1CronJob
from kubernetes_asyncio.client.models.v1_cron_job_spec import V1CronJobSpec
from kubernetes_asyncio.client.models.v1_container import V1Container
from kubernetes_asyncio.client.models.v1_env_var import V1EnvVar
from kubernetes_asyncio.client.models.v1_env_var_source import V1EnvVarSource
from kubernetes_asyncio.client.models.v1_job import V1Job
from kubernetes_asyncio.client.models.v1_job_spec import V1JobSpec
from kubernetes_asyncio.client.models.v1_job_template_spec import V1JobTemplateSpec
from kubernetes_asyncio.client.models.v1_label_selector import V1LabelSelector
from kubernetes_asyncio.client.models.v1_object_field_selector import V1ObjectFieldSelector
from kubernetes_asyncio.client.models.v1_object_meta import V1ObjectMeta
from kubernetes_asyncio.client.models.v1_pod_spec import V1PodSpec
from kubernetes_asyncio.client.models.v1_pod_template_spec import V1PodTemplateSpec
from kubernetes_asyncio.client.models.v1_resource_requirements import V1ResourceRequirements

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.models import ValidatedDefinition

MANAGED_BY_LABEL = "job-scheduler.mcp/managed-by"
NAME_LABEL = "job-scheduler.mcp/name"
TRIGGER_LABEL = "job-scheduler.mcp/trigger"
CRON_LABEL = "job-scheduler.mcp/cron"
MANUAL_LABEL = "job-scheduler.mcp/manual"
SCHEDULED_START_ANNOTATION = "job-scheduler.mcp/scheduled-start"
STARTED_AT_ANNOTATION = "job-scheduler.mcp/started-at"
SCHEDULE_ANNOTATION = "job-scheduler.mcp/schedule"
DESCRIPTION_ANNOTATION = "job-scheduler.mcp/description"
RESULT_ANNOTATION = "job-scheduler.mcp/result"
RESULT_AT_ANNOTATION = "job-scheduler.mcp/result-at"


def managed_labels(name: str, trigger: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    labels = {
        MANAGED_BY_LABEL: "job-scheduler-mcp",
        NAME_LABEL: name,
        TRIGGER_LABEL: trigger,
    }
    if extra:
        labels.update(extra)
    return labels


def _pod_template(settings: Settings, d: ValidatedDefinition, labels: dict[str, str]) -> V1PodTemplateSpec:
    env = [
        V1EnvVar(name="JOB_SPEC", value=d.payload.model_dump_json()),
        V1EnvVar(name="JOB_NAME", value=d.name),
        V1EnvVar(name="STEP_TIMEOUT_SECONDS", value=str(settings.DEFAULT_STEP_TIMEOUT_SECONDS)),
        V1EnvVar(name="CAPTURE_MAX_BYTES", value=str(settings.CAPTURE_MAX_BYTES)),
    ]
    if settings.RESULT_SERVICE_URL:
        env.append(V1EnvVar(name="RESULT_ENDPOINT", value=settings.RESULT_SERVICE_URL))
    if settings.MCP_AUTH_TOKEN:
        env.append(V1EnvVar(name="RESULT_TOKEN", value=settings.MCP_AUTH_TOKEN))
    env.append(V1EnvVar(name="POD_NAME", value_from=V1EnvVarSource(field_ref=V1ObjectFieldSelector(api_version="v1", field_path="metadata.name"))))
    env.append(V1EnvVar(name="POD_NAMESPACE", value_from=V1EnvVarSource(field_ref=V1ObjectFieldSelector(api_version="v1", field_path="metadata.namespace"))))

    container = V1Container(
        name="runner",
        image=settings.RUNNER_IMAGE,
        env=env,
        resources=V1ResourceRequirements(requests={}, limits={}),
    )
    return V1PodTemplateSpec(
        metadata=V1ObjectMeta(labels=labels),
        spec=V1PodSpec(
            restart_policy="Never",
            service_account_name=settings.MY_SERVICE_ACCOUNT_NAME,
            containers=[container],
        ),
    )


def _resolve_ttl(settings: Settings, d: ValidatedDefinition) -> int:
    if d.options and d.options.ttl_seconds is not None:
        return d.options.ttl_seconds
    if settings.DEFAULT_TTL_SECONDS >= 0:
        return settings.DEFAULT_TTL_SECONDS
    return 0


def _resolve_backoff(settings: Settings, d: ValidatedDefinition) -> int:
    if d.options and d.options.backoff_limit is not None:
        return d.options.backoff_limit
    return settings.DEFAULT_BACKOFF_LIMIT


def _resolve_deadline(settings: Settings, d: ValidatedDefinition) -> int | None:
    if d.options and d.options.active_deadline_seconds is not None:
        return d.options.active_deadline_seconds
    return settings.deadline_seconds()


def build_job(settings: Settings, d: ValidatedDefinition) -> V1Job:
    trigger = d.trigger
    labels = managed_labels(d.name, trigger.type)
    annotations: dict[str, str] = {}
    if d.description:
        annotations[DESCRIPTION_ANNOTATION] = d.description[:1024]
    if trigger.type == "at" and d.at is not None:
        annotations[SCHEDULED_START_ANNOTATION] = _fmt_utc(d.at)

    template = _pod_template(settings, d, labels)
    spec = V1JobSpec(
        suspend=(trigger.type == "at"),
        backoff_limit=_resolve_backoff(settings, d),
        ttl_seconds_after_finished=_resolve_ttl(settings, d),
        active_deadline_seconds=_resolve_deadline(settings, d),
        template=template,
        selector=V1LabelSelector(match_labels=labels),
    )
    return V1Job(
        api_version="batch/v1",
        kind="Job",
        metadata=V1ObjectMeta(name=d.name, namespace=settings.NAMESPACE, labels=labels, annotations=annotations),
        spec=spec,
    )


def build_cron(settings: Settings, d: ValidatedDefinition) -> V1CronJob:
    labels = managed_labels(d.name, "cron")
    annotations: dict[str, str] = {SCHEDULE_ANNOTATION: d.cron_schedule or ""}
    if d.description:
        annotations[DESCRIPTION_ANNOTATION] = d.description[:1024]

    template = _pod_template(settings, d, labels)
    job_spec = V1JobSpec(
        backoff_limit=_resolve_backoff(settings, d),
        ttl_seconds_after_finished=_resolve_ttl(settings, d),
        active_deadline_seconds=_resolve_deadline(settings, d),
        template=template,
        selector=V1LabelSelector(match_labels=labels),
    )
    job_template = V1JobTemplateSpec(metadata=V1ObjectMeta(labels=labels), spec=job_spec)
    spec = V1CronJobSpec(
        schedule=d.cron_schedule or "",
        time_zone=d.timezone if settings.CRON_TIMEZONE_SUPPORTED else None,
        suspend=bool(d.options and d.options.suspend),
        starting_deadline_seconds=60,
        successful_jobs_history_limit=10,
        failed_jobs_history_limit=10,
        concurrency_policy=settings.CRON_CONCURRENCY_POLICY,
        job_template=job_template,
    )
    return V1CronJob(
        api_version="batch/v1",
        kind="CronJob",
        metadata=V1ObjectMeta(name=d.name, namespace=settings.NAMESPACE, labels=labels, annotations=annotations),
        spec=spec,
    )


def build_manual_run_job(settings: Settings, cron: V1CronJob, cron_name: str) -> V1Job:
    """A standalone Job cloned from a CronJob's jobTemplate (trigger_job on a cron)."""
    import secrets
    import random

    suffix = "".join(random.choices("0123456789abcdef", k=6))
    name = f"{cron_name}-m{suffix}"
    job_template = cron.spec.job_template
    src_labels = dict((job_template.metadata.labels or {}) if job_template.metadata else {})
    labels = dict(src_labels)
    labels[CRON_LABEL] = cron_name
    labels[MANUAL_LABEL] = "true"
    labels[TRIGGER_LABEL] = "cron"
    labels[NAME_LABEL] = cron_name

    ttl = job_template.spec.ttl_seconds_after_finished or settings.DEFAULT_TTL_SECONDS
    spec = V1JobSpec(
        suspend=False,
        backoff_limit=job_template.spec.backoff_limit or 0,
        ttl_seconds_after_finished=ttl,
        active_deadline_seconds=job_template.spec.active_deadline_seconds,
        template=job_template.spec.template,
        selector=V1LabelSelector(match_labels=labels),
    )
    # ensure job template labels match selector
    template = spec.template
    template.metadata = V1ObjectMeta(labels=labels)

    return V1Job(
        api_version="batch/v1",
        kind="Job",
        metadata=V1ObjectMeta(
            name=name,
            namespace=settings.NAMESPACE,
            labels=labels,
            annotations={"trigger-reason": "manual"},
        ),
        spec=spec,
    )


def _fmt_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
