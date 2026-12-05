import asyncio
import os
import re
from contextvars import ContextVar
from contextlib import nullcontext
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
_DEFAULT_DB_PATH = os.path.join(_DEFAULT_DATA_DIR, "investment.db").replace("\\", "/")

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH}")
ACCOUNT_LEDGER_SCHEMA = "frontend_ledger"
WORKSPACE_ISOLATION = os.getenv("WORKSPACE_ISOLATION", "false").lower() == "true"
workspace_id = ContextVar("workspace_id", default=None)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, hide_parameters=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def workspace_session():
    if not WORKSPACE_ISOLATION:
        return SessionLocal()
    identity = workspace_id.get()
    if identity is None:
        raise RuntimeError("Workspace identity is required")
    bind = engine.execution_options(schema_translate_map={None: workspace_schema(identity)})
    return SessionLocal(bind=bind)


def workspace_schema(identity):
    if not re.fullmatch(r"[0-9a-f]{64}", identity):
        raise ValueError("Invalid workspace identity")
    return "workspace_" + identity[:48]


def initialize_workspace(identity, connection=None):
    schema = workspace_schema(identity)
    with (engine.begin() if connection is None else nullcontext(connection)) as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:schema, 0))"), {"schema": schema})
        conn.exec_driver_sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        Base.metadata.create_all(conn.execution_options(schema_translate_map={None: schema}))


def get_db():
    db = workspace_session()
    try:
        yield db
    finally:
        db.close()


async def read_rows(statement):
    """Materialize workspace rows and release the connection before external I/O."""
    def fetch():
        with workspace_session() as db:
            return db.scalars(statement).all()

    return await asyncio.to_thread(fetch)


def check_database():
    try:
        with engine.connect() as conn:
            return conn.scalar(text("SELECT 1")) == 1
    except SQLAlchemyError:
        return False


def init_db():
    os.makedirs(_DEFAULT_DATA_DIR, exist_ok=True)
    import models  # noqa: F401
    if WORKSPACE_ISOLATION:
        if engine.dialect.name != "postgresql":
            raise RuntimeError("Workspace isolation requires PostgreSQL")
        from features.workspace.repository import initialize_accounts
        initialize_accounts()
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(842613905)"))
            schemas = conn.scalars(text(
                "SELECT nspname FROM pg_namespace WHERE nspname ~ '^workspace_[0-9a-f]{48}$'"
            )).all()
            for schema in schemas:
                Base.metadata.create_all(
                    conn.execution_options(schema_translate_map={None: schema}),
                    tables=[models.AssistantTurn.__table__, models.AssistantDocument.__table__,
                            models.AssistantChunk.__table__, models.FundPeriod.__table__, models.StockDay.__table__,
                            models.TradeLedgerEvent.__table__],
                )
        return
    from shared.assets.types import ASSET_TYPE_VALUES
    from features.transactions.rules import ACTION_CONSTRAINT, ALLOWED_ACTIONS

    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(842613901)"))
        account_ledger = conn.dialect.name == "postgresql" and conn.scalar(text("SELECT current_schema()")) == ACCOUNT_LEDGER_SCHEMA
        if account_ledger:
            views = conn.scalar(text("""
                SELECT count(*) FROM information_schema.views
                WHERE table_schema = :schema AND table_name IN ('holdings', 'transactions')
                  AND is_insertable_into = 'YES' AND is_updatable = 'YES'
            """), {"schema": ACCOUNT_LEDGER_SCHEMA})
            if views != 2:
                raise RuntimeError("Account ledger compatibility views are missing")
        Base.metadata.create_all(bind=conn)
        checks = [("transactions", "action", ACTION_CONSTRAINT, ALLOWED_ACTIONS)]
        checks.extend((table, "type", f"ck_{table}_asset_type", ASSET_TYPE_VALUES)
                      for table in ("holdings", "transactions", "watchlist"))
        for table, column, name, values in checks:
            _ensure_enum_constraint(conn, f"public.{table}" if account_ledger else table, column, name, values)


def _ensure_enum_constraint(conn, table, column, name, values):
    if conn.dialect.name == "postgresql":
        exists = conn.execute(text("""
            SELECT EXISTS (
              SELECT 1 FROM pg_constraint WHERE conrelid = to_regclass(:table) AND conname = :name
            )
        """), {"table": table, "name": name}).scalar_one()
        if not exists:
            # New writes are protected while legacy rows remain available for reconciliation.
            conn.exec_driver_sql(
                f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({column} IN ({values})) NOT VALID"
            )
    elif conn.dialect.name == "sqlite":
        trigger = "transactions_check_action" if column == "action" else name
        for operation in ("INSERT", "UPDATE"):
            conn.exec_driver_sql(f"""
                CREATE TRIGGER IF NOT EXISTS {trigger}_{operation.lower()}
                BEFORE {operation} ON {table}
                FOR EACH ROW WHEN NEW.{column} IS NULL OR NEW.{column} NOT IN ({values})
                BEGIN SELECT RAISE(ABORT, 'unsupported ledger value'); END
            """)
