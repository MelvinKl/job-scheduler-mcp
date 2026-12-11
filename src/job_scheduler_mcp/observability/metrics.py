"""Metric families (jsm_*)."""
from prometheus_client import Counter, Gauge, Histogram, REGISTRY

jsm_jobs_total = Gauge(
    "jsm_jobs_total", "Managed jobs by kind/state", ["kind", "state"], registry=REGISTRY
)
jsm_runs_total = Gauge(
    "jsm_runs_total", "Managed runs by state/kind", ["state", "kind"], registry=REGISTRY
)
jsm_tool_calls_total = Counter(
    "jsm_tool_calls_total", "MCP tool calls", ["tool", "ok"], registry=REGISTRY
)
jsm_tool_call_duration_seconds = Histogram(
    "jsm_tool_call_duration_seconds", "Tool call duration", ["tool"], registry=REGISTRY
)
jsm_scheduler_tick_seconds = Histogram(
    "jsm_scheduler_tick_seconds", "Scheduler tick duration", registry=REGISTRY
)
jsm_scheduler_due_jobs = Gauge(
    "jsm_scheduler_due_jobs", "Due jobs per tick", registry=REGISTRY
)
jsm_scheduler_late_starts_total = Counter(
    "jsm_scheduler_late_starts_total", "Late starts", registry=REGISTRY
)
jsm_results_posts_total = Counter(
    "jsm_results_posts_total", "Result POSTs by status", ["status"], registry=REGISTRY
)
jsm_result_bytes = Histogram(
    "jsm_result_bytes", "Result annotation bytes", registry=REGISTRY
)
jsm_k8s_requests_total = Counter(
    "jsm_k8s_requests_total", "k8s API requests by op/status", ["op", "status"], registry=REGISTRY
)
jsm_k8s_request_seconds = Histogram(
    "jsm_k8s_request_seconds", "k8s API request duration", ["op"], registry=REGISTRY
)
jsm_up = Gauge("jsm_up", "1 while the process serves", registry=REGISTRY)

# fix private-name attributes used elsewhere
jsm_up.set(1)

scheduler_tick_seconds = jsm_scheduler_tick_seconds
scheduler_due_jobs = jsm_scheduler_due_jobs
scheduler_late_starts_total = jsm_scheduler_late_starts_total
results_posts_total = jsm_results_posts_total
result_bytes = jsm_result_bytes
k8s_requests = jsm_k8s_requests_total
k8s_request_seconds = jsm_k8s_request_seconds
