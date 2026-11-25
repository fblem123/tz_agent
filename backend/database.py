import os
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
_DEFAULT_DB_PATH = os.path.join(_DEFAULT_DATA_DIR, "investment.db").replace("\\", "/")

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH}")
ACCOUNT_LEDGER_SCHEMA = "frontend_ledger"

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, hide_parameters=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    os.makedirs(_DEFAULT_DATA_DIR, exist_ok=True)
    import models  # noqa: F401
    from services.asset_types import ASSET_TYPE_VALUES
    from services.transaction_rules import ACTION_CONSTRAINT, ALLOWED_ACTIONS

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
