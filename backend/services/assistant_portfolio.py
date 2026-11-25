"""Read-only tools for the application's single-owner portfolio ledger."""
import asyncio
import json
import math
import os
from collections import defaultdict
from pathlib import Path

from sqlalchemy import select

from database import workspace_id, workspace_session
from models import Holding
from services.assistant_model import QueryIntent
from services.fund import fetch_funds
from services.market import fetch_stocks
from services.valuation import QUOTE_MAX_AGE, load_valuations

MAX_HOLDINGS = 200
MAX_ROWS = 20


class PortfolioError(Exception):
    pass


def load_industries():
    path = os.getenv("AI_INDUSTRY_MAP_PATH")
    if not path:
        return {}
    try:
        with Path(path).open("rb") as file:
            data = json.loads(file.read(1048577))
        if not isinstance(data, dict) or any(
            not isinstance(value, str) or not value.strip() or len(value) > 80
            for value in data.values()
        ):
            return {}
        return data
    except (OSError, ValueError):
        return {}


def _holdings(asset_type):
    query = select(Holding)
    if asset_type != "all":
        query = query.where(Holding.type == asset_type)
    with workspace_session() as db:
        return db.scalars(query.order_by(Holding.id).limit(MAX_HOLDINGS + 1)).all()


async def query_portfolio(intent: QueryIntent, owner: str, industries: dict):
    if owner != (workspace_id.get() or "owner"):
        raise PermissionError()
    if intent.operation == "unsupported":
        return {"message": "支持仓位占比排行、缺失或过旧行情查询和行业汇总。该问题涉及的指标或操作暂不支持。", "rows": []}

    snapshot = await portfolio_snapshot(industries)
    return summarize_portfolio(intent, snapshot)


async def portfolio_snapshot(industries: dict, asset_type: str = "all"):
    holdings = await asyncio.to_thread(_holdings, asset_type)
    if len(holdings) > MAX_HOLDINGS:
        raise PortfolioError("持仓超过助手单次可查询的数量上限（200 条）。")
    as_of, rows = await load_valuations(holdings, fetch_stocks, fetch_funds)
    for row in rows:
        row["code"] = row["code"][:32]
        row["name"] = row["name"][:100]
        row["value"] = row.pop("current_value")
        row["industry"] = industries.get(f"{row['type']}:{row['code']}")
        if not row["industry"]:
            row["missing_fields"].append("industry")
    return {"as_of": as_of, "rows": rows}


def summarize_portfolio(intent: QueryIntent, snapshot: dict):
    rows = [dict(row) for row in snapshot["rows"]]
    if intent.operation != "industry_summary":
        for row in rows:
            row["missing_fields"] = [field for field in row["missing_fields"] if field != "industry"]
    valued = [row for row in rows if row["value"] is not None]
    total = sum(row["value"] for row in valued)
    if not math.isfinite(total):
        raise PortfolioError("持仓金额超出助手可计算的范围。")

    def weight(value):
        return round(value / total * 100, 2) if total > 0 else None

    quote_coverage = []
    for kind, source in (("stock", "腾讯股票行情"), ("fund", "腾讯基金净值")):
        observations = [row["quote_time"] for row in rows if row["type"] == kind and row["quote_time"]]
        if any(row["type"] == kind for row in rows):
            quote_coverage.append({
                "source": source, "oldest": min(observations, default=None),
                "newest": max(observations, default=None),
            })

    result = {
        "as_of": snapshot["as_of"],
        "operation": intent.operation,
        "quote_coverage": quote_coverage,
        "quote_max_age_hours": int(QUOTE_MAX_AGE.total_seconds() / 3600),
        "unvalued_count": len(rows) - len(valued),
        "valuation_total": round(total, 2) if valued or not rows else None,
        "missing_field_counts": {
            field: sum(field in row["missing_fields"] for row in rows)
            for field in sorted({field for row in rows for field in row["missing_fields"]})
        },
    }
    if intent.explanation_focus == "data_coverage":
        unavailable = sum(row["quote_status"] != "available" for row in rows)
        result["explanation"] = f"{len(rows)} 个持仓中有 {unavailable} 个行情缺失或过旧。"
    if intent.operation == "missing_quotes":
        matched = [row for row in rows if row["quote_status"] != "available"]
        result.update(message="列出缺少价格、净值、时间，或超过 96 小时的行情。基金按净值日期结束计算，未按交易日历调整。",
                      rows=matched[:MAX_ROWS], matched_count=len(matched))
        return result

    if intent.operation == "industry_summary":
        groups = defaultdict(list)
        for row in rows:
            groups[row["industry"]].append(row)
        grouped = []
        for industry, members in groups.items():
            amounts = [row["value"] for row in members if row["value"] is not None]
            amount = sum(amounts)
            grouped.append({
                "industry": industry, "holdings": len(members),
                "unvalued_count": len(members) - len(amounts),
                "value": round(amount, 2) if amounts else None,
                "weight_pct": weight(amount) if amounts else None,
            })
        # Sort on the underlying market value before rounding it for presentation.
        grouped.sort(key=lambda row: (
            -sum(member["value"] or 0 for member in groups[row["industry"]]), row["industry"] or "",
        ))
        result.update(rows=grouped[:MAX_ROWS], matched_count=len(grouped),
                      message="按配置的行业分类汇总，缺少分类的持仓归入未分类。基金成分行业敞口暂不支持。")
    else:
        valued.sort(key=lambda row: (-row["value"], row["code"]))
        for row in valued[:intent.limit]:
            row["weight_pct"] = weight(row["value"])
            row["value"] = round(row["value"], 2)
        result.update(rows=valued[:intent.limit], matched_count=len(valued),
                      message="按可估值仓位的金额占比排序。")
    if intent.explanation_focus == "valuation_basis":
        result["explanation"] = f"占比分母包含 {len(valued)} 个可估值持仓，另有 {len(rows) - len(valued)} 个持仓无法估值。"
    result["valuation_basis"] = "股票使用有效行情与股数计算；基金有有效净值时采用账本登记金额。暂缺估值的仓位不计入占比分母。"
    return result
