from typing import Dict, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, FiniteFloat
from sqlalchemy.orm import Session

from database import get_db
from features.strategy import service
from features.strategy.ranking import DEFAULT_ALGORITHM, RankingAlgorithm, algorithm_catalog

router = APIRouter(prefix="/api/strategy", tags=["strategy"])

class PresetCreate(BaseModel):
    name: str
    settings: Dict[str, Optional[float]]


@router.get("/algorithms")
def list_algorithms():
    return algorithm_catalog()


@router.get("/screen")
async def screen_stocks(
    pe_max: FiniteFloat | None = Query(None),
    pb_max: FiniteFloat | None = Query(None),
    roe_min: FiniteFloat | None = Query(None),
    change_min: FiniteFloat | None = Query(None),
    change_max: FiniteFloat | None = Query(None),
    market_cap_min: FiniteFloat | None = Query(None),
    market_cap_max: FiniteFloat | None = Query(None),
    turnover_min: FiniteFloat | None = Query(None),
    turnover_max: FiniteFloat | None = Query(None),
    vol_ratio_min: FiniteFloat | None = Query(None),
    algorithm: RankingAlgorithm = DEFAULT_ALGORITHM,
):
    return await service.screen_stocks(algorithm, pe_max, pb_max, roe_min, change_min, change_max,
                                       market_cap_min, market_cap_max, turnover_min, turnover_max, vol_ratio_min)


@router.get("/daily")
async def daily_recommendations(algorithm: RankingAlgorithm = DEFAULT_ALGORITHM):
    return await service.daily_recommendations(algorithm)


@router.get("/presets")
def list_presets(db: Session = Depends(get_db)):
    return service.list_presets(db)



@router.post("/presets")
def create_preset(body: PresetCreate, db: Session = Depends(get_db)):
    return service.create_preset(body, db)



@router.delete("/presets/{preset_id}")
def delete_preset(preset_id: int, db: Session = Depends(get_db)):
    return service.delete_preset(preset_id, db)
