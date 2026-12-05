"""Supported transaction directions and validation shared by every write path."""
from datetime import date
from typing import Annotated
from decimal import Decimal
from enum import Enum
from math import isfinite

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from shared.assets.types import AssetType
from shared.errors import ApplicationError


class TradeAction(str, Enum):
    BUY = "buy"
    SELL = "sell"
    DIVIDEND = "dividend"


ACTION_CONSTRAINT = "ck_transactions_supported_action"
ALLOWED_ACTIONS = ", ".join(f"'{action.value}'" for action in TradeAction)


class TransactionCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    type: AssetType
    code: str
    name: str | None = None
    action: TradeAction
    amount: float | None = Field(default=None, gt=0)
    price: float | None = Field(default=None, ge=0)
    shares: float | None = Field(default=None, ge=0)
    fee: float | None = Field(default=0, ge=0)
    date: date
    notes: str | None = None
    sync_portfolio: bool | None = False

    @field_validator("amount", "price", "shares", "fee", mode="before")
    @classmethod
    def reject_boolean_numbers(cls, value):
        if isinstance(value, bool):
            raise ValueError("交易数值不能为布尔值。")
        return value

    @model_validator(mode="after")
    def validate_action_fields(self):
        if self.action == TradeAction.DIVIDEND:
            if self.amount is None:
                raise ValueError("现金分红必须填写大于 0 的分红金额。")
            if (self.fee or 0) > self.amount:
                raise ValueError("分红费用不能超过分红金额。")
        elif self.type == "stock":
            if not self.shares or not self.price:
                raise ValueError("股票买卖必须填写大于 0 的成交股数及成交单价。")
            if not isfinite(self.shares * self.price):
                raise ValueError("股票成交金额超出可记录范围。")
            if Decimal(str(self.shares)).normalize().as_tuple().exponent < -4:
                raise ValueError("股票成交股数最多保留 4 位小数。")
        else:
            if self.amount is None:
                raise ValueError("基金买卖必须填写大于 0 的成交金额。")
            if self.shares == 0 or self.price == 0:
                raise ValueError("填写基金成交份额或净值时须大于 0。")
            if Decimal(str(self.amount)).normalize().as_tuple().exponent < -2:
                raise ValueError("基金成交金额最多保留 2 位小数。")
        return self


class TransactionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transactions: list[TransactionCreate] = Field(min_length=1, max_length=100)


class TransactionDeletionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=100)


class TransactionReversal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500)


def require_unsynced(synced: bool) -> None:
    if synced:
        raise ApplicationError(
            409,
            "已同步流水不可直接编辑或删除，避免流水与持仓不一致。",
            code="SYNCED_TRANSACTION_IMMUTABLE",
        )


def require_sync_date(trade_date: date, market_date: date) -> None:
    if trade_date != market_date:
        raise ApplicationError(409, "卖出同步仅支持北京时间当日交易。历史持仓无法核验，可仅记录流水。")
