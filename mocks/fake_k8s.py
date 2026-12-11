"""In-memory fake k8s API server (http.server, thread).

Implements just enough of the batch/v1 + core/v1 API for the server to work:
  POST /apis/batch/v1/namespaces/{ns}/jobs       (409 on duplicate)
  POST /apis/batch/v1/namespaces/{ns}/cronjobs   (409 on duplicate)
  GET  /apis/batch/v1/namespaces/{ns}/jobs?labelSelector=k=v[,k=v]   (by name or list)
  GET  /apis/batch/v1/namespaces/{ns}/cronjobs?labelSelector=
  PATCH /apis/batch/v1/namespaces/{ns}/jobs/{name}     (merge-patch)
  PATCH /apis/batch/v1/namespaces/{ns}/cronjobs/{name} (merge-patch)
  DELETE /apis/batch/v1/namespaces/{ns}/jobs/{name}    (cascades to child pods)
  DELETE /apis/batch/v1/namespaces/{ns}/cronjobs/{name} (cascades to owned jobs + pods)
  GET  /api/v1/namespaces/{ns}                          (200 canned)
  GET  /api/v1/namespaces/{ns}/pods?labelSelector=      (by job-name label)
  GET  /api/v1/namespaces/{ns}/pods/{name}/log          (text/plain)

Runner simulation: when FAKE_SIMULATE_RUNNER is set (default "1" when run standalone),
creating a Job auto-creates a pod <job>-a1b2c (labels batch.kubernetes.io/job-name=<job>)
and after FAKE_SUCCESS_DELAY seconds flips the pod to Succeeded and the Job to
Succeeded (with conditions). Cron jobs spawn child Jobs every FAKE_CRON_INTERVAL
seconds (default 30) with ownerReferences + managed labels.
"""
import json
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = 8099


class FakeStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.jobs = {}       # name -> job dict
        self.crons = {}      # name -> cron dict
        self.pods = {}       # name -> pod dict
        self.cron_counter = 0
        self.patch_log = []  # recorded PATCH calls (for test assertions)
        self.create_log = []
        self.delete_log = []
        self.start_time = time.time()
        self.runner_sim = True

    def job_name_for_cron(self, cron_name):
        return f"{cron_name}-{''.join(random.choices('abcdef0123456789', k=5))}"


def _parse_label_selector(s):
    if not s:
        return {}
    out = {}
    for part in s.split(","):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _matches_labels(obj, selector):
    labels = (obj.get("metadata") or {}).get("labels") or {}
    return all(labels.get(k) == v for k, v in selector.items())


def _now_rfc3339():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mk_job(name, body):
    job = dict(body)
    job["apiVersion"] = "batch/v1"
    job["kind"] = "Job"
    meta = job.setdefault("metadata", {})
    meta.setdefault("name", name)
    meta.setdefault("creationTimestamp", _now_rfc3339())
    job.setdefault("status", {"conditions": [], "startTime": None, "succeeded": 0, "failed": 0})
    return job


def _mk_pod(job_name, job_meta_labels=None):
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": f"{job_name}-{''.join(random.choices('abcde', k=5))}",
            "creationTimestamp": _now_rfc3339(),
            "labels": {
                "batch.kubernetes.io/job-name": job_name,
                **(job_meta_labels or {}),
            },
        },
        "spec": {"restartPolicy": "Never", "containers": [{"name": "runner", "image": "fake"}]},
        "status": {
            "phase": "Running",
            "containerStatuses": [{
                "name": "runner",
                "image": "fake:1",
                "imageID": "fake:1",
                "ready": False,
                "restartCount": 0,
                "state": {"running": {"startedAt": _now_rfc3339()}},
            }],
        },
    }


def _success_delay():
    import os
    try:
        return float(os.environ.get("FAKE_SUCCESS_DELAY", "5"))
    except Exception:
        return 5.0


def _auto_success_job(job_name, delay, body=None, store=None):
    def work():
        time.sleep(delay)
        with store.lock:
            pod = None
            for p in store.pods.values():
                if (p.get("metadata", {}).get("labels") or {}).get("batch.kubernetes.io/job-name") == job_name:
                    pod = p
                    break
            if pod:
                pod["status"]["phase"] = "Succeeded"
                pod["status"]["containerStatuses"] = [{
                    "name": "runner",
                    "image": "fake:1",
                    "imageID": "fake:1",
                    "ready": True,
                    "restartCount": 0,
                    "state": {"terminated": {"exitCode": 0, "reason": "Completed", "startedAt": pod["status"]["containerStatuses"][0]["state"]["running"]["startedAt"], "finishedAt": _now_rfc3339()}},
                }]
            job = store.jobs.get(job_name)
            if job:
                status = job.setdefault("status", {})
                status["succeeded"] = 1
                status["conditions"] = [
                    {"type": "Active", "status": "False", "lastTransitionTime": _now_rfc3339()},
                    {"type": "Complete", "status": "True", "reason": "Job completed",
                     "lastTransitionTime": _now_rfc3339()},
                ]

    threading.Thread(target=work, daemon=True).start()


def _cron_runner_spawn(cron_name, interval, body=None, store=None):
    """Every interval, spawn a Job for the cron (runner simulation)."""
    def work():
        while True:
            time.sleep(interval)
            with store.lock:
                cron = store.crons.get(cron_name)
                if not cron:
                    break
                if cron.get("spec", {}).get("suspend"):
                    continue
                store.cron_counter += 1
                job_name = store.job_name_for_cron(cron_name)
                labels = {}
                job_template = cron.get("spec", {}).get("jobTemplate", {})
                src_meta = job_template.get("metadata", {})
                labels = dict(src_meta.get("labels") or {})
                labels["batch.kubernetes.io/cronjob-name"] = cron_name
                labels["job-scheduler.mcp/managed-by"] = "job-scheduler-mcp"
                labels["job-scheduler.mcp/name"] = cron_name
                labels["job-scheduler.mcp/trigger"] = "cron"
                job = _mk_job(job_name, {
                    "metadata": {
                        "name": job_name,
                        "namespace": cron.get("metadata", {}).get("namespace", "default"),
                        "labels": labels,
                        "annotations": {"trigger-reason": "cron"},
                        "creationTimestamp": _now_rfc3339(),
                    },
                    "spec": {
                        "suspend": False,
                        "template": job_template.get("spec", {}).get("template", {}),
                        "ttlSecondsAfterFinished": job_template.get("spec", {}).get("ttlSecondsAfterFinished"),
                        "backoffLimit": job_template.get("spec", {}).get("backoffLimit", 0),
                    },
                })
                job["metadata"]["ownerReferences"] = [{
                    "apiVersion": "batch/v1",
                    "kind": "CronJob",
                    "name": cron_name,
                    "uid": str(random.randint(10**18, 10**19 - 1)),
                    "controller": True,
                    "blockOwnerDeletion": True,
                }]
                self.store.jobs[job_name] = job
                # also add ownerRef to store metadata
                pod = _mk_pod(job_name)
                self.store.pods[pod["metadata"]["name"]] = pod
                _auto_success_job(job_name, _success_delay(), store=store)

    threading.Thread(target=work, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fake-k8s/1.0"

    # -- plumbing ------------------------------------------------------
    def _json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(self, status, txt):
        body = txt.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # silence
        pass

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    def _handle(self, method):
        url = urlparse(self.path)
        path = url.path
        qs = parse_qs(url.query)
        m = re.match(r"^/apis/batch/v1/namespaces/([^/]+)/(jobs|cronjobs)(?:/([^/]+))?$", path)
        if m:
            ns, coll, name = m.group(1), m.group(2), m.group(3)
            return self._batch(method, ns, coll, name, qs)
        m = re.match(r"^/api/v1/namespaces/([^/]+)/pods(?:/([^/]+)/log)?$", path)
        if m:
            ns, pod = m.group(1), m.group(2)
            return self._pods(method, ns, pod, qs)
        m = re.match(r"^/api/v1/namespaces/([^/]+)$", path)
        if m:
            return self._namespace(method, m.group(1))
        self._json(404, {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Failure", "message": f"no route for {method} {path}", "reason": "NotFound"})

    # -- batch --------------------------------------------------------
    def _batch(self, method, ns, coll, name, qs):
        with self.store.lock:
            store = self.store.jobs if coll == "jobs" else self.store.crons
            if method == "POST":
                body = self._read_body()
                body = json.loads(body) if isinstance(body, bytes) else body
                body_name = body.get("metadata", {}).get("name") or name
                if body_name in store:
                    return self._json(409, {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Failure", "message": f'name "{body_name}" is already in use', "reason": "AlreadyExists"})
                if coll == "jobs":
                    job = _mk_job(body_name, body)
                    store[body_name] = job
                    self.store.create_log.append({"kind": "Job", "name": body_name})
                    # runner simulation
                    if self.store.runner_sim:
                        pod = _mk_pod(body_name)
                        self.store.pods[pod["metadata"]["name"]] = pod
                        _auto_success_job(body_name, _success_delay(), store=self.store)
                        # record a RESULT_JSON log by fake job spec? no — pod logs endpoint
                        self._fake_pod_result_log(body_name)
                    return self._json(201, job)
                else:
                    cron = dict(body)
                    cron["apiVersion"] = "batch/v1"
                    cron["kind"] = "CronJob"
                    meta = cron.setdefault("metadata", {})
                    meta.setdefault("name", body_name)
                    meta.setdefault("creationTimestamp", _now_rfc3339())
                    cron.setdefault("status", {"lastScheduleTime": None})
                    store[body_name] = cron
                    self.store.create_log.append({"kind": "CronJob", "name": body_name})
                    if self.store.runner_sim:
                        import os
                        interval = int(os.environ.get("FAKE_CRON_INTERVAL", "30"))
                        if interval > 0:
                            _cron_runner_spawn(body_name, interval, store=self.store)
                    return self._json(201, cron)

            if method == "GET":
                if name:
                    obj = store.get(name)
                    if not obj:
                        return self._json(404, {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Failure", "message": f"jobs.batch \"{name}\" not found", "reason": "NotFound"})
                    return self._json(200, obj)
                selector = _parse_label_selector(qs.get("labelSelector", [""])[0])
                items = [o for o in store.values() if _matches_labels(o, selector)]
                kind = "JobList" if coll == "jobs" else "CronJobList"
                return self._json(200, {"apiVersion": "batch/v1", "kind": kind, "items": items})

            if method == "PATCH":
                if not name:
                    return self._json(400, {"kind": "Status", "apiVersion": "v1", "status": "Failure", "message": "PATCH requires name"})
                obj = store.get(name)
                if not obj:
                    return self._json(404, {"kind": "Status", "apiVersion": "v1", "status": "Failure", "message": f"not found: {name}"})
                patch = self._read_body()
                patch = json.loads(patch) if isinstance(patch, bytes) else patch
                self.store.patch_log.append({"kind": coll, "name": name, "patch": patch})
                _merge_patch(obj, patch)
                return self._json(200, obj)

            if method == "DELETE":
                if not name:
                    return self._json(400, {"kind": "Status", "apiVersion": "v1", "status": "Failure", "message": "DELETE requires name"})
                if name not in store:
                    return self._json(404, {"kind": "Status", "apiVersion": "v1", "status": "Failure", "message": "not found"})
                del store[name]
                self.store.delete_log.append({"kind": coll, "name": name})
                if coll == "jobs":
                    # cascade pods
                    for pn in [pn for pn, p in list(self.store.pods.items()) if (p.get("metadata", {}).get("labels") or {}).get("batch.kubernetes.io/job-name") == name]:
                        del self.store.pods[pn]
                else:
                    # cascade owned jobs + their pods
                    for jn in [jn for jn, j in list(self.store.jobs.items()) if (j.get("metadata", {}).get("ownerReferences") or []) and any(r.get("name") == name for r in j["metadata"]["ownerReferences"])]:
                        del self.store.jobs[jn]
                        for pn in [pn for pn, p in list(self.store.pods.items()) if (p.get("metadata", {}).get("labels") or {}).get("batch.kubernetes.io/job-name") == jn]:
                            del self.store.pods[pn]
                    for pn in [pn for pn, p in list(self.store.pods.items()) if (p.get("metadata", {}).get("labels") or {}).get("job-scheduler.mcp/cron") == name]:
                        del self.store.pods[pn]
                return self._json(200, {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Success"})

            self._json(405, {"kind": "Status", "apiVersion": "v1", "status": "Failure", "message": "method not allowed"})

    # -- pods ----------------------------------------------------------
    def _pods(self, method, ns, pod, qs):
        with self.store.lock:
            if pod:
                p = self.store.pods.get(pod)
                if not p:
                    return self._text(404, "pod not found")
                # return logs (text/plain)
                return self._text(200, self._pod_log_for(pod))
            selector = _parse_label_selector(qs.get("labelSelector", [""])[0])
            items = [p for p in self.store.pods.values() if _matches_labels(p, selector)]
            return self._json(200, {"apiVersion": "v1", "kind": "PodList", "items": items})

    def _pod_log_for(self, pod_name):
        # match the pod to its job
        with self.store.lock:
            for pn, p in self.store.pods.items():
                if pn == pod_name:
                    job_name = (p.get("metadata", {}).get("labels") or {}).get("batch.kubernetes.io/job-name")
                    break
            else:
                job_name = ""
            job = self.store.jobs.get(job_name) if job_name else None
            job_spec = ""
            if job:
                try:
                    pod_template = job["spec"]["template"]
                    for e in pod_template["spec"]["containers"][0].get("env", []):
                        if e.get("name") == "JOB_SPEC":
                            job_spec = e.get("value") or ""
                            break
                except Exception:
                    pass
            url = ""
            try:
                spec = json.loads(job_spec)
                if spec.get("steps"):
                    url = spec["steps"][0].get("url", "")
            except Exception:
                pass
            result = {
                "pod": pod_name,
                "namespace": "default",
                "job": job_name or "",
                "logical_name": (job.get("metadata", {}).get("labels", {}) or {}).get("job-scheduler.mcp/name", "") if job else "",
                "exit": 0,
                "finished_at": _now_rfc3339(),
                "steps": [{"index": 1, "type": "api", "ok": True, "duration_ms": 12,
                           "api": {"http_status": 200, "headers": {}, "body": url}}],
            }
            lines = [
                f"[job e2e-now step 1/1] api GET {url} -> 200 (12 bytes, 10 ms) OK",
                f"RESULT_JSON={json.dumps(result)}",
            ]
            return "\n".join(lines)

    # -- namespace ------------------------------------------------------
    def _namespace(self, method, ns):
        return self._json(200, {"apiVersion": "v1", "kind": "Namespace",
                                "metadata": {"name": ns, "creationTimestamp": _now_rfc3339()}})

    # -- helpers -------------------------------------------------------
    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b""
        return raw

    def _fake_pod_result_log(self, job_name):
        pass  # placeholder — pod logs are produced dynamically


def _merge_patch(obj, patch):
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(obj.get(k), dict):
            _merge_patch(obj[k], v)
        else:
            obj[k] = v


def _spawn_server(host="127.0.0.1", port=PORT):
    fresh = FakeStore()

    class BoundHandler(Handler):
        def __init__(self, *a, **kw):
            self.store = fresh
            super().__init__(*a, **kw)

    server = ThreadingHTTPServer((host, port), BoundHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.fake_store = fresh
    return server


def main():
    import os
    port = int(os.environ.get("FAKE_K8S_PORT", str(PORT)))
    host = os.environ.get("FAKE_K8S_HOST", "0.0.0.0")
    server = _spawn_server(host, port)
    print(f"fake k8s listening on {host}:{port}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
