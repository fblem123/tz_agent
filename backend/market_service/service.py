"""Refresh normalized snapshots and report freshness separately from supplier timestamps."""
import asyncio
import hashlib
from datetime import datetime, timezone

from market_service.contract import Operation, Query, QueryResult, Quotes, SearchQueries, Snapshot
from market_service.providers import SOURCES, collect

# (fresh seconds, maximum fallback age seconds)
AGES = {
    Operation.STOCKS: (5, 96 * 3600),
    Operation.FUNDS: (15, 96 * 3600),
    Operation.INDICES: (5, 120),
    Operation.KLINE: (60, 24 * 3600),
    Operation.FUND_HISTORY: (120, 24 * 3600),
    Operation.FUND_FLOW: (120, 24 * 3600),
    Operation.SCREEN: (15, 300),
}


class MarketService:
    def __init__(self, storage, collector=collect):
        self.storage = storage
        self.collector = collector
        self.locks = {operation: asyncio.Lock() for operation in AGES}

    async def query(self, query: Query) -> QueryResult:
        operation = query.operation
        if operation in SearchQueries:
            value = await self.collector(query)
            records = {key: Snapshot(source=SOURCES[operation], fetched_at=datetime.now(timezone.utc), value=rows)
                       for key, rows in value.items()}
            return QueryResult(records=records, stale=[], missing=[] if records else ["result"])

        fresh, maximum = AGES[operation]
        names = (dict.fromkeys(query.keys) if operation in Quotes else {"result": None})
        namespace = hashlib.sha256(query.model_dump_json().encode()).hexdigest()
        keys = {name: f"{operation}:{name if operation in Quotes else namespace}" for name in names}
        async with self.locks[operation]:
            cached = await self.storage.read(list(keys.values()))
            now = datetime.now(timezone.utc)
            refresh = [name for name, key in keys.items()
                       if key not in cached or (now - cached[key].fetched_at).total_seconds() >= fresh]
            if refresh:
                request = query.model_copy(update={"keys": refresh}) if operation in Quotes else query
                values = await self.collector(request)
                fetched_at = datetime.now(timezone.utc)
                updated = {keys[name]: Snapshot(source=SOURCES[operation], fetched_at=fetched_at, value=value)
                           for name, value in values.items() if name in keys}
                await self.storage.write(updated, fresh)
                cached.update(updated)

        records, stale, missing = {}, [], []
        now = datetime.now(timezone.utc)
        for name, key in keys.items():
            record = cached.get(key)
            age = (now - record.fetched_at).total_seconds() if record else maximum + 1
            if age > maximum:
                missing.append(name)
            else:
                records[name] = record
                if age >= fresh:
                    stale.append(name)
        return QueryResult(records=records, stale=stale, missing=missing)
