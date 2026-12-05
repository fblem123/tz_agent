from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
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


class FundCashFlow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["subscription", "redemption"]
    effective_date: date
    shares: Decimal = Field(gt=0, max_digits=20, decimal_places=6)
    amount: Decimal = Field(gt=0, max_digits=20, decimal_places=2)
    fee: Decimal = Field(ge=0, max_digits=20, decimal_places=2)


class FundPeriodInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nav_date: date
    previous_nav_date: date
    confirmed: Literal[True]
    basis: Literal["opening_amount", "closing_amount", "shares"]
    amount: Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=2)] | None = None
    opening_shares: Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=6)] | None = None
    closing_shares: Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=6)] | None = None
    flows: list[FundCashFlow] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_period(self):
        if self.previous_nav_date >= self.nav_date:
            raise ValueError("前一净值日期必须早于期末净值日期。")
        if self.basis != "shares":
            if self.amount is None or self.flows or self.opening_shares is not None or self.closing_shares is not None:
                raise ValueError("金额口径仅适用于已确认无申赎、分红及其他资金变动的期间。")
            return self
        if self.amount is not None or self.opening_shares is None or self.closing_shares is None:
            raise ValueError("份额口径须填写确认的期初和期末份额。")
        balance = self.opening_shares
        for flow in sorted(self.flows, key=lambda item: item.effective_date):
            if not self.previous_nav_date < flow.effective_date <= self.nav_date:
                raise ValueError("申赎生效日期须在对应净值期间。")
            if flow.action == "subscription":
                balance += flow.shares
            else:
                if flow.fee >= flow.amount:
                    raise ValueError("赎回费用须小于扣费前赎回金额。")
                balance -= flow.shares
                if balance < 0:
                    raise ValueError("赎回份额超过可用份额，请核对确认记录。")
        if balance != self.closing_shares:
            raise ValueError("按已确认申赎复算的期末份额与填写的期末份额不一致。")
        return self


class StockDayInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade_date: date
    opening_shares: Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=4)]
    confirmed: Literal[True]
    include_cash_dividends: bool = False
