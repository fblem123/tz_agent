"""Credential storage and throttling for public workspace accounts."""
import hashlib
import hmac
import os
import re
import secrets
import time
from threading import BoundedSemaphore

from shared.errors import ApplicationError

from database import initialize_workspace
from features.workspace import repository
from integrations.mail import MailSettings, normalize_email, send_verification_code

hash_slots = BoundedSemaphore(2)
CODE_TTL = 600
RESEND_WAIT = 60
CODE_ATTEMPTS = 5
RATE_LIMITS = {"login": (40, 12), "register": (15, 12), "send-code": (20, 5)}


def check_rate(client, account, action):
    window = int(time.time()) // 3600
    ip_limit, account_limit = RATE_LIMITS[action]
    scopes = [(f"{action}:ip:{client}", ip_limit), (f"{action}:name:{account}", account_limit)]
    counts = repository.record_attempts(window, [hashlib.sha256(scope.encode()).hexdigest() for scope, _ in scopes])
    if any(count > limit for count, (_, limit) in zip(counts, scopes, strict=True)):
        raise ApplicationError(429, "尝试次数过多，请稍后重试。")


def digest(password, salt):
    if not hash_slots.acquire(blocking=False):
        raise ApplicationError(503, "登录服务繁忙，请稍后重试。")
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
    finally:
        hash_slots.release()


def open_account(username, password, client):
    check_rate(client, username, "login")
    row = repository.credentials(username)
    salt = row.salt if row else b"\0" * 16
    expected = row.password_hash if row else b"\0" * 32
    if not hmac.compare_digest(digest(password, salt), expected) or row is None:
        raise ApplicationError(401, "邮箱、用户名或密码错误。")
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
    needed, reserved = repository.reserve_code(email, params, now - CODE_TTL, now - RESEND_WAIT)
    if not needed:
        return
    if not reserved:
        raise ApplicationError(429, "请在上次发送 60 秒后重试。")

    try:
        send_verification_code(settings, email, code)
    except ApplicationError:
        # Release only this send's reservation so a failed delivery can be retried.
        repository.clear_reservation(params)
        raise
    repository.mark_sent(params)


def register_account(email, password, code, client, key):
    check_rate(client, email, "register")
    address = hashlib.sha256(email.encode()).hexdigest()
    identity = None
    with repository.registration() as conn:
        challenge = repository.lock_challenge(conn, address)
        if (challenge and challenge.sent and challenge.issued_at + CODE_TTL > time.time()
                and challenge.attempts < CODE_ATTEMPTS):
            if hmac.compare_digest(challenge.code_hash, email_code_hash(key, email, code)):
                salt = secrets.token_bytes(16)
                identity = repository.insert_account(conn, email, secrets.token_hex(32), salt, digest(password, salt))
                if identity is not None:
                    initialize_workspace(identity, conn)
                repository.consume_code(conn, address)
            else:
                repository.record_invalid_code(conn, address)
    if identity is None:
        raise ApplicationError(422, "验证码错误、已失效或尝试次数已达上限，请检查或重新获取。")
    return identity


def bootstrap_identity(username):
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}", username):
        raise ApplicationError(403, "Workspace identity required")
    identity = hashlib.sha256(username.encode()).hexdigest()
    initialize_workspace(identity)
    return identity


def process_credentials(action, data, client, key):
    if action != "account" or "email" in data:
        try:
            identifier = normalize_email(data.get("email"))
        except ValueError:
            raise ApplicationError(422, "请填写有效的邮箱地址。") from None
    else:
        username = data.get("username")
        identifier = username.strip().lower() if isinstance(username, str) else ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", identifier):
            raise ApplicationError(422, "请填写有效的邮箱或用户名。")

    if action == "code":
        send_signup_code(identifier, client, key)
        return None

    password = data.get("password")
    minimum = 12 if action == "register" else 1
    if not isinstance(password, str) or not minimum <= len(password) <= 128:
        raise ApplicationError(422, f"密码长度需要在 {minimum} 至 128 个字符之间。")
    try:
        password.encode()
    except UnicodeEncodeError:
        raise ApplicationError(422, "密码包含无效字符。") from None

    if action == "register":
        code = data.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise ApplicationError(422, "请输入六位邮箱验证码。")
        return register_account(identifier, password, code, client, key)
    return open_account(identifier, password, client)
