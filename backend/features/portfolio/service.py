import asyncio
import csv
import io
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Optional

import chardet
from shared.errors import ApplicationError
from sqlalchemy.orm import Session

from database import workspace_session
from features.portfolio import repository
from features.portfolio.fund_valuation import covers_ledger, nav_pair
from features.portfolio.schemas import HoldingCreate, HoldingUpdate
from features.portfolio.stock_valuation import calculate_day, decimal_value, trade_digest
from features.portfolio.valuation import CHINA_TIME, QUOTE_MAX_AGE, quote_timestamp, summarize_valuations
from features.portfolio.valuation_service import load_valuations
from features.transactions.ledger import realized_by_holding
from integrations.market.funds import fetch_funds
from integrations.market.stocks import fetch_stocks
from shared.assets.codes import normalize_asset_code
from shared.assets.persistence import lock_asset, require_code, write_assets
from shared.assets.types import AssetType

MAX_CSV_BYTES = 10 * 1024 * 1024

def _decode_csv_bytes(content: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    detected = (chardet.detect(content) or {}).get("encoding") or "utf-8"
    return content.decode(detected, errors="replace")


def _parse_date_str(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    s = val.strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


async def list_holdings():
    holdings = await repository.snapshot()
    as_of, rows = await load_valuations(holdings, fetch_stocks, fetch_funds)
    realized = await realized_by_holding(holdings)
    for row in rows:
        row["realized_profit"] = realized.get(row["id"])
    return {"as_of": as_of, "holdings": rows, "summary": summarize_valuations(rows)}


def create_holding(body: HoldingCreate, db: Session):
    if not body.code.strip():
        raise ApplicationError(400, "代码不能为空")
    code = require_code(body.type, body.code)
    message = "该持仓已存在，请直接编辑现有记录"
    with write_assets(db, "holdings", 400, message):
        lock_asset(db, body.type, code)
        if repository.find(db, body.type, code):
            raise ApplicationError(400, message)
        h = repository.add(db, body.model_dump() | {"code": code})
    repository.refresh(db, h)
    return h


def update_holding(holding_id: int, body: HoldingUpdate, db: Session):
    with write_assets(db, "holdings", 409, "规范化后的持仓代码已存在。"):
        h = repository.get(db, holding_id)
        if not h:
            raise ApplicationError(404, "持仓不存在")
        if h.type not in {kind.value for kind in AssetType}:
            raise ApplicationError(409, "旧持仓资产类型无效，请核对后再处理。")
        normalized = require_code(h.type, h.code)
        if (body.type is not None and body.type != h.type) or (
            body.code is not None and require_code(h.type, body.code) != normalized
        ):
            raise ApplicationError(409, "编辑持仓时不能更换资产类型或代码。")
        lock_asset(db, h.type, normalized)
        h = repository.get(db, holding_id, lock=True)
        if not h:
            raise ApplicationError(404, "持仓不存在")
        h.code = normalized
        for k, v in body.model_dump(exclude_unset=True, exclude={"type", "code"}).items():
            setattr(h, k, v)
    repository.refresh(db, h)
    return h


def delete_holding(holding_id: int, db: Session):
    with write_assets(db, "holdings", 409, "持仓正在更新，请重试。"):
        h = repository.get(db, holding_id, lock=True)
        if not h:
            raise ApplicationError(404, "持仓不存在")
        repository.remove(db, h)
    return {"ok": True}


async def save_fund_period(holding_id, body):
    holdings = await repository.snapshot(holding_id=holding_id)
    if not holdings or holdings[0].type != AssetType.FUND:
        raise ApplicationError(404, "基金持仓不存在。")
    code = holdings[0].code
    quotes = await fetch_funds([code])
    pair = nav_pair(quotes.get(code, {}))
    now = datetime.now(CHINA_TIME)
    if (not pair or pair[0] > now.date()
            or now - datetime.combine(pair[0] + timedelta(days=1), datetime.min.time(), CHINA_TIME) > QUOTE_MAX_AGE):
        raise ApplicationError(409, "当前和前一净值缺失或已过期，暂不能核算。")
    if pair[:2] != (body.nav_date, body.previous_nav_date):
        raise ApplicationError(409, "净值期间已更新，请刷新行情后重新核对。")

    def save():
        with workspace_session() as db, write_assets(db, "holdings", 409, "持仓正在更新，请重试。"):
            holding = repository.get(db, holding_id, lock=True)
            if not holding or holding.type != AssetType.FUND or holding.code != code:
                raise ApplicationError(404, "基金持仓不存在。")
            if not covers_ledger(body, repository.fund_activity(db, code, pair[1], pair[0])):
                raise ApplicationError(422, "期间确认记录未涵盖账本中的申赎，或该期间有现金分红，暂不能核算。")
            repository.save_fund_period(db, holding, body, pair)

    await asyncio.to_thread(save)
    return {"ok": True}


async def save_stock_day(holding_id, body):
    holdings = await repository.snapshot(holding_id=holding_id)
    if not holdings or holdings[0].type != AssetType.STOCK:
        raise ApplicationError(404, "股票持仓不存在。")
    code = require_code(AssetType.STOCK, holdings[0].code)
    quote = (await fetch_stocks([code])).get(code, {})
    timestamp = quote_timestamp(quote.get("quote_time"))
    now = datetime.now(CHINA_TIME)
    previous = decimal_value(quote.get("prev_close"))
    if not (timestamp and timestamp <= now and timestamp.date() == body.trade_date == now.date() and previous):
        raise ApplicationError(409, "当日行情或昨收暂缺，请在取得同一交易日行情后重新确认。")

    def save():
        with workspace_session() as db, write_assets(db, "holdings", 409, "持仓正在更新，请重试。"):
            lock_asset(db, AssetType.STOCK, code)
            holding = repository.get(db, holding_id, lock=True)
            if not holding or holding.type != AssetType.STOCK or normalize_asset_code(holding.type, holding.code) != code:
                raise ApplicationError(404, "股票持仓不存在。")
            trades = repository.stock_trades(db, code, body.trade_date)
            if calculate_day(body.opening_shares, holding.shares, quote.get("price"), previous,
                             trades, body.include_cash_dividends) is None:
                raise ApplicationError(422, "期初股数与当日流水无法核对，或成交、费用和分红依据不完整。")
            repository.save_stock_day(db, holding, body, timestamp.strftime("%Y%m%d%H%M%S"),
                                      previous, trade_digest(trades))

    await asyncio.to_thread(save)
    return {"ok": True}


def export_csv(db: Session):
    holdings = repository.all_holdings(db)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "type", "code", "name", "holding_amount",
        "yield_rate", "shares", "cost_price", "buy_date",
    ])
    for h in holdings:
        writer.writerow([
            h.type,
            normalize_asset_code(h.type, h.code),
            h.name or "",
            h.holding_amount if h.holding_amount is not None else "",
            h.yield_rate if h.yield_rate is not None else "",
            h.shares if h.shares is not None else "",
            h.cost_price if h.cost_price is not None else "",
            str(h.buy_date) if h.buy_date else "",
        ])
    output.seek(0)
    return output.getvalue().encode("utf-8-sig")


def _csv_rows(content: bytes):
    reader = csv.DictReader(io.StringIO(_decode_csv_bytes(content)), strict=True)
    try:
        fields = reader.fieldnames or []
        if not {"type", "code"}.issubset(fields) or len(fields) != len(set(fields)):
            raise ApplicationError(422, "CSV 表头须包含 type 和 code，且列名不能重复。")
        for row in reader:
            yield reader.line_num, row
    except csv.Error:
        raise ApplicationError(422, f"CSV 第 {reader.reader.line_num} 行的格式无效。") from None


def import_holdings(content: bytes, db: Session):
    if len(content) > MAX_CSV_BYTES:
        raise ApplicationError(413, "CSV 文件不能超过 10 MiB。")
    added = 0
    updated = 0

    def number(value: str | None, field: str, line: int) -> float | None:
        if value is None or not value.strip():
            return None
        try:
            parsed = float(value)
            if isfinite(parsed):
                return parsed
        except ValueError:
            pass
        raise ApplicationError(422, f"CSV 第 {line} 行的 {field} 必须是有限数值。")

    parsed = []
    for line, row in _csv_rows(content):
        if not any(str(value or "").strip() for value in row.values()):
            continue
        if any(value.strip() for value in row.get(None, [])):
            raise ApplicationError(422, f"CSV 第 {line} 行的数据列多于表头。")
        raw_code = (row.get("code") or "").strip()
        try:
            t = AssetType((row.get("type") or "").strip())
        except ValueError:
            raise ApplicationError(422, f"CSV 第 {line} 行的资产类型无效，仅支持 stock 或 fund。") from None
        if not raw_code:
            raise ApplicationError(422, f"CSV 第 {line} 行缺少资产代码。")
        code = require_code(t, raw_code, detail=f"CSV 第 {line} 行的资产代码无效或无法确定市场。")
        holding_amount = number(row.get("holding_amount"), "holding_amount", line)
        yield_rate = number(row.get("yield_rate"), "yield_rate", line)
        shares = number(row.get("shares"), "shares", line)
        cost_price = number(row.get("cost_price"), "cost_price", line)
        date_text = (row.get("buy_date") or "").strip()
        buy_date = _parse_date_str(date_text)
        if date_text and buy_date is None:
            raise ApplicationError(422, f"CSV 第 {line} 行的买入日期无效。")
        name = (row.get("name") or "").strip() or None
        if len(code) > 20 or len(name or "") > 100:
            raise ApplicationError(422, f"CSV 第 {line} 行的资产代码或名称过长。")

        parsed.append({"type": t, "code": code, "name": name, "holding_amount": holding_amount,
                       "yield_rate": yield_rate, "shares": shares, "cost_price": cost_price, "buy_date": buy_date})

    with write_assets(db, "holdings", 409, "CSV 导入与现有持仓冲突，整批已回滚。"):
        for kind, code in sorted({(row["type"], row["code"]) for row in parsed}):
            lock_asset(db, kind, code)
        for row in parsed:
            exists = repository.find(db, row["type"], row["code"], lock=True)
            if exists:
                for field, value in row.items():
                    if field not in {"type", "code"} and value is not None:
                        setattr(exists, field, value)
                updated += 1
            else:
                repository.add(db, row)
                added += 1
            repository.flush(db)
    return {"imported": added, "updated": updated}


def seed_demo_portfolio(db: Session):
    """为空仓用户一键载入均衡型示例持仓组合（股基搭配）"""
    samples = [
        {"type": "stock", "code": "sh600036", "name": "招商银行", "shares": 1000, "cost_price": 38.60, "buy_date": date(2026, 5, 18)},
        {"type": "stock", "code": "sz300750", "name": "宁德时代", "shares": 200, "cost_price": 215.00, "buy_date": date(2026, 6, 12)},
        {"type": "stock", "code": "sh600900", "name": "长江电力", "shares": 1200, "cost_price": 27.80, "buy_date": date(2026, 4, 10)},
        {"type": "stock", "code": "sh510300", "name": "沪深300ETF", "shares": 5000, "cost_price": 3.92, "buy_date": date(2026, 3, 22)},
        {"type": "fund", "code": "000001", "name": "华夏成长混合", "holding_amount": 25000.0, "yield_rate": 6.85},
        {"type": "fund", "code": "110011", "name": "易方达优质精选混合", "holding_amount": 32000.0, "yield_rate": 11.40},
    ]
    added = 0
    with write_assets(db, "holdings", 409, "示例持仓与现有记录冲突。"):
        for item in sorted(samples, key=lambda row: (row["type"], row["code"])):
            code = require_code(item["type"], item["code"])
            lock_asset(db, item["type"], code)
            if not repository.find(db, item["type"], code):
                repository.add(db, item | {"code": code})
                added += 1
    return {"added": added}
