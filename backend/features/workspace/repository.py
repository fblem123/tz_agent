"""PostgreSQL storage for workspace accounts and verification challenges."""
from sqlalchemy import text

from database import engine


def initialize_accounts():
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(842613904)"))
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS workspace_auth")
        conn.exec_driver_sql("""
            CREATE TABLE IF NOT EXISTS workspace_auth.accounts (
                username text PRIMARY KEY,
                identity text NOT NULL UNIQUE,
                salt bytea NOT NULL,
                password_hash bytea NOT NULL
            )
        """)
        conn.exec_driver_sql("""
            ALTER TABLE workspace_auth.accounts ADD COLUMN IF NOT EXISTS session_version bigint NOT NULL DEFAULT 0
        """)
        conn.exec_driver_sql("""
            CREATE TABLE IF NOT EXISTS workspace_auth.attempts (
                scope text PRIMARY KEY,
                window_start bigint NOT NULL,
                attempts integer NOT NULL
            )
        """)
        conn.exec_driver_sql("""
            CREATE TABLE IF NOT EXISTS workspace_auth.email_codes (
                address_hash text PRIMARY KEY,
                code_hash bytea NOT NULL,
                issued_at bigint NOT NULL,
                attempts integer NOT NULL DEFAULT 0,
                sent boolean NOT NULL DEFAULT false
            )
        """)
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS workspace_auth_email_codes_issued ON workspace_auth.email_codes (issued_at)")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS workspace_auth_attempt_window ON workspace_auth.attempts (window_start)")


def record_attempts(window, scopes):
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM workspace_auth.attempts WHERE window_start < :cutoff"), {"cutoff": window - 1})
        counts = []
        for scope in scopes:
            count = conn.scalar(text("""
                INSERT INTO workspace_auth.attempts AS previous (scope, window_start, attempts)
                VALUES (:scope, :window, 1)
                ON CONFLICT (scope) DO UPDATE
                SET window_start = EXCLUDED.window_start,
                    attempts = CASE WHEN previous.window_start = EXCLUDED.window_start THEN previous.attempts + 1 ELSE 1 END
                RETURNING attempts
            """), {"scope": scope, "window": window})
            counts.append(count)
    return counts


def credentials(username):
    with engine.connect() as conn:
        return conn.execute(text("""
            SELECT identity, salt, password_hash, session_version FROM workspace_auth.accounts WHERE username = :username
        """), {"username": username}).one_or_none()


def reserve_code(email, params, cutoff, resend_after, *, reset=False):
    with engine.begin() as conn:
        exists = conn.scalar(text("SELECT 1 FROM workspace_auth.accounts WHERE username = :email"), {"email": email})
        if bool(exists) != reset:
            return False, False
        conn.execute(text("DELETE FROM workspace_auth.email_codes WHERE issued_at <= :cutoff"), {"cutoff": cutoff})
        reserved = conn.scalar(text("""
            INSERT INTO workspace_auth.email_codes AS previous (address_hash, code_hash, issued_at)
            VALUES (:address, :hash, :now)
            ON CONFLICT (address_hash) DO UPDATE
            SET code_hash = EXCLUDED.code_hash, issued_at = EXCLUDED.issued_at, attempts = 0, sent = false
            WHERE previous.issued_at <= :resend_after
            RETURNING address_hash
        """), {**params, "resend_after": resend_after})
    return True, reserved is not None


def clear_reservation(params):
    with engine.begin() as conn:
        conn.execute(text("""
            DELETE FROM workspace_auth.email_codes
            WHERE address_hash = :address AND code_hash = :hash AND issued_at = :now
        """), params)


def mark_sent(params):
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE workspace_auth.email_codes SET sent = true
            WHERE address_hash = :address AND code_hash = :hash AND issued_at = :now
        """), params)



def registration():
    return engine.begin()


def lock_challenge(conn, address):
    return conn.execute(text("""
            SELECT code_hash, issued_at, attempts, sent
            FROM workspace_auth.email_codes WHERE address_hash = :address FOR UPDATE
        """), {"address": address}).one_or_none()


def insert_account(conn, email, identity, salt, password_hash):
    return conn.scalar(text("""
        INSERT INTO workspace_auth.accounts (username, identity, salt, password_hash)
        VALUES (:email, :identity, :salt, :password_hash)
        ON CONFLICT (username) DO NOTHING RETURNING identity
    """), {"email": email, "identity": identity, "salt": salt,
           "password_hash": password_hash})


def consume_code(conn, address):
    conn.execute(text("DELETE FROM workspace_auth.email_codes WHERE address_hash = :address"), {"address": address})


def record_invalid_code(conn, address):
    conn.execute(text("UPDATE workspace_auth.email_codes SET attempts = attempts + 1 WHERE address_hash = :address"),
                 {"address": address})


def update_password(conn, email, salt, password_hash):
    return conn.scalar(text("""
        UPDATE workspace_auth.accounts
        SET salt = :salt, password_hash = :password_hash, session_version = session_version + 1
        WHERE username = :email RETURNING identity
    """), {"email": email, "salt": salt, "password_hash": password_hash})


def session_version(identity):
    with engine.connect() as conn:
        return conn.scalar(text("SELECT session_version FROM workspace_auth.accounts WHERE identity = :identity"),
                           {"identity": identity}) or 0
