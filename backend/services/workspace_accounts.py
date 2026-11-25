"""Credential storage and throttling for public workspace accounts."""
import hashlib
import hmac
import os
import secrets
import time
from threading import BoundedSemaphore

from fastapi import HTTPException
from sqlalchemy import text

from database import engine, initialize_workspace

hash_slots = BoundedSemaphore(2)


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
            CREATE TABLE IF NOT EXISTS workspace_auth.attempts (
                scope text PRIMARY KEY,
                window_start bigint NOT NULL,
                attempts integer NOT NULL
            )
        """)
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS workspace_auth_attempt_window ON workspace_auth.attempts (window_start)")


def check_rate(client, username, register):
    window = int(time.time()) // 3600
    action = "register" if register else "login"
    scopes = [(f"{action}:ip:{client}", 5 if register else 40)]
    if not register:
        scopes.append((f"{action}:name:{username}", 12))
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM workspace_auth.attempts WHERE window_start < :cutoff"), {"cutoff": window - 1})
        counts = []
        for scope, limit in scopes:
            count = conn.scalar(text("""
                INSERT INTO workspace_auth.attempts AS previous (scope, window_start, attempts)
                VALUES (:scope, :window, 1)
                ON CONFLICT (scope) DO UPDATE
                SET window_start = EXCLUDED.window_start,
                    attempts = CASE WHEN previous.window_start = EXCLUDED.window_start THEN previous.attempts + 1 ELSE 1 END
                RETURNING attempts
            """), {"scope": hashlib.sha256(scope.encode()).hexdigest(), "window": window})
            counts.append(count > limit)
    if any(counts):
        raise HTTPException(429, "尝试次数过多，请稍后重试。")


def digest(password, salt):
    if not hash_slots.acquire(blocking=False):
        raise HTTPException(503, "登录服务繁忙，请稍后重试。")
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
    finally:
        hash_slots.release()


def open_account(username, password, client, register):
    check_rate(client, username, register)
    if register:
        reserved = os.getenv("WORKSPACE_RESERVED_USERS", "").lower().split(",")
        if username in reserved:
            raise HTTPException(409, "该用户名不可注册。")
        identity = secrets.token_hex(32)
        salt = secrets.token_bytes(16)
        password_hash = digest(password, salt)
        with engine.begin() as conn:
            inserted = conn.scalar(text("""
                INSERT INTO workspace_auth.accounts (username, identity, salt, password_hash)
                VALUES (:username, :identity, :salt, :password_hash)
                ON CONFLICT (username) DO NOTHING RETURNING identity
            """), {"username": username, "identity": identity, "salt": salt, "password_hash": password_hash})
            if inserted is None:
                raise HTTPException(409, "该用户名不可注册。")
            initialize_workspace(identity, conn)
        return identity

    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT identity, salt, password_hash FROM workspace_auth.accounts WHERE username = :username
        """), {"username": username}).one_or_none()
    salt = row.salt if row else b"\0" * 16
    expected = row.password_hash if row else b"\0" * 32
    if not hmac.compare_digest(digest(password, salt), expected) or row is None:
        raise HTTPException(401, "用户名或密码错误。")
    return row.identity
