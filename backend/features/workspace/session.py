"""Shared signing configuration for authenticated workspace entry points."""
import hashlib
import hmac
import os


def session_key():
    value = os.getenv("WORKSPACE_SESSION_SECRET", "")
    return value if len(value) >= 32 and value.isascii() else None


def sign(key, payload):
    return hmac.new(key.encode(), f"workspace:{payload}".encode(), hashlib.sha256).hexdigest()
