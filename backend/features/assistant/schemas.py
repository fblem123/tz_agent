from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class QueryIntent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    operation: Literal["top_weights", "missing_quotes", "industry_summary", "unsupported"]
    limit: Annotated[int, Field(ge=1, le=20)] | None
    explanation_focus: Literal["answer", "valuation_basis", "data_coverage"]
