from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from database import get_db
from features.portfolio import service
from features.portfolio.schemas import FundPeriodInput, HoldingCreate, HoldingUpdate, StockDayInput

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


@router.get("")
async def list_holdings():
    return await service.list_holdings()


@router.post("")
def create_holding(body: HoldingCreate, db: Session = Depends(get_db)):
    return service.create_holding(body, db)


@router.put("/{holding_id}")
def update_holding(holding_id: int, body: HoldingUpdate, db: Session = Depends(get_db)):
    return service.update_holding(holding_id, body, db)


@router.put("/{holding_id}/fund-period")
async def save_fund_period(holding_id: int, body: FundPeriodInput):
    return await service.save_fund_period(holding_id, body)


@router.put("/{holding_id}/stock-day")
async def save_stock_day(holding_id: int, body: StockDayInput):
    return await service.save_stock_day(holding_id, body)


@router.delete("/{holding_id}")
def delete_holding(holding_id: int, db: Session = Depends(get_db)):
    return service.delete_holding(holding_id, db)


@router.get("/export/csv")
def export_csv(db: Session = Depends(get_db)):
    return StreamingResponse(iter([service.export_csv(db)]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=holdings.csv"})


@router.post("/import")
def import_holdings(file: UploadFile = File(...), db: Session = Depends(get_db)):
    return service.import_holdings(file.file.read(service.MAX_CSV_BYTES + 1), db)


@router.post("/demo")
def seed_demo_portfolio(db: Session = Depends(get_db)):
    return service.seed_demo_portfolio(db)
