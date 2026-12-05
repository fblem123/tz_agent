"""Real API running with deterministic market and email fixtures."""
from pathlib import Path

from features.watchlist import service as watchlist
from features.workspace import accounts
from main import app  # noqa: F401


async def search(keyword, type):
    return [{"code": "sh600036", "name": "验收银行", "price": 12, "type": "stock"}]


def receive_mail(settings, address, code, *, reset=False):
    Path("/fixture", address + ".code").write_text(code)


accounts.send_verification_code = receive_mail
watchlist.search = search
