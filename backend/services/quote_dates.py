from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo("Asia/Shanghai")
# Mainland equity session calendar. Source: SSE annual closure notice
# https://www.sse.com.cn/disclosure/dealinstruc/closed/
CLOSURES_2026 = ((101, 103), (215, 223), (404, 406), (501, 505),
                 (619, 621), (925, 927), (1001, 1007))


def trading_day(day):
    if day.weekday() >= 5:
        return False
    if day.year != 2026:
        return None
    month_day = day.month * 100 + day.day
    return not any(start <= month_day <= end for start, end in CLOSURES_2026)


def calendar_name(day):
    return 'CN_equity_SSE_2026' if day.year == 2026 else 'not_configured'


def stock_status(payload, now=None):
    if payload.get('price') is None:
        return 'missing'
    try:
        observed = datetime.fromisoformat(payload['quote_time'])
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=SHANGHAI)
        observed = observed.astimezone(SHANGHAI)
    except (KeyError, TypeError, ValueError):
        return 'unverified'
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    if observed.date().isoformat() != payload.get('trading_date') or observed > now + timedelta(seconds=60):
        return 'unverified'
    day = now.date()
    if calendar_name(day) == 'not_configured':
        return 'unverified'
    if now.time() < time(9, 30):
        day -= timedelta(days=1)
    while trading_day(day) is False:
        day -= timedelta(days=1)
    if trading_day(day) is None:
        return 'unverified'
    if observed.date() < day:
        return 'expired'
    if observed.date() != day:
        return 'unverified'
    # Freeze the clock at session breaks and the close, including long holidays.
    cutoff = now
    if day < now.date() or now.time() >= time(15):
        cutoff = datetime.combine(day, time(15), SHANGHAI)
    elif time(11, 30) <= now.time() < time(13):
        cutoff = datetime.combine(day, time(11, 30), SHANGHAI)
    return 'expired' if cutoff - observed > timedelta(minutes=5) else 'recent'
