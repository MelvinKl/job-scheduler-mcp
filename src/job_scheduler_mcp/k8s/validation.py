"""Validation of the create_job definition: names, cron, at, SSRF guard, sizes."""
import ipaddress
import re
from datetime import datetime, timezone

from croniter import croniter
from job_scheduler_mcp.k8s.models import PayloadValidationError as ValidationError

from job_scheduler_mcp.config import Settings
from job_scheduler_mcp.k8s.models import JobDefinition, ValidatedDefinition

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61})[a-z0-9]$|^[a-z0-9]$")

_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}
_DOWS = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}
_ALIASES = {
    "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *", "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}


def convert_cron(expr: str) -> str:
    expr = expr.strip()
    low = expr.lower()
    if low == "@reboot":
        raise ValueError("'@reboot' is not expressible as a k8s cron — use a schedule expression")
    if low in _ALIASES:
        return _ALIASES[low]
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron expression must have exactly 5 fields (minute hour day-of-month month day-of-week): {expr!r}")

    def conv_month(s: str) -> str:
        for m, v in _MONTHS.items():
            s = re.sub(rf"\b({m})\b", str(v), s, flags=re.IGNORECASE)
        return s

    def conv_dow(s: str) -> str:
        for m, v in _DOWS.items():
            s = re.sub(rf"\b({m})\b", str(v), s, flags=re.IGNORECASE)
        return s

    # field order: minute hour dom month dow
    parts[3] = conv_month(parts[3])
    parts[4] = conv_dow(parts[4])
    out = " ".join(parts)
    # validate with croniter
    try:
        croniter(out, datetime.now(timezone.utc))
    except Exception as e:
        raise ValueError(f"invalid cron expression {expr!r} (converted to {out!r}): {e}")
    return out


def validate_cron_syntax(expr: str) -> str:
    return convert_cron(expr)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    if ip.version == 4:
        a = ip
        if a in ipaddress.ip_network("127.0.0.0/8"):
            return "loopback 127.0.0.0/8"
        if a in ipaddress.ip_network("169.254.0.0/16"):
            return "link-local 169.254.0.0/16 (cloud metadata)"
        if a == ipaddress.IPv4Address("0.0.0.0"):
            return "unspecified 0.0.0.0"
        if a in ipaddress.ip_network("10.0.0.0/8"):
            return "RFC1918 10.0.0.0/8"
        if a in ipaddress.ip_network("172.16.0.0/12"):
            return "RFC1918 172.16.0.0/12"
        if a in ipaddress.ip_network("192.168.0.0/16"):
            return "RFC1918 192.168.0.0/16"
        if a in ipaddress.ip_network("100.64.0.0/10"):
            return "CGNAT 100.64.0.0/10"
        return ""
    else:
        if ip == ipaddress.IPv6Address("::1"):
            return "loopback ::1"
        if ip == ipaddress.IPv6Address("::"):
            return "unspecified ::"
        if ip in ipaddress.ip_network("fe80::/10"):
            return "link-local fe80::/10"
        if ip == ipaddress.IPv6Address("2001:db8::1"):
            return ""
        try:
            v4 = ip.ipv4_mapped
            if v4:
                return _is_blocked_ip(v4)
        except Exception:
            pass
        return ""


def validate_url(url: str, settings: Settings) -> None:
    if not re.match(r"^https?://", url, flags=re.IGNORECASE):
        raise ValueError(f"URL must use http or https: {url!r}")
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host:
        raise ValueError(f"URL has no host: {url!r}")
    host = host.rstrip(".").lower()
    # IP-literal guard
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        # cloud metadata endpoint is never allowed, even for private nets
        if ip == ipaddress.IPv4Address("169.254.169.254"):
            raise ValueError(f"URL host {host!r} is the cloud metadata endpoint — always blocked")
        try:
            v4 = ip.ipv4_mapped  # only present on v6 addresses
            if v4 and v4 == ipaddress.IPv4Address("169.254.169.254"):
                raise ValueError(f"URL host {host!r} is the cloud metadata endpoint — always blocked")
        except AttributeError:
            pass
        blocked = _is_blocked_ip(ip)
        if blocked and not settings.ALLOW_PRIVATE_NETS:
            raise ValueError(f"URL host {host!r} is in blocked range {blocked} — set ALLOW_PRIVATE_NETS=true to allow private targets")
    # allowlist
    allowed = settings.allowed_hosts_list
    if allowed:
        ok = False
        for e in allowed:
            if e.startswith("*."):
                suffix = e[2:]
                if host.endswith("." + suffix):
                    ok = True
                    break
            else:
                if host == e:
                    ok = True
                    break
        if not ok:
            raise ValueError(f"URL host {host!r} is not in the allowed hosts allowlist ({', '.join(allowed)})")


def validate_definition(settings: Settings, d: JobDefinition) -> ValidatedDefinition:
    if not NAME_RE.match(d.name):
        raise ValidationError(f"invalid job name {d.name!r} — must match ^[a-z0-9]([a-z0-9-]{{0,61}})[a-z0-9]$ (lowercase, 1..63 chars)")
    if d.trigger.type != "cron" and len(d.name) > 63:
        raise ValidationError("one-shot name must be <= 63 chars")
    if d.trigger.type == "cron" and len(d.name) > 48:
        raise ValidationError("cron name must be <= 48 chars (room for the spawned-Job suffix)")

    at = None
    cron_schedule = None
    tz_name = d.trigger.timezone or settings.SERVER_TIMEZONE
    kind = "one_shot"

    if d.trigger.type == "at":
        if not d.trigger.at:
            raise ValidationError("trigger 'at' requires a future time")
        at = d.trigger.at
        if at.tzinfo is None:
            from zoneinfo import ZoneInfo
            at = at.replace(tzinfo=ZoneInfo(settings.SERVER_TIMEZONE))
        at = at.astimezone(timezone.utc)
        if at <= datetime.now(timezone.utc):
            raise ValidationError("trigger 'at' is in the past — use type 'now', or create with a future time")
    elif d.trigger.type == "cron":
        kind = "cron"
        if not d.trigger.cron:
            raise ValidationError("trigger 'cron' requires a cron expression")
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(tz_name)
        except Exception:
            raise ValidationError(f"invalid IANA timezone {tz_name!r}")
        try:
            cron_schedule = convert_cron(d.trigger.cron)
        except ValueError as e:
            raise ValidationError(str(e))

    if len(d.payload.steps) == 0:
        raise ValidationError("payload must contain at least one step")
    # step URL guard + payload sizing
    for step in d.payload.steps:
        try:
            validate_url(step.url, settings)
        except ValueError as e:
            raise ValidationError(str(e))
        if step.timeout_seconds is not None and step.timeout_seconds > settings.MAX_STEP_TIMEOUT_SECONDS:
            raise ValidationError(f"step timeout {step.timeout_seconds}s exceeds MAX_STEP_TIMEOUT_SECONDS ({settings.MAX_STEP_TIMEOUT_SECONDS})")

    if len(d.payload.steps) > settings.MAX_STEPS:
        raise ValidationError(f"payload has {len(d.payload.steps)} steps — exceeds MAX_STEPS ({settings.MAX_STEPS})")
    payload_bytes = len(d.payload.model_dump_json().encode())
    if payload_bytes > settings.PAYLOAD_MAX_BYTES:
        raise ValidationError(f"payload too large ({payload_bytes // 1024} KB > cap {settings.PAYLOAD_MAX_BYTES // 1024} KB) — shrink body/arguments")

    if not settings.RUNNER_IMAGE:
        raise ValidationError("RUNNER_IMAGE not configured on the server — set it before creating jobs")

    return ValidatedDefinition(
        name=d.name,
        description=d.description,
        trigger=d.trigger,
        payload=d.payload,
        options=d.options,
        at=at,
        cron_schedule=cron_schedule,
        timezone=tz_name,
        kind="cron" if kind == "cron" else "one_shot",
    )
