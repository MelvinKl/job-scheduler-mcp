"""Async wrapper over kubernetes-asyncio; typed errors; everything namespaced."""
import json
import time

from kubernetes_asyncio import client

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.log import get_logger

log = get_logger()


class K8sNotFound(Exception):
    pass


class K8sConflict(Exception):
    pass


class K8sBadRequest(Exception):
    pass


class K8sClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.namespace = settings.NAMESPACE
        self._api = None
        self._core = None
        self._api_client = None

    async def _get_api_client(self):
        if self._api_client is not None:
            return self._api_client
        from kubernetes_asyncio.client import Configuration
        from kubernetes_asyncio.config import load_incluster_config, load_kube_config
        config = Configuration()
        if self.settings.K8S_API_URL:
            config.host = self.settings.K8S_API_URL
            config.verify_ssl = False
            config.api_key = {"BearerToken": self.settings.K8S_API_TOKEN}
            config.api_key_prefix = {"BearerToken": "Bearer"}
        else:
            try:
                load_incluster_config(client_configuration=config)
            except Exception:
                await load_kube_config(client_configuration=config)
        self._api_client = client.ApiClient(config)
        return self._api_client

    async def _apis(self):
        ac = await self._get_api_client()
        if self._api is None:
            self._api = client.BatchV1Api(ac)
            self._core = client.CoreV1Api(ac)
        return self._api, self._core

    async def _call(self, coro_call, op: str):
        start = time.monotonic()
        try:
            result = await coro_call
            elapsed = time.monotonic() - start
            _metrics(op, "success", elapsed)
            return result
        except Exception as e:
            status = getattr(e, "status", None)
            err = _err_message(e)
            log.error("k8s.error", {"op": op, "code": status, "message": err})
            _metrics(op, str(status or "error"), time.monotonic() - start)
            if status == 404:
                raise K8sNotFound(err)
            if status == 409:
                raise K8sConflict(err)
            if status == 422:
                raise K8sBadRequest(err)
            raise

    # ---- jobs ----
    async def create_job(self, job):
        api, _ = await self._apis()
        return await self._call(api.create_namespaced_job(namespace=self.namespace, body=job), "create_job")

    async def get_job(self, name: str):
        api, _ = await self._apis()
        return await self._call(api.read_namespaced_job(namespace=self.namespace, name=name), "get_job")

    async def list_managed_jobs(self):
        api, _ = await self._apis()
        resp = await self._call(
            api.list_namespaced_job(namespace=self.namespace,
                                    label_selector="job-scheduler.mcp/managed-by=job-scheduler-mcp"),
            "list_jobs")
        return resp.items or []

    async def patch_job(self, name: str, json_patch_body: dict):
        api, _ = await self._apis()
        return await self._call(
            api.patch_namespaced_job(namespace=self.namespace, name=name, body=json_patch_body),
            "patch_job")

    async def unsuspend_job(self, name: str):
        return await self.patch_job(name, {"spec": {"suspend": False}})

    async def suspend_job(self, name: str):
        return await self.patch_job(name, {"spec": {"suspend": True}})

    async def patch_job_annotations(self, name: str, annotations: dict):
        return await self.patch_job(name, {"metadata": {"annotations": annotations}})

    async def delete_job(self, name: str):
        api, _ = await self._apis()
        return await self._call(
            api.delete_namespaced_job(namespace=self.namespace, name=name, propagation_policy="Background"),
            "delete_job")

    # ---- cronjobs ----
    async def create_cron(self, cron):
        api, _ = await self._apis()
        return await self._call(api.create_namespaced_cron_job(namespace=self.namespace, body=cron), "create_cron")

    async def get_cron(self, name: str):
        api, _ = await self._apis()
        return await self._call(api.read_namespaced_cron_job(namespace=self.namespace, name=name), "get_cron")

    async def list_managed_crons(self):
        api, _ = await self._apis()
        resp = await self._call(
            api.list_namespaced_cron_job(namespace=self.namespace,
                                         label_selector="job-scheduler.mcp/managed-by=job-scheduler-mcp"),
            "list_crons")
        return resp.items or []

    async def list_jobs_of_cron(self, cron_name: str):
        api, _ = await self._apis()
        resp = await self._call(
            api.list_namespaced_job(namespace=self.namespace,
                                    label_selector=f"batch.kubernetes.io/cronjob-name={cron_name}"),
            "list_jobs_of_cron")
        jobs = list(resp.items or [])
        resp2 = await self._call(
            api.list_namespaced_job(namespace=self.namespace,
                                    label_selector=f"job-scheduler.mcp/cron={cron_name}"),
            "list_jobs_of_cron")
        seen = {j.metadata.name for j in jobs}
        for j in resp2.items or []:
            if j.metadata.name not in seen:
                seen.add(j.metadata.name)
                jobs.append(j)
        return jobs

    async def patch_cron(self, name: str, json_patch_body: dict):
        api, _ = await self._apis()
        return await self._call(
            api.patch_namespaced_cron_job(namespace=self.namespace, name=name, body=json_patch_body),
            "patch_cron")

    async def delete_cron(self, name: str):
        api, _ = await self._apis()
        return await self._call(
            api.delete_namespaced_cron_job(namespace=self.namespace, name=name, propagation_policy="Background"),
            "delete_cron")

    # ---- pods / namespaces ----
    async def list_pods_of_job(self, job_name: str):
        _, core = await self._apis()
        resp = await self._call(
            core.list_namespaced_pod(namespace=self.namespace,
                                     label_selector=f"batch.kubernetes.io/job-name={job_name}"),
            "list_pods")
        return resp.items or []

    async def get_pod_logs(self, pod_name: str, tail_lines: int = 200, container: str = "runner"):
        _, core = await self._apis()
        try:
            return await self._call(
                core.read_namespaced_pod_log(namespace=self.namespace, name=pod_name,
                                             tail_lines=tail_lines, container=container),
                "get_pod_logs")
        except Exception:
            try:
                return await self._call(
                    core.read_namespaced_pod_log(namespace=self.namespace, name=pod_name,
                                                 tail_lines=tail_lines),
                    "get_pod_logs")
            except Exception:
                return ""

    async def get_namespace(self, name: str):
        _, core = await self._apis()
        return await self._call(core.read_namespace(name=name), "get_namespace")


def _metrics(op: str, status: str, elapsed: float):
    try:
        from job_scheduler_mcp.observability import metrics
        metrics.k8s_requests.labels(op=op, status=str(status)).inc()
        metrics.k8s_request_seconds.labels(op=op).observe(elapsed)
    except Exception:
        pass


def _err_message(e) -> str:
    try:
        body = e.body if hasattr(e, "body") else None
        if isinstance(body, str) and body:
            try:
                body = json.loads(body)
                return str(body.get("message", str(body)[:300]))
            except Exception:
                return body[:300]
        if isinstance(body, dict):
            return str(body.get("message", str(body)[:300]))
        return getattr(e, "reason", None) or str(e)[:300] or "k8s error"
    except Exception:
        return str(e)[:300]
