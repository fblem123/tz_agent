"""
共享异步 HTTP 客户端连接池与带容量上限的 TTL 缓存
"""
import asyncio
import json
import os
import time
from collections import OrderedDict
from functools import wraps
from typing import Any, Optional

import aiohttp
from redis.asyncio import Redis
from redis.exceptions import RedisError

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

_session: Optional[aiohttp.ClientSession] = None
_inflight = {}
_cache_url = os.getenv("CACHE_REDIS_URL")
_shared_cache = Redis.from_url(_cache_url, socket_connect_timeout=0.2, socket_timeout=0.2) if _cache_url else None


def coalesce_requests(fetch):
    """Share one upstream lookup between callers with the same arguments."""
    @wraps(fetch)
    async def wrapped(*args, **kwargs):
        key = (fetch, args, tuple(sorted(kwargs.items())))
        task = _inflight.get(key)
        if task is None:
            task = asyncio.create_task(fetch(*args, **kwargs))
            _inflight[key] = task

            def finished(completed):
                _inflight.pop(key, None)
                if not completed.cancelled():
                    completed.exception()

            task.add_done_callback(finished)
        return await asyncio.shield(task)

    return wrapped


class TTLCache:
    """轻量级内存 TTL + LRU 容量上限缓存"""

    def __init__(self, default_ttl: float = 5.0, max_size: int = 1024):
        self.default_ttl = default_ttl
        self.max_size = max_size
        self._store: "OrderedDict[str, tuple[Any, float]]" = OrderedDict()

    def get(self, key: str) -> Optional[Any]:
        item = self._store.get(key)
        if item is None:
            return None
        value, expire_at = item
        if time.monotonic() >= expire_at:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return value

    def set(self, key: str, value: Any, ttl: Optional[float] = None) -> None:
        ttl_sec = self.default_ttl if ttl is None else ttl
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = (value, time.monotonic() + ttl_sec)
        if len(self._store) > self.max_size:
            self._prune()

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [k for k, (_, exp) in self._store.items() if now >= exp]
        for k in expired:
            self._store.pop(k, None)
        while len(self._store) > self.max_size:
            self._store.popitem(last=False)


async def read_market_cache(cache: TTLCache, key: str):
    local = cache.get(key)
    if local is not None or _shared_cache is None:
        return local
    try:
        raw = await _shared_cache.get(f"tzagent:market:v1:{key}")
        if raw:
            expires, value = json.loads(raw)
            remaining = expires - time.time()
            if remaining > 0:
                cache.set(key, value, ttl=remaining)
                return value
    except (RedisError, ValueError, TypeError):
        pass
    return None


async def write_market_cache(cache: TTLCache, key: str, value) -> None:
    ttl = cache.default_ttl
    cache.set(key, value)
    if _shared_cache is not None:
        try:
            payload = json.dumps((time.time() + ttl, value))
            await _shared_cache.set(f"tzagent:market:v1:{key}", payload, px=int(ttl * 1000))
        except RedisError:
            pass


async def init_http_client() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        verify_ssl = os.getenv("VERIFY_SSL", "true").lower() not in ("0", "false", "no")
        connector = aiohttp.TCPConnector(
            limit=60,
            limit_per_host=20,
            ttl_dns_cache=300,
            ssl=None if verify_ssl else False,
        )
        timeout = aiohttp.ClientTimeout(total=12, connect=5)
        _session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers=_DEFAULT_HEADERS,
            trust_env=True,
            raise_for_status=True,
        )
    return _session


async def get_http_session() -> aiohttp.ClientSession:
    if _session is None or _session.closed:
        return await init_http_client()
    return _session


async def close_http_client(close_cache: bool = True) -> None:
    global _session
    tasks = tuple(_inflight.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    if _session is not None and not _session.closed:
        await _session.close()
    _session = None
    if close_cache and _shared_cache is not None:
        await _shared_cache.aclose()
