"""Provider usage ledger and cross-process UTC daily spending guard."""
import os
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from services.observability import actor, event, request_id, task_id

DDL = """
CREATE TABLE IF NOT EXISTS model_usage_attempt (
    id uuid PRIMARY KEY, request_id text, task_id text, actor text, kind text NOT NULL,
    opened_at timestamptz NOT NULL DEFAULT now(), settled_at timestamptz,
    reserved bigint NOT NULL, cost bigint, input_tokens bigint, output_tokens bigint, total_tokens bigint,
    duration_ms integer, outcome text, provider_ref text
)
"""
TODAY = "opened_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"


class UsageLimit(Exception):
    pass


def integer_env(name):
    value = os.getenv(name, "").strip()
    if not value:
        return 0
    value = int(value)
    if not 0 <= value <= 1_000_000_000_000:
        raise ValueError(name)
    return value


def provider_usage(payload):
    if not isinstance(payload, dict) or not isinstance(usage := payload.get("usage"), dict):
        return None, None, None, None

    def tokens(primary, alternative):
        value = usage.get(primary, usage.get(alternative))
        return value if type(value) is int and 0 <= value <= 1_000_000_000 else None

    cost = None
    if os.getenv("MODEL_ACCEPT_PROVIDER_USD_COST") == "true":
        try:
            raw = usage.get("cost_usd", usage.get("cost"))
            if type(raw) in (int, float, str) and len(str(raw)) <= 48:
                dollars = Decimal(str(raw))
                if dollars.is_finite() and 0 <= dollars <= 1_000_000:
                    cost = int((dollars * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
        except (ValueError, InvalidOperation):
            pass
    return tokens("prompt_tokens", "input_tokens"), tokens("completion_tokens", "output_tokens"), tokens("total_tokens", "total_tokens"), cost


class UsageStore:
    @classmethod
    def load(cls):
        url = (os.getenv("OBS_DATABASE_URL") or os.getenv("REPORT_DATABASE_URL") or os.getenv("RAG_DATABASE_URL") or "").strip()
        if not url.startswith("postgresql+psycopg://"):
            return None
        try:
            return cls(url)
        except (SQLAlchemyError, ValueError):
            return None

    def __init__(self, url):
        self.db = create_async_engine(url, pool_size=2, max_overflow=2, pool_timeout=2, pool_pre_ping=True,
                                      connect_args={"connect_timeout": 3, "options": "-c statement_timeout=3000"},
                                      hide_parameters=True)
        self.initialized = False

    async def ensure(self):
        if self.initialized:
            return
        async with self.db.begin() as conn:
            if not await conn.scalar(text("SELECT to_regclass('model_usage_attempt') IS NOT NULL")):
                await conn.execute(text("SELECT pg_advisory_xact_lock(731552061)"))
                await conn.execute(text(DDL))
                await conn.execute(text("CREATE INDEX IF NOT EXISTS model_usage_date_idx ON model_usage_attempt(opened_at)"))
                await conn.execute(text("CREATE INDEX IF NOT EXISTS model_usage_task_idx ON model_usage_attempt(task_id)"))
        self.initialized = True

    async def reserve(self, call, kind, reserve, limit, warn, report_max=0):
        await self.ensure()
        async with self.db.begin() as conn:
            if limit or warn or report_max:
                await conn.execute(text("SELECT pg_advisory_xact_lock(731552062)"))
            if report_max:
                spent = await conn.scalar(text("""
                    SELECT COALESCE(sum(COALESCE(cost, reserved)), 0)
                    FROM model_usage_attempt WHERE task_id = :task
                """), {"task": task_id.get()})
                if spent + reserve > report_max:
                    raise UsageLimit("模型调用已达到此报告的预算。")
            if limit or warn:
                exposure = await conn.scalar(text(
                    f"SELECT COALESCE(sum(COALESCE(cost, reserved)), 0) FROM model_usage_attempt WHERE {TODAY}"
                ))
                if limit and exposure + reserve > limit:
                    raise UsageLimit("模型调用已达到 UTC 日预算。")
                if warn and exposure < warn <= exposure + reserve:
                    event("model_budget_warning", reserved_micro_usd=int(exposure + reserve))
            await conn.execute(text("""
                INSERT INTO model_usage_attempt (id, request_id, task_id, actor, kind, reserved)
                VALUES (:id, :request, :task, :actor, :kind, :reserved)
            """), {"id": call, "request": request_id.get(), "task": task_id.get(),
                   "actor": actor.get(), "kind": kind, "reserved": reserve})

    async def settle(self, call, usage, duration, outcome, provider_ref):
        inputs, outputs, total, cost = usage
        async with self.db.begin() as conn:
            await conn.execute(text("""
                UPDATE model_usage_attempt SET settled_at = now(), cost = :cost, input_tokens = :inputs,
                    output_tokens = :outputs, total_tokens = :total, duration_ms = :duration,
                    outcome = :outcome, provider_ref = :ref WHERE id = :id AND settled_at IS NULL
            """), {"id": call, "cost": cost, "inputs": inputs, "outputs": outputs, "total": total,
                   "duration": duration, "outcome": outcome, "ref": provider_ref})

    async def totals(self, task=None):
        await self.ensure()
        where = "task_id = :task" if task is not None else TODAY
        async with self.db.connect() as conn:
            result = await conn.execute(text(f"""
                SELECT kind, count(*) AS attempts, count(*) FILTER (WHERE outcome IS DISTINCT FROM 'ok') AS uncertain_or_failed,
                    count(cost) AS priced_attempts, COALESCE(sum(cost),0) AS provider_cost_micro_usd,
                    COALESCE(sum(reserved) FILTER (WHERE cost IS NULL),0) AS unpriced_reserved_micro_usd,
                    COALESCE(sum(input_tokens),0) AS input_tokens, COALESCE(sum(output_tokens),0) AS output_tokens,
                    COALESCE(sum(total_tokens),0) AS total_tokens,
                    COALESCE(avg(duration_ms),0) AS average_ms
                FROM model_usage_attempt WHERE {where} GROUP BY kind
            """), {"task": task})
            return [{key: float(value) if key == "average_ms" else int(value) if key != "kind" else value
                     for key, value in row.items()} for row in result.mappings()]
