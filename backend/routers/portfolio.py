import csv
import io
from datetime import date, datetime
from typing import Optional

import chardet
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import Holding
from services.codes import normalize_asset_code, normalize_stock_code
from services.fund import fetch_funds
from services.market import fetch_stocks

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


class HoldingCreate(BaseModel):
    type: str              # 'fund' | 'stock'
    code: str
    name: Optional[str] = None
    holding_amount: Optional[float] = None   # 基金
    yield_rate: Optional[float] = None       # 基金
    shares: Optional[float] = None           # 股票
    cost_price: Optional[float] = None       # 股票
    buy_date: Optional[date] = None          # 股票买入日期


class HoldingUpdate(BaseModel):
    name: Optional[str] = None
    holding_amount: Optional[float] = None
    yield_rate: Optional[float] = None
    shares: Optional[float] = None
    cost_price: Optional[float] = None
    buy_date: Optional[date] = None


def _decode_csv_bytes(content: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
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


@router.get("")
async def list_holdings(db: Session = Depends(get_db)):
    holdings = db.query(Holding).all()

    fund_codes = [h.code for h in holdings if h.type == "fund"]
    stock_codes = [normalize_stock_code(h.code) for h in holdings if h.type == "stock"]

    fund_data = await fetch_funds(fund_codes) if fund_codes else {}
    stock_data = await fetch_stocks(stock_codes) if stock_codes else {}

    result = []
    total_assets = 0.0
    total_cost = 0.0
    total_profit = 0.0
    today_profit = 0.0
    fund_today = 0.0
    stock_today = 0.0
    fund_total = 0.0
    stock_total = 0.0
    fund_assets = 0.0
    stock_assets = 0.0

    for h in holdings:
        norm_code = normalize_asset_code(h.type, h.code)
        row = {
            "id": h.id,
            "type": h.type,
            "code": norm_code,
            "name": h.name,
            "holding_amount": h.holding_amount,
            "yield_rate": h.yield_rate,
            "shares": h.shares,
            "cost_price": h.cost_price,
            "buy_date": str(h.buy_date) if h.buy_date else None,
            "market": {},
        }

        if h.type == "fund":
            fd = fund_data.get(norm_code) or fund_data.get(h.code) or {}
            row["market"] = fd
            if not row["name"] and fd.get("name"):
                row["name"] = fd["name"]
            amt = float(h.holding_amount or 0)
            rate = float(h.yield_rate or 0)
            est_pct = float(fd.get("est_change_pct", 0) or 0)
            day_profit = round(amt * est_pct / 100.0, 2)
            denom = 1.0 + rate / 100.0
            cost = round(amt / denom, 2) if denom > 1e-4 else amt
            tot_p = round(amt - cost, 2)
            row["cost_amount"] = cost
            row["day_profit"] = day_profit
            row["total_profit"] = tot_p
            row["profit_rate"] = round(rate, 2)
            row["current_value"] = round(amt, 2)
            total_assets += amt
            total_cost += cost
            total_profit += tot_p
            today_profit += day_profit
            fund_today += day_profit
            fund_total += tot_p
            fund_assets += amt

        elif h.type == "stock":
            sd = stock_data.get(norm_code) or stock_data.get(h.code) or {}
            row["market"] = sd
            if not row["name"] and sd.get("name"):
                row["name"] = sd["name"]
            shares = float(h.shares or 0)
            price = float(sd.get("price", 0) or 0)
            prev_close = float(sd.get("prev_close", 0) or 0)
            cost_p = float(h.cost_price or 0)
            cost_amt = round(shares * cost_p, 2)
            cur_val = shares * price if price > 0 else cost_amt
            bought_today = (h.buy_date == date.today()) if h.buy_date else False
            base_price = cost_p if bought_today else prev_close
            day_p = shares * (price - base_price) if (price > 0 and base_price > 0) else 0.0
            tot_p = shares * (price - cost_p) if price > 0 else 0.0
            p_rate = round((price - cost_p) / cost_p * 100.0, 2) if (price > 0 and cost_p > 0) else 0.0
            row["cost_amount"] = cost_amt
            row["day_profit"] = round(day_p, 2)
            row["total_profit"] = round(tot_p, 2)
            row["profit_rate"] = p_rate
            row["current_value"] = round(cur_val, 2)
            total_assets += cur_val
            total_cost += cost_amt
            total_profit += tot_p
            today_profit += day_p
            stock_today += day_p
            stock_total += tot_p
            stock_assets += cur_val

        result.append(row)

    for r in result:
        val = r.get("current_value") or 0.0
        r["weight_pct"] = round(val / total_assets * 100.0, 2) if total_assets > 0 else 0.0

    total_profit_rate = round(total_profit / total_cost * 100.0, 2) if total_cost > 0 else 0.0

    return {
        "holdings": result,
        "summary": {
            "total_assets": round(total_assets, 2),
            "total_cost": round(total_cost, 2),
            "total_profit": round(total_profit, 2),
            "total_profit_rate": total_profit_rate,
            "today_profit": round(today_profit, 2),
            "fund_today": round(fund_today, 2),
            "stock_today": round(stock_today, 2),
            "fund_total": round(fund_total, 2),
            "stock_total": round(stock_total, 2),
            "fund_assets": round(fund_assets, 2),
            "stock_assets": round(stock_assets, 2),
        },
    }


@router.post("")
def create_holding(body: HoldingCreate, db: Session = Depends(get_db)):
    norm_code = normalize_asset_code(body.type, body.code)
    if not norm_code:
        raise HTTPException(400, "代码不能为空")
    exists = (
        db.query(Holding)
        .filter(Holding.type == body.type, Holding.code.in_([norm_code, body.code.strip()]))
        .first()
    )
    if exists:
        raise HTTPException(400, "该持仓已存在，请直接编辑现有记录")
    payload = body.model_dump()
    payload["code"] = norm_code
    h = Holding(**payload)
    db.add(h)
    db.commit()
    db.refresh(h)
    return h


@router.put("/{holding_id}")
def update_holding(holding_id: int, body: HoldingUpdate, db: Session = Depends(get_db)):
    h = db.query(Holding).filter(Holding.id == holding_id).first()
    if not h:
        raise HTTPException(404, "持仓不存在")
    h.code = normalize_asset_code(h.type, h.code)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(h, k, v)
    db.commit()
    db.refresh(h)
    return h


@router.delete("/{holding_id}")
def delete_holding(holding_id: int, db: Session = Depends(get_db)):
    h = db.query(Holding).filter(Holding.id == holding_id).first()
    if not h:
        raise HTTPException(404, "持仓不存在")
    db.delete(h)
    db.commit()
    return {"ok": True}


@router.get("/export/csv")
def export_csv(db: Session = Depends(get_db)):
    holdings = db.query(Holding).all()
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
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=holdings.csv"},
    )


@router.post("/import")
async def import_holdings(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = await file.read()
    text = _decode_csv_bytes(content)
    reader = csv.DictReader(io.StringIO(text))
    added = 0
    updated = 0

    def _num(val: Optional[str]) -> Optional[float]:
        if val is None or str(val).strip() == "":
            return None
        try:
            return float(str(val).strip())
        except ValueError:
            return None

    for row in reader:
        t = (row.get("type") or "").strip().lower()
        raw_code = (row.get("code") or "").strip()
        if t not in ("fund", "stock") or not raw_code:
            continue
        code = normalize_asset_code(t, raw_code)
        holding_amount = _num(row.get("holding_amount"))
        yield_rate = _num(row.get("yield_rate"))
        shares = _num(row.get("shares"))
        cost_price = _num(row.get("cost_price"))
        buy_date = _parse_date_str(row.get("buy_date"))
        name = (row.get("name") or "").strip() or None

        exists = (
            db.query(Holding)
            .filter(Holding.type == t, Holding.code.in_([code, raw_code]))
            .first()
        )
        if exists:
            exists.code = code
            if name:
                exists.name = name
            if holding_amount is not None:
                exists.holding_amount = holding_amount
            if yield_rate is not None:
                exists.yield_rate = yield_rate
            if shares is not None:
                exists.shares = shares
            if cost_price is not None:
                exists.cost_price = cost_price
            if buy_date is not None:
                exists.buy_date = buy_date
            updated += 1
        else:
            h = Holding(
                type=t,
                code=code,
                name=name,
                holding_amount=holding_amount,
                yield_rate=yield_rate,
                shares=shares,
                cost_price=cost_price,
                buy_date=buy_date,
            )
            db.add(h)
            added += 1
    db.commit()
    return {"imported": added, "updated": updated}


@router.post("/demo")
def seed_demo_portfolio(db: Session = Depends(get_db)):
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
    for item in samples:
        exists = (
            db.query(Holding)
            .filter(Holding.type == item["type"], Holding.code == item["code"])
            .first()
        )
        if not exists:
            db.add(Holding(**item))
            added += 1
    db.commit()
    return {"added": added}
