from datetime import date
from typing import Optional

from pydantic import BaseModel, ConfigDict
from shared.assets.types import AssetType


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
