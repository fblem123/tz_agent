"""SMTP configuration validation, STARTTLS/SSL delivery paths, and safe failure handling."""
import io
import logging
import os
import smtplib
from unittest.mock import patch

from integrations import mail
from shared.errors import ApplicationError


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.started_tls = False
        self.logged_in = None
        self.sent_messages = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def starttls(self, context=None):
        self.started_tls = context is not None

    def login(self, username, password):
        self.logged_in = (username, password)

    def send_message(self, message):
        self.sent_messages.append(message)


class FailingSMTP(FakeSMTP):
    def login(self, username, password):
        raise smtplib.SMTPAuthenticationError(535, b"invalid credentials")


def test_normalize_email():
    assert mail.normalize_email("  Alice.Test@Example.COM ") == "alice.test@example.com"
    for bad in ("", "not-an-email", "a@" + "x" * 255 + ".com", None):
        try:
            mail.normalize_email(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad!r}")


def test_mail_settings_load():
    base = {
        "WORKSPACE_SMTP_HOST": "smtp.example.com",
        "WORKSPACE_SMTP_PORT": "",
        "WORKSPACE_SMTP_MODE": "starttls",
        "WORKSPACE_SMTP_FROM": "NoReply@Example.com",
        "WORKSPACE_SMTP_USERNAME": "mailer",
        "WORKSPACE_SMTP_PASSWORD": "secret-smtp-password",
    }
    with patch.dict(os.environ, base, clear=False):
        cfg = mail.MailSettings.load()
        assert cfg.host == "smtp.example.com"
        assert cfg.port == 587
        assert cfg.mode == "starttls"
        assert cfg.sender == "noreply@example.com"

    with patch.dict(os.environ, {**base, "WORKSPACE_SMTP_MODE": "ssl", "WORKSPACE_SMTP_PORT": "   "}, clear=False):
        cfg = mail.MailSettings.load()
        assert cfg.port == 465 and cfg.mode == "ssl"

    with patch.dict(os.environ, {**base, "WORKSPACE_SMTP_PORT": "2525"}, clear=False):
        assert mail.MailSettings.load().port == 2525

    for override in (
        {"WORKSPACE_SMTP_HOST": ""},
        {"WORKSPACE_SMTP_PASSWORD": ""},
        {"WORKSPACE_SMTP_FROM": "invalid"},
        {"WORKSPACE_SMTP_MODE": "plain"},
        {"WORKSPACE_SMTP_PORT": "70000"},
    ):
        with patch.dict(os.environ, {**base, **override}, clear=False):
            try:
                mail.MailSettings.load()
            except ApplicationError as exc:
                assert exc.status_code == 503
            else:
                raise AssertionError(f"Expected 503 for {override}")


def test_delivery_paths_and_safe_errors():
    starttls_cfg = mail.MailSettings("smtp.example.com", 587, "starttls", "noreply@example.com", "mailer", "secret-pw")
    FakeSMTP.instances.clear()
    with patch.object(smtplib, "SMTP", FakeSMTP):
        mail.send_verification_code(starttls_cfg, "user@example.com", "123456", reset=False)
    assert len(FakeSMTP.instances) == 1
    conn = FakeSMTP.instances[0]
    assert conn.host == "smtp.example.com" and conn.port == 587 and conn.started_tls
    assert conn.logged_in == ("mailer", "secret-pw")
    assert conn.sent_messages[0]["To"] == "user@example.com"
    assert "注册" in conn.sent_messages[0]["Subject"]
    assert "123456" in conn.sent_messages[0].get_content()

    ssl_cfg = mail.MailSettings("smtp.example.com", 465, "ssl", "noreply@example.com", "mailer", "secret-pw")
    FakeSMTP.instances.clear()
    with patch.object(smtplib, "SMTP_SSL", FakeSMTP):
        mail.send_verification_code(ssl_cfg, "user@example.com", "654321", reset=True)
    assert len(FakeSMTP.instances) == 1
    conn = FakeSMTP.instances[0]
    assert conn.port == 465 and conn.context is not None and not conn.started_tls
    assert "密码重置" in conn.sent_messages[0]["Subject"]

    log = io.StringIO()
    handler = logging.StreamHandler(log)
    mail.logger.addHandler(handler)
    try:
        with patch.object(smtplib, "SMTP", FailingSMTP):
            try:
                mail.send_verification_code(starttls_cfg, "user@example.com", "999888", reset=False)
            except ApplicationError as exc:
                assert exc.status_code == 503
            else:
                raise AssertionError("Expected 503 on SMTPAuthenticationError")
    finally:
        mail.logger.removeHandler(handler)
    output = log.getvalue()
    assert "SMTPAuthenticationError" in output
    assert "secret-pw" not in output and "999888" not in output and "user@example.com" not in output

    # Slot saturation returns 503 immediately and releases properly.
    assert mail.mail_slots.acquire(blocking=False)
    assert mail.mail_slots.acquire(blocking=False)
    try:
        try:
            mail.send_verification_code(starttls_cfg, "user@example.com", "111222")
        except ApplicationError as exc:
            assert exc.status_code == 503
        else:
            raise AssertionError("Expected 503 when mail_slots are exhausted")
    finally:
        mail.mail_slots.release()
        mail.mail_slots.release()


if __name__ == "__main__":
    test_normalize_email()
    test_mail_settings_load()
    test_delivery_paths_and_safe_errors()
    print("PASS mail settings validation, STARTTLS/SSL delivery, safe error logging and slot limits")
