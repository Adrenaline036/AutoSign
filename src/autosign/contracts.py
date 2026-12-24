import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RESULTS = {
    "success": "已收到站点签到成功确认",
    "already_signed": "站点确认已签到",
    "failed": "签到未成功",
    "needs_action": "请登录或完成验证",
    "uncertain": "未确认提交结果，请到站点核对",
}


class Problem(Exception):
    def __init__(self, code="INVALID", status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def require(condition, code="INVALID", status=400):
    if not condition:
        raise Problem(code, status)


def keys(data, required=(), optional=()):
    require(isinstance(data, dict))
    require(set(required) <= data.keys() <= set(required) | set(optional))


def boolean(value):
    require(type(value) is bool)
    return value


def number(value, low, high):
    require(type(value) is int and low <= value <= high)
    return value


def text(value, maximum=60, code="INVALID"):
    require(isinstance(value, str) and 0 < len(value.strip()) <= maximum, code)
    require(value.isprintable(), code)
    return value.strip()


def timing(data):
    zone = text(data["timezone"], 80)
    try:
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise Problem() from None
    at = text(data["daily_time"], 5)
    require(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", at))
    return dict(enabled=boolean(data["enabled"]), daily_time=at, timezone=zone)


def plan(data):
    keys(data, ("enabled", "daily_time", "timezone", "jitter_minutes", "max_retries",
                "retry_delay_minutes"))
    return dict(timing(data), jitter_minutes=number(data["jitter_minutes"], 0, 180),
                max_retries=number(data["max_retries"], 0, 5),
                retry_delay_minutes=number(data["retry_delay_minutes"], 1, 120))


def iso(epoch):
    return datetime.fromtimestamp(epoch, UTC).isoformat()


def job_time(epoch, zone):
    return datetime.fromtimestamp(epoch, ZoneInfo(zone))
