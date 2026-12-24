import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .contracts import job_time

DEFAULT = dict(enabled=True, timezone="Asia/Shanghai", daily_time="08:00",
               jitter_minutes=15, max_retries=2, retry_delay_minutes=5)


def wall_time(day, at, zone):
    # 重复时刻只用第一次。不存在的时刻按时区跳变向后平移。
    local = datetime.fromisoformat(f"{day}T{at}:00").replace(tzinfo=ZoneInfo(zone), fold=0)
    return int(local.timestamp())


def next_slot(schedule, now, *, after=None, draw=random.randint):
    zone = schedule["timezone"]
    day = job_time(now, zone).date()
    if after:
        day = max(day, datetime.fromisoformat(after).date() + timedelta(days=1))
    if wall_time(day, schedule["daily_time"], zone) <= now:
        day += timedelta(days=1)
    start = wall_time(day, schedule["daily_time"], zone)
    return day.isoformat(), start + draw(0, schedule["jitter_minutes"] * 60)


def today(account, now):
    if account["login_state"] in ("empty", "expired"):
        return "needs_action"
    zone = account["schedule"]["timezone"]
    status = account["last_status"]
    if status and status != "needs_action":
        if job_time(account["last_at"], zone).date() == job_time(now, zone).date():
            return status
    return None
