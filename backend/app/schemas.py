"""Pydantic request/response models. These are the API's contract — they
don't touch the database directly (that's app/services/*.py).

Limits that the database already defines (NOT NULL, VARCHAR length, DECIMAL
size, CHECK ranges, DEFAULTs) are deliberately not repeated here: the routers
validate those fields with db_rules.check(), which reads them live from MySQL,
so editing database/apexwealth_schema.sql changes the API too. Only rules the
database doesn't know about (password length, BUY/SELL handling) live here."""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field, field_validator


# ---------- Auth ----------
class UserRegister(BaseModel):
    # Whether these may be left blank, and how long they may be, comes from
    # the Users table (see db_rules). A username that is given needs 3+ chars.
    username: Optional[str] = Field(default=None, min_length=3)
    # bcrypt only uses the first 72 bytes of a password, so cap it there.
    password: str = Field(min_length=6, max_length=72)
    full_name: Optional[str] = None

    @field_validator("username", "full_name", mode="before")
    @classmethod
    def blank_is_missing(cls, v):
        return v.strip() or None if isinstance(v, str) else v


class UserLogin(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    user_id: int
    username: Optional[str]
    full_name: Optional[str]
    cash_balance: Decimal
    created_at: datetime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# ---------- Market reference data ----------
class SectorOut(BaseModel):
    sector_id: int
    sector_name: str


class StockOut(BaseModel):
    stock_id: int
    ticker: str
    company_name: str
    sector_id: int
    sector_name: str
    current_price: Decimal


# ---------- Orders / Holdings ----------
class OrderCreate(BaseModel):
    stock_id: int
    # BUY/SELL is fixed by the order logic itself, not just the CHECK constraint.
    order_type: str = Field(pattern="^(BUY|SELL)$")
    quantity: int


class OrderOut(BaseModel):
    order_id: int
    user_id: int
    stock_id: int
    ticker: Optional[str] = None
    order_type: str
    quantity: int
    price_at_trade: Decimal
    status: str
    created_at: datetime
    reason: Optional[str] = None


class StockLiveOut(StockOut):
    previous_price: Decimal
    change: Decimal
    change_percent: Decimal
    window_change_percent: Decimal
    window_start: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    history: list[Decimal]


class OrderPreviewOut(BaseModel):
    warning: bool
    sector_name: str
    current_percent: Decimal
    projected_percent: Decimal
    target_percent: Optional[Decimal] = None
    tolerance_percent: Optional[Decimal] = None


class HoldingOut(BaseModel):
    holding_id: int
    stock_id: int
    ticker: str
    company_name: str
    sector_name: str
    quantity: int
    current_price: Decimal
    market_value: Decimal


class StockPerformanceOut(BaseModel):
    stock_id: int
    ticker: str
    company_name: str
    sector_name: str
    quantity: int
    shares_bought: int
    shares_sold: int
    avg_cost: Optional[Decimal] = None
    current_price: Decimal
    cost_basis: Decimal
    market_value: Decimal
    unrealized_pl: Decimal
    unrealized_pl_percent: Optional[Decimal] = None
    realized_pl: Decimal
    total_pl: Decimal


class PerformanceOut(BaseModel):
    stocks: list[StockPerformanceOut]
    total_cost_basis: Decimal
    total_market_value: Decimal
    total_unrealized_pl: Decimal
    total_unrealized_pl_percent: Optional[Decimal] = None
    total_realized_pl: Decimal
    total_pl: Decimal


# ---------- Target allocations ----------
class TargetAllocationCreate(BaseModel):
    sector_id: int
    target_percent: Optional[Decimal] = None
    tolerance_percent: Optional[Decimal] = None  # None = the column's DEFAULT


class TargetAllocationOut(BaseModel):
    target_id: int
    user_id: int
    sector_id: int
    sector_name: str
    target_percent: Decimal
    tolerance_percent: Decimal
    last_rebalanced_at: Optional[datetime]


# ---------- Portfolio summary ----------
class SectorAllocationOut(BaseModel):
    sector_id: int
    sector_name: str
    sector_value: Decimal
    current_percent: Decimal
    target_percent: Optional[Decimal] = None
    tolerance_percent: Optional[Decimal] = None
    drift_percent: Optional[Decimal] = None
    out_of_tolerance: bool = False


class PortfolioSummaryOut(BaseModel):
    cash_balance: Decimal
    holdings_value: Decimal
    total_value: Decimal
    sectors: list[SectorAllocationOut]


# ---------- Alerts ----------
class AlertOut(BaseModel):
    alert_id: int
    sector_id: int
    sector_name: str
    target_percent: Decimal
    current_percent: Decimal
    drift_percent: Decimal
    triggered_at: datetime
    seen_at: Optional[datetime] = None


class AlertsSeenIn(BaseModel):
    alert_ids: list[int] = Field(max_length=500)


# ---------- Admin ----------
class PriceUpdate(BaseModel):
    current_price: Decimal


class MarketShockIn(BaseModel):
    sector_name: str = Field(default="Energy", description="Tech, Banking or Energy")
    percent: Decimal = Field(default=Decimal("60"), gt=-95, le=1000, description="e.g. 60 = +60%, -40 = -40%")


class MarketShockOut(BaseModel):
    sector_name: str
    percent: Decimal
    stocks: list[StockOut]
    alerts_logged: int


class SuggestedTradeOut(BaseModel):
    order_type: str
    stock_id: int
    ticker: str
    company_name: str
    sector_name: str
    quantity: int
    price: Decimal
    approx_value: Decimal


class RebalanceSuggestionsOut(BaseModel):
    invested_value: Decimal
    cash_balance: Decimal
    trades: list[SuggestedTradeOut]


class RebalancedSectorOut(BaseModel):
    sector_name: str
    current_percent: Decimal
    target_percent: Decimal
    in_range: bool


class UserRebalanceOut(BaseModel):
    username: Optional[str]
    orders: list[OrderOut]
    sectors: list[RebalancedSectorOut]
