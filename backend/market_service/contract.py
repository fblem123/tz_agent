"""Version-one contract shared by the market service and the ledger client."""
from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, model_validator

from shared.assets.codes import normalize_fund_code, normalize_stock_code

MAX_KEYS = 200


class Operation(StrEnum):
    STOCKS = "stocks"
    FUNDS = "funds"
    INDICES = "indices"
    STOCK_SEARCH = "stock_search"
    FUND_SEARCH = "fund_search"
    KLINE = "kline"
    FUND_HISTORY = "fund_history"
    FUND_FLOW = "fund_flow"
    SCREEN = "screen"


Quotes = {Operation.STOCKS: normalize_stock_code, Operation.FUNDS: normalize_fund_code}
CodeQueries = {
    Operation.KLINE: normalize_stock_code,
    Operation.FUND_HISTORY: normalize_fund_code,
    Operation.FUND_FLOW: normalize_fund_code,
}
SearchQueries = {Operation.STOCK_SEARCH, Operation.FUND_SEARCH}


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Operation
    keys: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list, max_length=MAX_KEYS)
    limit: int | None = Field(default=None, ge=1, le=250)
    page: int | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="after")
    def validate_parameters(self):
        op = self.operation
        if op in Quotes:
            if not self.keys:
                raise ValueError("quote queries require at least one code")
        elif op in CodeQueries or op in SearchQueries:
            if len(self.keys) != 1:
                raise ValueError("query requires exactly one code or keyword")
        elif self.keys:
            raise ValueError("query does not accept keys")
        normalize = Quotes.get(op) or CodeQueries.get(op)
        if normalize:
            self.keys = list(dict.fromkeys(normalize(code) for code in self.keys))
            if not all(self.keys):
                raise ValueError("invalid asset code")
        if op in SearchQueries:
            self.keys = [self.keys[0].strip()]
            if not self.keys[0]:
                raise ValueError("search keyword is empty")
        if op not in {Operation.KLINE, Operation.FUND_HISTORY, Operation.SCREEN} and self.limit is not None:
            raise ValueError("query does not accept limit")
        if self.page is not None and op != Operation.SCREEN:
            raise ValueError("query does not accept page")
        return self


class Snapshot(BaseModel):
    source: str
    fetched_at: AwareDatetime
    value: JsonValue


class QueryResult(BaseModel):
    records: dict[str, Snapshot]
    stale: list[str]
    missing: list[str]
