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
from services.workspace_mail import MailSettings, send_verification_code

hash_slots = BoundedSemaphore(2)
CODE_TTL = 600
RESEND_WAIT = 60
CODE_ATTEMPTS = 5
RATE_LIMITS = {"login": (40, 12), "register": (15, 12), "send-code": (20, 5)}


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


def check_rate(client, account, action):
    window = int(time.time()) // 3600
    ip_limit, account_limit = RATE_LIMITS[action]
    scopes = [(f"{action}:ip:{client}", ip_limit), (f"{action}:name:{account}", account_limit)]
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


def open_account(username, password, client):
    check_rate(client, username, "login")
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT identity, salt, password_hash FROM workspace_auth.accounts WHERE username = :username
        """), {"username": username}).one_or_none()
    salt = row.salt if row else b"\0" * 16
    expected = row.password_hash if row else b"\0" * 32
    if not hmac.compare_digest(digest(password, salt), expected) or row is None:
        raise HTTPException(401, "邮箱、用户名或密码错误。")
    return row.identity


def email_code_hash(key, email, code):
    return hmac.digest(key.encode(), f"signup-email:{email}:{code}".encode(), "sha256")


def send_signup_code(email, client, key):
    settings = MailSettings.load()
    check_rate(client, email, "send-code")
    if email in os.getenv("WORKSPACE_RESERVED_USERS", "").lower().split(","):
        return
    address_hash = hashlib.sha256(email.encode()).hexdigest()
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = email_code_hash(key, email, code)
    now = int(time.time())
    params = {"address": address_hash, "hash": code_hash, "now": now}
    with engine.begin() as conn:
        if conn.scalar(text("SELECT 1 FROM workspace_auth.accounts WHERE username = :email"), {"email": email}):
            return
        conn.execute(text("DELETE FROM workspace_auth.email_codes WHERE issued_at <= :cutoff"), {"cutoff": now - CODE_TTL})
        reserved = conn.scalar(text("""
            INSERT INTO workspace_auth.email_codes AS previous (address_hash, code_hash, issued_at)
            VALUES (:address, :hash, :now)
            ON CONFLICT (address_hash) DO UPDATE
            SET code_hash = EXCLUDED.code_hash, issued_at = EXCLUDED.issued_at, attempts = 0, sent = false
            WHERE previous.issued_at <= :resend_after
            RETURNING address_hash
        """), {**params, "resend_after": now - RESEND_WAIT})
    if reserved is None:
        raise HTTPException(429, "请在上次发送 60 秒后重试。")

    try:
        send_verification_code(settings, email, code)
    except HTTPException:
        # Release only this send's reservation so a failed delivery can be retried.
        with engine.begin() as conn:
            conn.execute(text("""
                DELETE FROM workspace_auth.email_codes
                WHERE address_hash = :address AND code_hash = :hash AND issued_at = :now
            """), params)
        raise
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE workspace_auth.email_codes SET sent = true
            WHERE address_hash = :address AND code_hash = :hash AND issued_at = :now
        """), params)


def register_account(email, password, code, client, key):
    check_rate(client, email, "register")
    address = hashlib.sha256(email.encode()).hexdigest()
    identity = None
    with engine.begin() as conn:
        challenge = conn.execute(text("""
            SELECT code_hash, issued_at, attempts, sent
            FROM workspace_auth.email_codes WHERE address_hash = :address FOR UPDATE
        """), {"address": address}).one_or_none()
        if (challenge and challenge.sent and challenge.issued_at + CODE_TTL > time.time()
                and challenge.attempts < CODE_ATTEMPTS):
            if hmac.compare_digest(challenge.code_hash, email_code_hash(key, email, code)):
                salt = secrets.token_bytes(16)
                identity = conn.scalar(text("""
                    INSERT INTO workspace_auth.accounts (username, identity, salt, password_hash)
                    VALUES (:email, :identity, :salt, :password_hash)
                    ON CONFLICT (username) DO NOTHING RETURNING identity
                """), {"email": email, "identity": secrets.token_hex(32), "salt": salt,
                       "password_hash": digest(password, salt)})
                if identity is not None:
                    initialize_workspace(identity, conn)
                conn.execute(text("DELETE FROM workspace_auth.email_codes WHERE address_hash = :address"),
                             {"address": address})
            else:
                conn.execute(text("""
                    UPDATE workspace_auth.email_codes SET attempts = attempts + 1 WHERE address_hash = :address
                """), {"address": address})
    if identity is None:
        raise HTTPException(422, "验证码错误、已失效或尝试次数已达上限，请检查或重新获取。")
    return identity
