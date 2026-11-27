"""Send workspace verification mail over authenticated, encrypted SMTP."""
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from threading import BoundedSemaphore

from email_validator import EmailNotValidError, validate_email
from shared.errors import ApplicationError

mail_slots = BoundedSemaphore(2)


def normalize_email(address):
    if not isinstance(address, str) or len(address) > 254:
        raise ValueError("Invalid email")
    return validate_email(address.strip(), allow_smtputf8=False, check_deliverability=False).ascii_email.lower()


@dataclass(frozen=True, repr=False)
class MailSettings:
    host: str
    port: int
    mode: str
    sender: str
    username: str
    password: str

    @classmethod
    def load(cls):
        host = os.getenv("WORKSPACE_SMTP_HOST", "").strip()
        mode = os.getenv("WORKSPACE_SMTP_MODE", "starttls").lower().strip()
        username = os.getenv("WORKSPACE_SMTP_USERNAME", "").strip()
        password = os.getenv("WORKSPACE_SMTP_PASSWORD", "")
        try:
            port = int(os.getenv("WORKSPACE_SMTP_PORT") or (465 if mode == "ssl" else 587))
            sender = normalize_email(os.getenv("WORKSPACE_SMTP_FROM", ""))
            if not (host and username and password and mode in ("starttls", "ssl") and 1 <= port <= 65535):
                raise ValueError
        except (ValueError, EmailNotValidError):
            raise ApplicationError(503, "邮箱验证码发送服务暂不可用，请稍后重试。") from None
        return cls(host, port, mode, sender, username, password)


def send_verification_code(settings, address, code, *, reset=False):
    if not mail_slots.acquire(blocking=False):
        raise ApplicationError(503, "发送服务繁忙，请稍后重试。")
    try:
        message = EmailMessage()
        purpose = "密码重置" if reset else "注册"
        message["Subject"] = f"智仓工作台{purpose}验证码"
        message["From"] = settings.sender
        message["To"] = address
        message.set_content(f"你的{purpose}验证码是 {code}，10 分钟内有效。请勿将验证码告知他人。")
        tls = ssl.create_default_context()
        if settings.mode == "ssl":
            connection = smtplib.SMTP_SSL(settings.host, settings.port, timeout=8, context=tls)
        else:
            connection = smtplib.SMTP(settings.host, settings.port, timeout=8)
        with connection as smtp:
            if settings.mode == "starttls":
                smtp.starttls(context=tls)
            smtp.login(settings.username, settings.password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError):
        raise ApplicationError(503, "验证码暂时发送失败，请稍后重试。") from None
    finally:
        mail_slots.release()
