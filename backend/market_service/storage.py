"""Market-only PostgreSQL snapshots and best-effort Redis read-through cache."""
from datetime import datetime
import logging

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from market_service.contract import Snapshot

logger = logging.getLogger(__name__)
metadata = MetaData()
snapshots = Table(
    "market_snapshots_v1", metadata,
    Column("key", String(128), primary_key=True),
    Column("source", String(64), nullable=False),
    Column("fetched_at", DateTime(timezone=True), nullable=False, index=True),
    Column("value", JSON, nullable=False),
)


class Storage:
    def __init__(self, database_url: str, redis_url: str):
        self.engine = create_async_engine(database_url, pool_pre_ping=True, hide_parameters=True)
        if self.engine.dialect.name != "postgresql":
            raise ValueError("MARKET_DATABASE_URL must target PostgreSQL")
        self.redis = Redis.from_url(redis_url, socket_timeout=1, socket_connect_timeout=1)

    async def start(self):
        async with self.engine.begin() as db:
            await db.execute(text("SELECT pg_advisory_xact_lock(842613945)"))
            await db.run_sync(metadata.create_all)

    async def close(self):
        try:
            await self.redis.aclose()
        finally:
            await self.engine.dispose()

    async def ready(self):
        async with self.engine.connect() as db:
            await db.execute(select(snapshots.c.key).limit(1))

    async def read(self, keys: list[str]) -> dict[str, Snapshot]:
        result = {}
        try:
            for key, raw in zip(keys, await self.redis.mget([f"tz:market:v1:{key}" for key in keys])):
                if raw:
                    try:
                        result[key] = Snapshot.model_validate_json(raw)
                    except ValidationError:
                        continue
        except RedisError:
            logger.warning("market cache read unavailable")
        misses = [key for key in keys if key not in result]
        if misses:
            async with self.engine.connect() as db:
                rows = (await db.execute(select(snapshots).where(snapshots.c.key.in_(misses)))).mappings()
                result.update({row["key"]: Snapshot.model_validate(dict(row)) for row in rows})
        return result

    async def write(self, records: dict[str, Snapshot], ttl: int):
        if not records:
            return
        statement = insert(snapshots).values([{"key": key, **record.model_dump()} for key, record in records.items()])
        statement = statement.on_conflict_do_update(
            index_elements=[snapshots.c.key],
            set_={name: getattr(statement.excluded, name) for name in ("source", "fetched_at", "value")},
            where=snapshots.c.fetched_at <= statement.excluded.fetched_at,
        ).returning(snapshots.c.key)
        async with self.engine.begin() as db:
            saved = (await db.execute(statement)).scalars().all()
        try:
            async with self.redis.pipeline(transaction=False) as pipe:
                for key in saved:
                    pipe.set(f"tz:market:v1:{key}", records[key].model_dump_json(), ex=ttl)
                await pipe.execute()
        except RedisError:
            logger.warning("market cache write unavailable")

    async def expire(self, before: datetime):
        async with self.engine.begin() as db:
            await db.execute(delete(snapshots).where(snapshots.c.fetched_at < before))
