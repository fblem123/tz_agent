import os
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
_DEFAULT_DB_PATH = os.path.join(_DEFAULT_DATA_DIR, "investment.db").replace("\\", "/")

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH}")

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
    from services.transaction_rules import ACTION_CONSTRAINT, ALLOWED_ACTIONS

    with engine.begin() as conn:
        postgres = conn.dialect.name == "postgresql"
        if postgres:
            conn.execute(text("SELECT pg_advisory_xact_lock(842613901)"))
        Base.metadata.create_all(bind=conn)
        if postgres:
            exists = conn.execute(text("""
                SELECT EXISTS (
                  SELECT 1 FROM pg_constraint WHERE conrelid = 'transactions'::regclass AND conname = :name
                )
            """), {"name": ACTION_CONSTRAINT}).scalar_one()
            if not exists:
                # Protect new writes without rewriting or rejecting legacy records.
                conn.exec_driver_sql(
                    f"ALTER TABLE transactions ADD CONSTRAINT {ACTION_CONSTRAINT} "
                    f"CHECK (action IN ({ALLOWED_ACTIONS})) NOT VALID"
                )
        elif conn.dialect.name == "sqlite":
            # SQLite cannot add a CHECK to an existing table without rebuilding it.
            for operation in ("INSERT", "UPDATE"):
                conn.exec_driver_sql(f"""
                    CREATE TRIGGER IF NOT EXISTS transactions_check_action_{operation.lower()}
                    BEFORE {operation} ON transactions
                    FOR EACH ROW WHEN NEW.action IS NULL OR NEW.action NOT IN ({ALLOWED_ACTIONS})
                    BEGIN SELECT RAISE(ABORT, 'unsupported transaction action'); END
                """)
