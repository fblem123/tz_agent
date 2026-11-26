import csv
import io
from datetime import date, datetime
from math import isfinite
from typing import Optional

import chardet
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from database import get_db, read_rows
from models import Holding
from services.asset_types import AssetType
from services.asset_writes import lock_asset, require_code, write_assets
from services.codes import normalize_asset_code
from services.fund import fetch_funds
from services.market import fetch_stocks
from services.valuation import load_valuations, summarize_valuations

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])
MAX_CSV_BYTES = 10 * 1024 * 1024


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
async def list_holdings():
    holdings = await read_rows(select(Holding))
    as_of, rows = await load_valuations(holdings, fetch_stocks, fetch_funds)
    return {"as_of": as_of, "holdings": rows, "summary": summarize_valuations(rows)}


@router.post("")
def create_holding(body: HoldingCreate, db: Session = Depends(get_db)):
    if not body.code.strip():
        raise HTTPException(400, "代码不能为空")
    code = require_code(body.type, body.code)
    message = "该持仓已存在，请直接编辑现有记录"
    with write_assets(db, "holdings", 400, message):
        lock_asset(db, body.type, code)
        if db.query(Holding).filter_by(type=body.type, code=code).first():
            raise HTTPException(400, message)
        h = Holding(**(body.model_dump() | {"code": code}))
        db.add(h)
    db.refresh(h)
    return h


@router.put("/{holding_id}")
def update_holding(holding_id: int, body: HoldingUpdate, db: Session = Depends(get_db)):
    with write_assets(db, "holdings", 409, "规范化后的持仓代码已存在。"):
        h = db.query(Holding).filter(Holding.id == holding_id).first()
        if not h:
            raise HTTPException(404, "持仓不存在")
        if h.type not in {kind.value for kind in AssetType}:
            raise HTTPException(409, "旧持仓资产类型无效，请核对后再处理。")
        normalized = require_code(h.type, h.code)
        if (body.type is not None and body.type != h.type) or (
            body.code is not None and require_code(h.type, body.code) != normalized
        ):
            raise HTTPException(409, "编辑持仓时不能更换资产类型或代码。")
        lock_asset(db, h.type, normalized)
        h = db.query(Holding).filter_by(id=holding_id).populate_existing().with_for_update().first()
        if not h:
            raise HTTPException(404, "持仓不存在")
        h.code = normalized
        for k, v in body.model_dump(exclude_unset=True, exclude={"type", "code"}).items():
            setattr(h, k, v)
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


def _csv_rows(content: bytes):
    reader = csv.DictReader(io.StringIO(_decode_csv_bytes(content)), strict=True)
    try:
        fields = reader.fieldnames or []
        if not {"type", "code"}.issubset(fields) or len(fields) != len(set(fields)):
            raise HTTPException(422, "CSV 表头须包含 type 和 code，且列名不能重复。")
        for row in reader:
            yield reader.line_num, row
    except csv.Error:
        raise HTTPException(422, f"CSV 第 {reader.reader.line_num} 行的格式无效。") from None


@router.post("/import")
def import_holdings(file: UploadFile = File(...), db: Session = Depends(get_db)):
    content = file.file.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        raise HTTPException(413, "CSV 文件不能超过 10 MiB。")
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
        raise HTTPException(422, f"CSV 第 {line} 行的 {field} 必须是有限数值。")

    parsed = []
    for line, row in _csv_rows(content):
        if not any(str(value or "").strip() for value in row.values()):
            continue
        if any(value.strip() for value in row.get(None, [])):
            raise HTTPException(422, f"CSV 第 {line} 行的数据列多于表头。")
        raw_code = (row.get("code") or "").strip()
        try:
            t = AssetType((row.get("type") or "").strip())
        except ValueError:
            raise HTTPException(422, f"CSV 第 {line} 行的资产类型无效，仅支持 stock 或 fund。") from None
        if not raw_code:
            raise HTTPException(422, f"CSV 第 {line} 行缺少资产代码。")
        code = require_code(t, raw_code, detail=f"CSV 第 {line} 行的资产代码无效或无法确定市场。")
        holding_amount = number(row.get("holding_amount"), "holding_amount", line)
        yield_rate = number(row.get("yield_rate"), "yield_rate", line)
        shares = number(row.get("shares"), "shares", line)
        cost_price = number(row.get("cost_price"), "cost_price", line)
        date_text = (row.get("buy_date") or "").strip()
        buy_date = _parse_date_str(date_text)
        if date_text and buy_date is None:
            raise HTTPException(422, f"CSV 第 {line} 行的买入日期无效。")
        name = (row.get("name") or "").strip() or None
        if len(code) > 20 or len(name or "") > 100:
            raise HTTPException(422, f"CSV 第 {line} 行的资产代码或名称过长。")

        parsed.append({"type": t, "code": code, "name": name, "holding_amount": holding_amount,
                       "yield_rate": yield_rate, "shares": shares, "cost_price": cost_price, "buy_date": buy_date})

    with write_assets(db, "holdings", 409, "CSV 导入与现有持仓冲突，整批已回滚。"):
        for kind, code in sorted({(row["type"], row["code"]) for row in parsed}):
            lock_asset(db, kind, code)
        for row in parsed:
            exists = db.query(Holding).filter_by(type=row["type"], code=row["code"]).with_for_update().first()
            if exists:
                for field, value in row.items():
                    if field not in {"type", "code"} and value is not None:
                        setattr(exists, field, value)
                updated += 1
            else:
                db.add(Holding(**row))
                added += 1
            db.flush()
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
    with write_assets(db, "holdings", 409, "示例持仓与现有记录冲突。"):
        for item in sorted(samples, key=lambda row: (row["type"], row["code"])):
            code = require_code(item["type"], item["code"])
            lock_asset(db, item["type"], code)
            if not db.query(Holding).filter_by(type=item["type"], code=code).first():
                db.add(Holding(**(item | {"code": code})))
                added += 1
    return {"added": added}
