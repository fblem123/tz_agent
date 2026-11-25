import csv
import io
from datetime import date, datetime
from typing import Optional

import chardet
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from database import get_db
from models import Holding
from services.asset_types import AssetType
from services.codes import normalize_asset_code
from services.fund import fetch_funds
from services.market import fetch_stocks
from services.valuation import load_valuations, summarize_valuations

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


class HoldingCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    type: AssetType
    code: str
    name: Optional[str] = None
    holding_amount: Optional[float] = None   # 基金
    yield_rate: Optional[float] = None       # 基金
    shares: Optional[float] = None           # 股票
    cost_price: Optional[float] = None       # 股票
    buy_date: Optional[date] = None          # 股票买入日期


class HoldingUpdate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    type: AssetType | None = None
    code: str | None = None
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
    as_of, rows = await load_valuations(holdings, fetch_stocks, fetch_funds)
    return {"as_of": as_of, "holdings": rows, "summary": summarize_valuations(rows)}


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
    if h.type not in {kind.value for kind in AssetType}:
        raise HTTPException(409, "旧持仓资产类型无效，请核对后再处理。")
    normalized = normalize_asset_code(h.type, h.code)
    if (body.type is not None and body.type != h.type) or (
        body.code is not None and normalize_asset_code(h.type, body.code) != normalized
    ):
        raise HTTPException(409, "编辑持仓时不能更换资产类型或代码。")
    h.code = normalized
    for k, v in body.model_dump(exclude_unset=True, exclude={"type", "code"}).items():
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
        if not any(str(value or "").strip() for value in row.values()):
            continue
        raw_code = (row.get("code") or "").strip()
        try:
            t = AssetType((row.get("type") or "").strip())
        except ValueError:
            raise HTTPException(422, f"CSV 第 {reader.line_num} 行的资产类型无效，仅支持 stock 或 fund。") from None
        if not raw_code:
            raise HTTPException(422, f"CSV 第 {reader.line_num} 行缺少资产代码。")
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
        db.flush()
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
