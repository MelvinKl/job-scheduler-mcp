"""Structured JSON logging (or plain one-line)."""
import json
import logging
from datetime import datetime, timezone

_plain_fmt = "%(asctime)s %(levelname)s %(name)s %(message)s"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = record.args if isinstance(record.args, dict) else (record.args[0] if record.args and isinstance(record.args, (tuple, list)) and isinstance(record.args[0], dict) else {})
        msg = record.msg if isinstance(record.msg, str) else str(record.msg)
        obj = {
            "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "event": msg,
            "fields": fields,
        }
        return json.dumps(obj, default=str)


def setup_logging(settings) -> logging.Logger:
    root = logging.getLogger()
    root.setLevel(settings.LOG_LEVEL)
    for h in list(root.handlers):
        root.removeHandler(h)
    handler = logging.StreamHandler()
    if settings.LOG_JSON:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(_plain_fmt))
    root.addHandler(handler)
    return root


def get_logger() -> logging.Logger:
    return logging.getLogger("job_scheduler_mcp")
