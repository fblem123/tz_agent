"""Standalone market data collector and query API.

This service only handles public market data. It never opens the transaction
ledger or reads user portfolios.
"""
import copy
import asyncio
import hmac
import json
import os
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, Integer, JSON, MetaData, String, Table, create_engine, inspect, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL
from redis.asyncio import Redis
from redis.exceptions import RedisError
from kombu.exceptions import OperationalError as BrokerError

from services.quote_dates import SHANGHAI, calendar_name, stock_status
from services.codes import normalize_fund_code, normalize_stock_code
from redis import Redis as SyncRedis
from services.http_client import close_http_client

_clock_lock = threading.Lock()
_last_collected_at_us = 0


def _utc_now_iso() -> str:
    global _last_collected_at_us
    now_us = int(datetime.now(timezone.utc).timestamp() * 1_000_000)
    with _clock_lock:
        if now_us <= _last_collected_at_us:
            now_us = _last_collected_at_us + 1
        _last_collected_at_us = now_us
    return datetime.fromtimestamp(now_us / 1_000_000, tz=timezone.utc).isoformat()


MARKET_SCHEMA = os.getenv("MARKET_DATABASE_SCHEMA", "market")
if os.getenv("TZAGENT_POSTGRES_HOST"):
    with open(os.environ["TZAGENT_MARKET_POSTGRES_PASSWORD_FILE"], encoding="utf-8") as secret:
        password = secret.read().rstrip("\r\n")
    if not password:
        raise RuntimeError("PostgreSQL password file is empty")
    DATABASE_URL = URL.create(
        "postgresql+psycopg", username="tzagent_market", password=password,
        host=os.environ["TZAGENT_POSTGRES_HOST"], database="tzagent",
    )
elif os.getenv("MARKET_DATABASE_URL"):
    DATABASE_URL = os.environ["MARKET_DATABASE_URL"]
else:
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./market.db")
engine = create_engine(DATABASE_URL, pool_pre_ping=True)
redis = Redis.from_url(os.getenv("MARKET_REDIS_URL", os.getenv("CACHE_REDIS_URL", "redis://localhost:6379/0")),
                       socket_connect_timeout=0.3, socket_timeout=0.3)
redis_sync = SyncRedis.from_url(
    os.getenv("MARKET_COORDINATION_REDIS_URL", os.getenv("MARKET_REDIS_URL", os.getenv("CACHE_REDIS_URL", "redis://localhost:6379/0"))),
    decode_responses=True, socket_connect_timeout=1, socket_timeout=2,
)
metadata = MetaData(schema=MARKET_SCHEMA if engine.dialect.name == "postgresql" else None)
market_records = Table(
    "market_records", metadata,
    Column("asset_type", String(12), primary_key=True),
    Column("code", String(16), primary_key=True),
    Column("data_type", String(24), primary_key=True),
    Column("observation_date", String(10), primary_key=True),
    Column("payload", JSON, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
quote_history = Table(
    "market_quote_history", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("asset_type", String(12), nullable=False, index=True),
    Column("code", String(16), nullable=False, index=True),
    Column("payload", JSON, nullable=False),
    Column("collected_at", DateTime(timezone=True), nullable=False, index=True),
)
record_revisions = Table(
    "market_record_revisions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("asset_type", String(12), nullable=False, index=True),
    Column("code", String(16), nullable=False, index=True),
    Column("data_type", String(24), nullable=False, index=True),
    Column("previous_payload", JSON, nullable=False),
    Column("current_payload", JSON, nullable=False),
    Column("reason", String(32), nullable=False),
    Column("source", String(128), nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False, index=True),
)

class QuotesBatchRequest(BaseModel):
    codes: list[str] = Field(max_length=500)
    universe_codes: list[str] | None = None
    scope: str | None = None


class FundNavsBatchRequest(BaseModel):
    codes: list[str] = Field(max_length=500)
    universe_codes: list[str] | None = None
    nav_date: str | None = None
    scope: str | None = None


class RefreshRequest(BaseModel):
    kind: str
    codes: list[str] = Field(min_length=1, max_length=500)
    nav_date: str | None = None


def require_internal_token(authorization: str | None) -> None:
    token_file = os.getenv("MARKET_INTERNAL_TOKEN_FILE")
    if token_file:
        try:
            with open(token_file, encoding="utf-8") as secret:
                expected = secret.read().rstrip("\r\n")
        except OSError:
            expected = ""
    else:
        expected = os.getenv("MARKET_INTERNAL_TOKEN", "")
    supplied = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(401, "内部接口认证失败")


async def persist(asset_type: str, quote: dict) -> None:
    code = quote.get("code")
    if not code:
        return
    data_type = quote.get("data_type", "realtime_quote")
    observation_date = quote.get("nav_date") if data_type == "official_nav" else "latest"
    observation_date = observation_date or "undated"
    with engine.begin() as connection:
        # Serialize the first insert as well as updates to an existing snapshot.
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                               {"key": f"{asset_type}:{code}:{data_type}"})
        now = datetime.now(timezone.utc)
        previous = connection.execute(select(market_records.c.payload).where(
            market_records.c.asset_type == asset_type, market_records.c.code == code,
            market_records.c.data_type == data_type,
            market_records.c.observation_date == observation_date,
        )).scalar_one_or_none()
        if previous and not supplier_compatible(asset_type, previous, quote):
            raise ValueError(f"supplier mapping mismatch for {asset_type} {code}")
        prev_order = _record_order(asset_type, previous) if previous else None
        curr_order = _record_order(asset_type, quote)
        if previous and curr_order < prev_order:
            return
        quote = dict(quote)
        quote["record_id"] = str(uuid.uuid4())
        previous_values = copy.deepcopy(previous or {})
        current_values = copy.deepcopy(quote)
        for values in (previous_values, current_values):
            values.pop("updated_at", None)
            values.pop("collected_at", None)
            values.pop("record_id", None)
            values.pop("request_started_at", None)
            if isinstance(values.get("canonical"), dict):
                values["canonical"].get("dates", {}).pop("collected_at", None)
        if previous and previous_values == current_values:
            if quote.get("request_started_at"):
                previous["request_started_at"] = quote["request_started_at"]
                connection.execute(market_records.update().where(
                    market_records.c.asset_type == asset_type, market_records.c.code == code,
                    market_records.c.data_type == data_type, market_records.c.observation_date == observation_date,
                ).values(payload=previous))
            return
        if previous and curr_order == prev_order:
            return
        insert = pg_insert if engine.dialect.name == "postgresql" else sqlite_insert
        statement = insert(market_records).values(
            asset_type=asset_type, code=code, data_type=data_type,
            observation_date=observation_date,
            payload=quote, updated_at=now
        )
        connection.execute(statement.on_conflict_do_update(
            index_elements=["asset_type", "code", "data_type", "observation_date"],
            set_={"payload": quote, "updated_at": now},
        ))
        connection.execute(quote_history.insert().values(
            asset_type=asset_type, code=code, payload=quote, collected_at=now
        ))
        if previous:
            reason = "provider_revision" if asset_type == "fund" and data_type == "official_nav" else "quote_update"
            connection.execute(record_revisions.insert().values(
                asset_type=asset_type,
                code=code,
                data_type=data_type,
                previous_payload=previous,
                current_payload=quote,
                reason=reason,
                source=str(quote.get("source") or "unknown"),
                recorded_at=now,
            ))


def standardize(asset_type: str, code: str, payload: dict) -> dict | None:
    normalizer = normalize_stock_code if asset_type == "stock" else normalize_fund_code
    normalized = normalizer(code)
    if not normalized or not isinstance(payload, dict):
        return None
    if normalizer(payload.get("code", "")) != normalized:
        return None
    fund_data_type = payload.get("data_type", "official_nav") if asset_type == "fund" else None
    required = ("price", "prev_close") if asset_type == "stock" else (
        ("est_nav",) if fund_data_type == "intraday_estimate" else ("nav",)
    )
    result = dict(payload)
    decimal_values = {}
    for field in required:
        try:
            value = Decimal(str(result.get(field + "_decimal", result[field])))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            return None
        if not value.is_finite() or value < 0:
            return None
        decimal_values[field] = format(value, "f")
    result["code"] = normalized
    collected_at = _utc_now_iso()
    source = result.get("source")
    if not source:
        return None
    missing_fields = []
    integrity = {"complete": True, "missing_fields": missing_fields}
    if asset_type == "stock":
        market = normalized[:2]
        quote_time = result.get("quote_time")
        trading_date = result.get("trading_date")
        currency = result.get("currency")
        price_basis = result.get("price_basis")
        if result.get("market", market) != market:
            return None
        if quote_time and not _valid_datetime(quote_time):
            quote_time = None
        if trading_date and not _valid_date(trading_date):
            trading_date = None
        if quote_time:
            observed = datetime.fromisoformat(quote_time)
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=SHANGHAI)
            if observed > datetime.now(timezone.utc) + timedelta(minutes=1):
                return None
            if trading_date and trading_date != observed.astimezone(SHANGHAI).date().isoformat():
                return None
        if currency != "CNY" or price_basis not in ("raw", "adjusted"):
            return None
        if not quote_time:
            missing_fields.append("quote_time")
        if not trading_date:
            missing_fields.append("trading_date")
        result.update({
            "asset_type": "stock",
            "market": market,
            "currency": currency,
            "price_basis": price_basis,
            "quote_time": quote_time,
            "trading_date": trading_date,
            "collected_at": collected_at,
            "source": source,
            "canonical": {
                "asset": {"market": market, "code": normalized[2:], "type": "stock"},
                "quote": {"price": decimal_values["price"], "prev_close": decimal_values["prev_close"],
                          "currency": currency, "price_basis": price_basis},
                "dates": {"quote_time": quote_time, "trading_date": trading_date,
                          "collected_at": collected_at},
                "source": source,
            },
        })
        result["data_type"] = "realtime_quote"
        result["canonical"]["quote"]["data_type"] = "realtime_quote"
        integrity["calendar"] = "not_configured"
        integrity["freshness"] = "unverified"
    else:
        if result.get("currency", "CNY") != "CNY":
            return None
        fund_type = result.get("data_type", "official_nav")
        is_estimate = fund_type == "intraday_estimate"
        if fund_type not in ("official_nav", "intraday_estimate"):
            return None
        nav_date = result.get("nav_date") if not is_estimate else None
        previous_nav = result.get("previous_nav")
        previous_nav_date = result.get("previous_nav_date")
        if nav_date and not _valid_date(nav_date):
            nav_date = None
        if previous_nav_date and not _valid_date(previous_nav_date):
            previous_nav_date = None
        if not is_estimate and (not nav_date or nav_date > datetime.now(SHANGHAI).date().isoformat()):
            return None
        if previous_nav_date and nav_date and previous_nav_date >= nav_date:
            previous_nav = result["previous_nav"] = previous_nav_date = None
        if is_estimate and (not result.get("estimate_time") or not _valid_datetime(result["estimate_time"])):
            result["estimate_time"] = None
            missing_fields.append("estimate_time")
        if previous_nav is None:
            missing_fields.append("previous_nav")
        if not previous_nav_date:
            missing_fields.append("previous_nav_date")
        if previous_nav is not None:
            try:
                value = Decimal(str(previous_nav))
                if not value.is_finite() or value < 0:
                    return None
                result["previous_nav"] = format(value, "f")
            except (InvalidOperation, TypeError, ValueError):
                return None
        fund_type = result.get("data_type", "official_nav")
        if fund_type not in ("official_nav", "intraday_estimate"):
            return None
        result.update({
            "fund_code": normalized,
            "unit_nav": decimal_values.get("nav"),
            "est_nav": decimal_values.get("est_nav") if is_estimate else None,
            "nav_date": nav_date,
            "previous_nav_date": previous_nav_date,
            "collected_at": collected_at,
            "source": source,
            "data_type": fund_type,
            "canonical": {
                "asset": {"market": "fund", "code": normalized, "type": "fund"},
                "nav": {"unit_nav": decimal_values.get("nav"),
                        "previous_nav": result.get("previous_nav"),
                        "est_nav": decimal_values.get("est_nav") if is_estimate else None,
                        "currency": "CNY", "data_type": fund_type},
                "dates": {"nav_date": nav_date,
                          "previous_nav_date": previous_nav_date,
                          "estimate_time": result.get("estimate_time"),
                          "collected_at": collected_at},
                "source": source,
            },
        })
        integrity["calendar"] = "not_configured"
        integrity["freshness"] = "unverified"
    integrity["complete"] = not missing_fields
    result["integrity"] = integrity
    result["updated_at"] = collected_at
    result["quote_status"] = "fresh"
    return result


def _valid_date(value: str) -> bool:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat() == value
    except (TypeError, ValueError):
        return False


def _valid_datetime(value: str) -> bool:
    try:
        return len(value) > 10 and datetime.fromisoformat(value) is not None
    except (TypeError, ValueError):
        return False


def mark_stale(payload: dict) -> dict:
    result = dict(payload)
    result["quote_status"] = "stale"
    return result


def missing_quote(code: str) -> dict:
    return {
        "code": code, "quote_status": "missing", "source": None,
        "updated_at": None, "collected_at": None,
        "integrity": {"complete": False, "missing_fields": ["quote"]},
    }


async def stored(asset_type: str, code: str, nav_date: str | None = None):
    data_type = "official_nav" if asset_type == "fund" else "realtime_quote"
    statement = select(market_records).where(
        market_records.c.asset_type == asset_type, market_records.c.code == code,
        market_records.c.data_type == data_type,
    )
    if nav_date:
        statement = statement.where(market_records.c.observation_date == nav_date)
    elif asset_type == "fund":
        statement = statement.where(market_records.c.observation_date != "undated")
    statement = statement.order_by(market_records.c.observation_date.desc()).limit(1)
    # Only immutable record IDs address the cache. PostgreSQL chooses the current
    # version, including after backfills, revisions, or cache eviction.
    with engine.connect() as connection:
        record_id = connection.scalar(statement.with_only_columns(market_records.c.payload["record_id"].as_string()))
    if record_id:
        try:
            raw = await redis.get(f"tzagent:market:record:{record_id}")
            if raw:
                return json.loads(raw)
        except (RedisError, ValueError):
            pass
    with engine.connect() as connection:
        payload = connection.scalar(statement.with_only_columns(market_records.c.payload))
        if payload is None and nav_date:
            payload = connection.scalar(select(quote_history.c.payload).where(
                quote_history.c.asset_type == asset_type, quote_history.c.code == code,
                quote_history.c.payload["data_type"].as_string() == data_type,
                quote_history.c.payload["nav_date"].as_string() == nav_date,
            ).order_by(quote_history.c.id.desc()).limit(1))
    if payload is None:
        return None
    payload.setdefault("record_id", _market_record_id(asset_type, code, data_type, payload))
    try:
        await redis.set(f"tzagent:market:record:{payload['record_id']}", json.dumps(payload), ex=300)
    except RedisError:
        pass
    return payload


def _market_record_id(asset_type: str, code: str, data_type: str, payload: dict) -> str:
    observation_date = payload.get("nav_date") if data_type == "official_nav" else payload.get("trading_date")
    revision = payload.get("collected_at") or payload.get("updated_at") or "legacy"
    return f"{asset_type}:{code}:{data_type}:{observation_date or 'latest'}:{revision}"


@asynccontextmanager
async def lifespan(app: FastAPI):
    _migrate_market_records()
    metadata.create_all(engine)
    try:
        yield
    finally:
        await close_http_client()
        await redis.aclose()
        redis_sync.close()
        engine.dispose()


def _migrate_market_records() -> None:
    schema = MARKET_SCHEMA if engine.dialect.name == "postgresql" else None
    inspector = inspect(engine)
    if "market_records" not in inspector.get_table_names(schema=schema):
        return
    if "observation_date" in {column["name"] for column in inspector.get_columns("market_records", schema=schema)}:
        return
    legacy_name = "market_records_legacy_v1"
    if legacy_name in inspector.get_table_names(schema=schema):
        raise RuntimeError("旧行情表迁移残留，请先检查 market_records_legacy_v1")
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        qualified = f'"{schema}"."market_records"' if schema else '"market_records"'
        connection.execute(text(f'ALTER TABLE {qualified} RENAME TO {legacy_name}'))
        if engine.dialect.name == "postgresql":
            connection.execute(text(
                f'ALTER TABLE "{schema}".{legacy_name} RENAME CONSTRAINT market_records_pkey TO {legacy_name}_pkey'
            ))
        metadata.create_all(connection)
        legacy = Table(legacy_name, MetaData(), schema=schema, autoload_with=connection)
        for row in connection.execute(select(legacy)).mappings():
            payload = row["payload"]
            data_type = row["data_type"]
            observation_date = payload.get("nav_date") if data_type == "official_nav" else "latest"
            statement = (pg_insert if engine.dialect.name == "postgresql" else sqlite_insert)(market_records).values(
                asset_type=row["asset_type"], code=row["code"], data_type=data_type,
                observation_date=observation_date or "undated", payload=payload,
                updated_at=row.get("updated_at") or datetime.now(timezone.utc),
            )
            connection.execute(statement.on_conflict_do_nothing(
                index_elements=["asset_type", "code", "data_type", "observation_date"]
            ))
        qualified_legacy = f'"{schema}"."{legacy_name}"' if schema else f'"{legacy_name}"'
        connection.execute(text(f'DROP TABLE {qualified_legacy}'))


def supplier_compatible(asset_type: str, previous: dict, current: dict) -> bool:
    old = previous.get("canonical", {})
    new = current.get("canonical", {})
    if old.get("asset") != new.get("asset"):
        return False
    old_quote = old.get("quote", {}) if asset_type == "stock" else old.get("nav", {})
    new_quote = new.get("quote", {}) if asset_type == "stock" else new.get("nav", {})
    if old_quote.get("currency") != new_quote.get("currency"):
        return False
    if asset_type == "stock" and old_quote.get("price_basis") != new_quote.get("price_basis"):
        return False
    return True


def _record_order(asset_type: str, payload: dict):
    def instant(field):
        raw = payload.get(field)
        if not raw:
            return float("-inf")
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return parsed.timestamp()

    revision = instant("request_started_at" if payload.get("request_started_at") else "collected_at")
    if asset_type == "stock":
        return payload.get("trading_date") or "", instant("quote_time"), revision
    if payload.get("data_type") == "intraday_estimate":
        return instant("estimate_time"), revision
    return payload.get("nav_date") or "", revision


def record_is_newer(asset_type: str, previous: dict, current: dict) -> bool:
    return _record_order(asset_type, current) >= _record_order(asset_type, previous)


app = FastAPI(title="TZAgent Market Data Service", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health():
    return {"status": "ok", "service": "market"}


def enqueue_refresh(kind: str, codes: list[str], nav_date: str | None = None) -> str | None:
    codes = sorted(set(codes))
    if not codes:
        return None
    from market_service.tasks import refresh

    accepted = []
    existing_id = None
    task_id = str(uuid.uuid4())
    for code in codes:
        key = f"tzagent:market:refresh-dedupe:v1:{kind}:{code}:{nav_date or 'latest'}"
        if redis_sync.set(key, task_id, nx=True, ex=60):
            accepted.append(code)
        else:
            existing_id = redis_sync.get(key) or existing_id
    if accepted:
        try:
            refresh.apply_async(args=(kind, accepted, nav_date), task_id=task_id, retry=False)
        except (BrokerError, RedisError, OSError):
            for code in accepted:
                key = f"tzagent:market:refresh-dedupe:v1:{kind}:{code}:{nav_date or 'latest'}"
                redis_sync.eval("if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) end", 1, key, task_id)
            raise
        return task_id
    return existing_id


async def submit_refresh(kind, codes, nav_date=None):
    if not codes:
        return None
    try:
        return await asyncio.to_thread(enqueue_refresh, kind, codes, nav_date)
    except (BrokerError, RedisError, OSError):
        return None


def sync_universe(scope, asset_type, codes):
    scope_key = f"tzagent:market:universe:v1:{scope}:{asset_type}"
    try:
        with redis_sync.pipeline() as pipeline:
            pipeline.delete(scope_key)
            if codes:
                pipeline.sadd(scope_key, *codes)
            pipeline.execute()
    except RedisError:
        # The next portfolio/watchlist read resends the complete collection scope.
        pass


@app.post("/internal/v1/quotes/batch")
async def quotes_batch(body: QuotesBatchRequest, authorization: str | None = Header(default=None)):
    require_internal_token(authorization)
    if body.scope not in (None, "portfolio", "watchlist"):
        raise HTTPException(422, "scope 必须是 portfolio 或 watchlist")
    normalized_codes = sorted({normalize_stock_code(code) for code in (body.codes if body.universe_codes is None else body.universe_codes)} - {""})
    if body.scope:
        await asyncio.to_thread(sync_universe, body.scope, "stock", normalized_codes)
    result = {}
    refresh_codes = []
    for code in body.codes:
        normalized = normalize_stock_code(code)
        if not normalized:
            result[code] = {"status": "invalid", "quote": missing_quote(code)}
            continue
        cached = await stored("stock", normalized)
        status = stock_status(cached) if cached else "missing"
        if cached and not cached.get("integrity", {}).get("complete", False):
            status = "incomplete"
        if cached:
            cached = dict(cached)
            cached["quote_status"] = "stale" if status == "expired" else status
            cached["integrity"] = {**cached.get("integrity", {}), "freshness": status,
                                   "calendar": calendar_name(datetime.now(SHANGHAI).date())}
        result[normalized] = {"status": status, "quote": cached or missing_quote(normalized)}
        if status in ("missing", "expired", "unverified", "incomplete"):
            refresh_codes.append(normalized)
    job_id = await submit_refresh("quotes", refresh_codes)
    return {"contract_version": "1", "items": result, "refresh_job_id": job_id,
            "refresh_unavailable": bool(refresh_codes and not job_id)}


@app.post("/internal/v1/fund-navs/batch")
async def fund_navs_batch(body: FundNavsBatchRequest, authorization: str | None = Header(default=None)):
    require_internal_token(authorization)
    if body.nav_date is not None and not _valid_date(body.nav_date):
        raise HTTPException(422, "nav_date 必须是 YYYY-MM-DD")
    if body.scope not in (None, "portfolio", "watchlist"):
        raise HTTPException(422, "scope 必须是 portfolio 或 watchlist")
    normalized_codes = sorted({normalize_fund_code(code) for code in (body.codes if body.universe_codes is None else body.universe_codes)} - {""})
    if body.scope:
        await asyncio.to_thread(sync_universe, body.scope, "fund", normalized_codes)
    result = {}
    refresh_codes = []
    for code in body.codes:
        normalized = normalize_fund_code(code)
        if not normalized:
            result[code] = {"status": "invalid", "nav": missing_quote(code)}
            continue
        cached = await stored("fund", normalized, body.nav_date)
        if not cached:
            status = "missing"
        elif not cached.get("integrity", {}).get("complete"):
            status = "incomplete"
        else:
            status = "available" if body.nav_date else "unverified"
        if cached:
            cached = {**cached, "quote_status": status}
        result[normalized] = {"status": status, "nav": cached or missing_quote(normalized)}
        if status != "available":
            refresh_codes.append(normalized)
    job_id = await submit_refresh("fund_navs", refresh_codes, body.nav_date)
    return {"contract_version": "1", "items": result, "refresh_job_id": job_id,
            "refresh_unavailable": bool(refresh_codes and not job_id)}


@app.post("/internal/v1/refresh", status_code=202)
async def refresh(body: RefreshRequest, authorization: str | None = Header(default=None)):
    require_internal_token(authorization)
    if body.kind not in ("quotes", "fund_navs"):
        raise HTTPException(422, "kind 必须是 quotes 或 fund_navs")
    if body.nav_date is not None and (body.kind != "fund_navs" or not _valid_date(body.nav_date)):
        raise HTTPException(422, "仅基金刷新支持 YYYY-MM-DD 格式的 nav_date")
    normalizer = normalize_stock_code if body.kind == "quotes" else normalize_fund_code
    normalized = sorted({normalizer(code) for code in body.codes} - {""})
    if not normalized:
        raise HTTPException(422, "没有有效证券代码")
    job_id = await submit_refresh(body.kind, normalized, body.nav_date)
    if not job_id:
        raise HTTPException(503, "刷新队列暂时不可用")
    return {"contract_version": "1", "task_id": job_id, "status": "accepted"}
