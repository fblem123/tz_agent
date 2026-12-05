from sqlalchemy import Column, Integer, String, Float, Index, Date, DateTime, JSON, Text, CheckConstraint, UniqueConstraint, ForeignKey
from sqlalchemy.sql import func
from database import Base
from shared.assets.types import ASSET_TYPE_VALUES
from features.transactions.rules import ACTION_CONSTRAINT, ALLOWED_ACTIONS


def asset_constraints(table):
    pg_code = "(type = 'stock' AND code ~ '^(sh|sz|bj)[0-9]{6}$') OR (type = 'fund' AND code ~ '^[0-9]{6}$')"
    digits = "[0-9]" * 6
    sqlite_code = (
        f"(type = 'stock' AND substr(code, 1, 2) IN ('sh','sz','bj') AND substr(code, 3) GLOB '{digits}')"
        f" OR (type = 'fund' AND code GLOB '{digits}')"
    )
    return (
        CheckConstraint(f"type IN ({ASSET_TYPE_VALUES})", name=f"ck_{table}_asset_type"),
        CheckConstraint(pg_code, name=f"ck_{table}_canonical_code").ddl_if(dialect="postgresql"),
        CheckConstraint(sqlite_code, name=f"ck_{table}_canonical_code").ddl_if(dialect="sqlite"),
        UniqueConstraint("type", "code", name=f"uq_{table}_type_code"),
    )


class Holding(Base):
    __tablename__ = "holdings"
    __table_args__ = asset_constraints("holdings")

    id = Column(Integer, primary_key=True, index=True)
    type = Column(String(10), nullable=False)   # 'stock' | 'fund'
    code = Column(String(20), nullable=False)
    name = Column(String(100))
    # 基金字段
    holding_amount = Column(Float)   # 持有金额（元）
    yield_rate = Column(Float)       # 持有收益率（%）
    # 股票字段
    shares = Column(Float)           # 持有股数
    cost_price = Column(Float)       # 成本价
    buy_date = Column(Date)          # 买入日期（股票用，决定当日盈亏基准）
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class FundPeriod(Base):
    __tablename__ = "fund_periods"

    holding_id = Column(Integer, primary_key=True)
    nav_date = Column(Date, primary_key=True)
    previous_nav_date = Column(Date, nullable=False)
    code = Column(String(20), nullable=False)
    nav = Column(String(32), nullable=False)
    previous_nav = Column(String(32), nullable=False)
    evidence = Column(JSON, nullable=False)


class StockDay(Base):
    __tablename__ = "stock_days"

    holding_id = Column(Integer, primary_key=True)
    trade_date = Column(Date, primary_key=True)
    code = Column(String(20), nullable=False)
    opening_shares = Column(String(32), nullable=False)
    previous_close = Column(String(32), nullable=False)
    confirmed_quote_time = Column(String(14), nullable=False)
    trade_digest = Column(String(64), nullable=False)
    include_cash_dividends = Column(Integer, nullable=False)


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint(f"action IN ({ALLOWED_ACTIONS})", name=ACTION_CONSTRAINT),
        CheckConstraint(f"type IN ({ASSET_TYPE_VALUES})", name="ck_transactions_asset_type"),
    )

    id = Column(Integer, primary_key=True, index=True)
    type = Column(String(10), nullable=False)    # 'stock' | 'fund'
    code = Column(String(20), nullable=False)
    name = Column(String(100))
    action = Column(String(20), nullable=False)  # 'buy' | 'sell' | 'dividend'
    amount = Column(Float)    # 交易金额（元）
    price = Column(Float)     # 价格/净值
    shares = Column(Float)    # 份额
    fee = Column(Float, default=0)
    date = Column(Date, nullable=False)
    notes = Column(Text)
    sync_portfolio = Column(Integer, default=0)   # 是否已同步持仓
    created_at = Column(DateTime, server_default=func.now())


class WatchItem(Base):
    __tablename__ = "watchlist"
    __table_args__ = asset_constraints("watchlist")

    id = Column(Integer, primary_key=True, index=True)
    type = Column(String(10), nullable=False)   # 'stock' | 'fund'
    code = Column(String(20), nullable=False)
    name = Column(String(100))
    added_at = Column(DateTime, server_default=func.now())


class StrategyPreset(Base):
    __tablename__ = "strategy_presets"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50))
    settings = Column(Text)    # JSON string
    created_at = Column(DateTime, server_default=func.now())


class TransactionRequest(Base):
    __tablename__ = "transaction_requests"

    account_id = Column(String(80), primary_key=True)
    request_id = Column(String(36), primary_key=True)
    fingerprint = Column(String(64), nullable=False)
    response = Column(JSON, nullable=True)


class TradeLedgerEvent(Base):
    __tablename__ = "trade_ledger_events"
    __table_args__ = (
        UniqueConstraint("transaction_id", "operation"),
        CheckConstraint("operation IN ('apply', 'reverse')", name="ck_trade_ledger_operation"),
        Index("ix_trade_ledger_asset", "type", "code", "id"),
        Index("ix_trade_ledger_segment", "segment", "id"),
    )

    id = Column(Integer, primary_key=True)
    transaction_id = Column(Integer, nullable=False)
    operation = Column(String(10), nullable=False)
    type = Column(String(10), nullable=False)
    code = Column(String(20), nullable=False)
    segment = Column(String(36), nullable=False)
    before = Column(JSON, nullable=False)
    after = Column(JSON, nullable=False)
    realized_profit = Column(String(80), nullable=False)
    actor = Column(String(80))
    reason = Column(String(500))
    request_id = Column(String(36), unique=True)
    audit = Column(JSON)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AssistantTurn(Base):
    __tablename__ = "assistant_turns"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(String(36), nullable=False, index=True)
    question = Column(Text, nullable=False)
    result = Column(JSON, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)



class AssistantDocument(Base):
    __tablename__ = "assistant_documents"
    __table_args__ = (UniqueConstraint("digest", name="uq_assistant_documents_digest"),)

    id = Column(String(36), primary_key=True)
    title = Column(String(160), nullable=False)
    filename = Column(String(160), nullable=False)
    content = Column(Text, nullable=False)
    digest = Column(String(64), nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class AssistantChunk(Base):
    __tablename__ = "assistant_chunks"
    __table_args__ = (UniqueConstraint("document_id", "ordinal", name="uq_assistant_chunks_ordinal"),)

    id = Column(Integer, primary_key=True)
    document_id = Column(String(36), ForeignKey("assistant_documents.id", ondelete="CASCADE"), nullable=False)
    ordinal = Column(Integer, nullable=False)
    heading = Column(Text, nullable=False)
    start_line = Column(Integer, nullable=False)
    end_line = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    terms = Column(Text, nullable=False)
