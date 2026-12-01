import asyncio
import logging
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from redis import Redis

from market_service.celery_app import app
from services.quote_dates import trading_day

logger = logging.getLogger(__name__)

_redis = Redis.from_url(
    os.getenv("MARKET_COORDINATION_REDIS_URL", os.getenv("MARKET_REDIS_URL", os.getenv("CACHE_REDIS_URL", "redis://localhost:6379/0"))),
    decode_responses=True,
    socket_connect_timeout=1,
    socket_timeout=2,
)


def _has_active_failure_pause(kind: str, code: str) -> bool:
    return _redis.exists(f"tzagent:market:failure-pause:v1:{kind}:{code}") > 0


def _update_failure_state(kind: str, code: str, succeeded: bool) -> None:
    key = f"tzagent:market:failures:v1:{kind}:{code}"
    if succeeded:
        _redis.delete(key, f"tzagent:market:failure-pause:v1:{kind}:{code}")
        return
    failures = _redis.incr(key)
    _redis.expire(key, 3600)
    if failures >= 3:
        _redis.set(f"tzagent:market:failure-pause:v1:{kind}:{code}", "1", ex=900)


async def _fetch(kind: str, codes: list[str], nav_date: str | None = None) -> None:
    from services.http_client import close_http_client, init_http_client
    from market_service.main import persist, standardize
    from services.codes import normalize_fund_code, normalize_stock_code
    from services.fund import fetch_fund_history
    from services.market import _fetch_stocks_legacy

    started = datetime.now(ZoneInfo("UTC")).isoformat()
    await init_http_client()
    try:
        if kind == "stock":
            try:
                raw_quotes = await _fetch_stocks_legacy(codes)
            except Exception:
                logger.exception("Stock quote batch failed for %d assets", len(codes))
                for code in codes:
                    _update_failure_state("stock", normalize_stock_code(code), False)
                return
            for code in codes:
                normalized = normalize_stock_code(code)
                raw = raw_quotes.get(normalized) or raw_quotes.get(code)
                quote = standardize("stock", normalized, raw) if raw else None
                if quote:
                    quote["request_started_at"] = started
                    await persist("stock", quote)
                _update_failure_state("stock", normalized, quote is not None)
        else:
            for code in codes:
                normalized = normalize_fund_code(code)
                try:
                    raw = None
                    history = await fetch_fund_history(normalized, 3, end_date=nav_date)
                    for i, selected in enumerate(history):
                        if nav_date and selected.get("date") != nav_date:
                            continue
                        previous = history[i + 1] if i + 1 < len(history) else {}
                        raw = {
                            "code": normalized, "nav": selected.get("nav_decimal", selected.get("nav")), "nav_date": selected.get("date"),
                            "previous_nav": previous.get("nav_decimal", previous.get("nav")), "previous_nav_date": previous.get("date"),
                            "est_change_pct": selected.get("change_pct"), "source": "eastmoney", "data_type": "official_nav",
                        }
                        break
                    quote = standardize("fund", normalized, raw) if raw else None
                    if quote:
                        quote["request_started_at"] = started
                        await persist("fund", quote)
                    _update_failure_state("fund", normalized, quote is not None)
                except Exception:
                    logger.exception("Fund NAV collection failed for %s", normalized)
                    _update_failure_state("fund", normalized, False)
    finally:
        await close_http_client()


def _run_with_lock(lock_name: str, operation):
    lock = _redis.lock(
        f"tzagent:market:collection-lock:v1:{lock_name}",
        timeout=int(os.getenv("MARKET_COLLECTION_LOCK_SECONDS", "21600")),
        blocking=False,
    )
    if not lock.acquire():
        return {"status": "already_running"}
    try:
        return operation()
    finally:
        try:
            lock.release()
        except Exception:
            pass


def _run_refresh_with_asset_locks(kind: str, codes: list[str], nav_date: str | None):
    asset_type = "stock" if kind == "quotes" else "fund"
    acquired = []
    eligible = []
    try:
        for code in sorted(set(codes)):
            key = f"tzagent:market:collect:v2:{kind}:{code}:{nav_date or 'latest'}"
            lock = _redis.lock(key, timeout=int(os.getenv("MARKET_COLLECTION_LOCK_SECONDS", "21600")), blocking=False)
            if _has_active_failure_pause(asset_type, code) or not lock.acquire():
                continue
            acquired.append(lock)
            interval = int(float(os.getenv("MARKET_STOCK_REFRESH_SECONDS", "60"))) if asset_type == "stock" else 60
            if _redis.set(key + ":cooldown", 1, nx=True, ex=max(1, interval)):
                eligible.append(code)
        if not eligible:
            return {"status": "already_running_or_paused", "count": 0}
        asyncio.run(_fetch(asset_type, eligible, nav_date))
        return {"status": "complete", "count": len(eligible)}
    finally:
        for lock in acquired:
            try:
                lock.release()
            except Exception:
                pass


def _collect(kind: str, asset_type: str, nav_date: str | None = None):
    scopes = ("portfolio", "watchlist")
    codes = set()
    for scope in scopes:
        codes.update(_redis.smembers(f"tzagent:market:universe:v1:{scope}:{asset_type}"))
    codes = sorted(codes)
    if not codes:
        return {"status": "empty", "count": 0}
    return _run_refresh_with_asset_locks(kind, codes, nav_date)


@app.task(
    bind=True,
    name="market_service.tasks.refresh",
    autoretry_for=(ConnectionError, TimeoutError),
    retry_backoff=True,
    retry_backoff_max=120,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
)
def refresh(self, kind: str, codes: list[str], nav_date: str | None = None):
    if kind not in ("quotes", "fund_navs"):
        raise ValueError("unsupported refresh kind")
    codes = sorted({code for code in codes if code})
    if not codes:
        return {"status": "empty", "count": 0}
    return _run_refresh_with_asset_locks(kind, codes, nav_date)


@app.task(name="market_service.tasks.collect_stock_universe", acks_late=True)
def collect_stock_universe():
    local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
    minute_of_day = local_now.hour * 60 + local_now.minute
    in_session = trading_day(local_now.date()) is True and (
        570 <= minute_of_day < 690 or 780 <= minute_of_day < 900
    )
    if not in_session:
        return {"status": "outside_session"}
    return _run_with_lock("scheduled:stocks", lambda: _collect("quotes", "stock"))


@app.task(name="market_service.tasks.collect_fund_nav_universe", acks_late=True)
def collect_fund_nav_universe():
    return _run_with_lock("scheduled:fund-navs", lambda: _collect("fund_navs", "fund"))


@app.task(name="market_service.tasks.keepalive", acks_late=True)
def keepalive():
    return {"status": "ok", "at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}
