from datetime import date, datetime, timedelta
from random import uniform
from re import fullmatch as re_fullmatch
from typing import Callable, Optional, Tuple

from pytz import timezone as pytz_timezone

from app.core.config import settings
from app.log import logger

KEY_NEXT_RUN = "re0_checkin_next_run_ts"
KEY_LAST_DONE = "re0_checkin_last_done_date"
KEY_HISTORY = "re0_checkin_history"


def _tz():
    return pytz_timezone(settings.TZ)


def _parse_window_for_date(d: date, tz, time_range: str) -> Tuple[datetime, datetime]:
    s = (time_range or "06:00-09:00").strip()
    m = re_fullmatch(
        r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)",
        s,
    )
    if not m:
        h1, m1, h2, m2 = 6, 0, 9, 0
    else:
        h1, m1, h2, m2 = (
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4)),
        )
    start = tz.localize(datetime(d.year, d.month, d.day, h1, m1, 0))
    end = tz.localize(datetime(d.year, d.month, d.day, h2, m2, 0))
    return start, end


def _random_epoch_for_date(d: date, tz, time_range: str) -> float:
    ws, we = _parse_window_for_date(d, tz, time_range)
    return uniform(ws.timestamp(), we.timestamp())


def _pick_next_run_epoch(now: datetime, tz, time_range: str) -> float:
    today = now.date()
    ws, we = _parse_window_for_date(today, tz, time_range)
    tomorrow = today + timedelta(days=1)
    wsn, wen = _parse_window_for_date(tomorrow, tz, time_range)

    if now < ws:
        return uniform(ws.timestamp(), we.timestamp())
    if now < we:
        return uniform(max(now.timestamp(), ws.timestamp()), we.timestamp())
    return uniform(wsn.timestamp(), wen.timestamp())


def make_scheduler_tick(
    *,
    should_schedule: Callable[[], bool],
    get_time_range: Callable[[], str],
    get_data: Callable[[str], object],
    save_data: Callable[[str, object], None],
    run_once: Callable[[], Tuple[bool, str]],
) -> Callable[[], None]:
    """构造调度 tick 闭包，避免依赖全局 configer。"""

    def tick() -> None:
        if not should_schedule():
            return

        tz = _tz()
        now = datetime.now(tz=tz)
        today_str = now.strftime("%Y-%m-%d")
        time_range = get_time_range()

        last_done = get_data(KEY_LAST_DONE)
        if isinstance(last_done, str):
            last_done = last_done.strip()
        else:
            last_done = None

        raw_next = get_data(KEY_NEXT_RUN)
        next_ts: Optional[float]
        try:
            if raw_next is None:
                next_ts = None
            elif isinstance(raw_next, (int, float)):
                next_ts = float(raw_next)
            else:
                next_ts = float(str(raw_next).strip())
        except (TypeError, ValueError):
            next_ts = None

        if last_done == today_str:
            if next_ts is not None:
                nr = datetime.fromtimestamp(next_ts, tz=tz)
                if nr.date() > now.date():
                    return
            tomorrow_d = (now + timedelta(days=1)).date()
            save_data(KEY_NEXT_RUN, _random_epoch_for_date(tomorrow_d, tz, time_range))
            return

        if next_ts is None:
            nxt = _pick_next_run_epoch(now, tz, time_range)
            save_data(KEY_NEXT_RUN, nxt)
            logger.debug("【RE0 签到】已安排下次执行时间戳 %s", nxt)
            next_ts = nxt

        if now.timestamp() < next_ts:
            return

        ok, _detail = run_once()
        if ok:
            save_data(KEY_LAST_DONE, today_str)
            tomorrow_d = (now + timedelta(days=1)).date()
            save_data(
                KEY_NEXT_RUN,
                _random_epoch_for_date(tomorrow_d, tz, time_range),
            )
        else:
            save_data(KEY_NEXT_RUN, None)

    return tick


__all__ = ["KEY_LAST_DONE", "KEY_NEXT_RUN", "make_scheduler_tick"]
