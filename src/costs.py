"""
Cost & tax model for TRIM / EXIT suggestions.

The number that matters to a human deciding whether to sell is what actually
lands in the bank *after* friction and tax — not the gross gain. This module is
deliberately small, pure, and exhaustively tested because a silent error here
corrupts every sell recommendation.

Friction modelled on the side being transacted now (the sell):
  - brokerage  : 0.1%  of sell value
  - STT        : 0.001% of sell value   (per brief)
  - slippage   : 0.1%  of sell value
Tax:
  - STCG       : flat 20% under Section 111A on the gain, ONLY if short-term.
                 No slab rebate / basic-exemption logic — those don't apply to
                 111A gains.

Short-term boundary: held for <= SHORT_TERM_DAYS (365) days => short-term;
strictly more than that => long-term (LTCG), which this M1 model treats as
tax-free for the net-after-costs figure (LTCG modelling is out of scope here).
Tax is computed on the GROSS gain (transfer expenses not deducted) — slightly
conservative, and documented so the choice is explicit.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import date
from typing import Optional

from . import config


def is_short_term(buy_date: date, sell_date: date) -> bool:
    """True if the holding period is short-term for §111A purposes."""
    return (sell_date - buy_date).days <= config.SHORT_TERM_DAYS


@dataclass
class CostBreakdown:
    sell_value: float       # gross proceeds before any friction/tax
    cost_basis: float       # what you originally paid
    gain: float             # sell_value - cost_basis (can be negative)
    brokerage: float
    stt: float
    slippage: float
    short_term: bool
    holding_period_known: bool  # False when buy_date is unknown (synced holdings)
    stcg_tax: float         # 0 if long-term, no gain, or holding period unknown
    total_costs: float      # brokerage + stt + slippage + stcg_tax
    net_proceeds: float     # what actually lands after all of the above
    net_pct: float          # net_proceeds vs cost_basis, as a percentage

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def compute_exit_costs(
    quantity: float,
    avg_buy_price: float,
    current_price: float,
    buy_date: Optional[date],
    sell_date: date | None = None,
) -> CostBreakdown:
    """Model the net rupees realised from selling `quantity` shares now.

    Returns a CostBreakdown; `net_proceeds` is the headline figure shown on a
    TRIM/EXIT line, and `net_pct` expresses it against the original cost basis.
    When `buy_date` is None the holding period is unknown (e.g. just synced from a
    Groww statement): STCG is NOT assumed — it's reported as unknown rather than
    silently treating the gain as short-term and over-stating tax.
    """
    sell_date = sell_date or date.today()

    sell_value = quantity * current_price
    cost_basis = quantity * avg_buy_price
    gain = sell_value - cost_basis

    brokerage = config.BROKERAGE_PCT * sell_value
    stt = config.STT_PCT * sell_value
    slippage = config.SLIPPAGE_PCT * sell_value

    holding_period_known = buy_date is not None
    short_term = is_short_term(buy_date, sell_date) if holding_period_known else False
    stcg_tax = config.STCG_RATE * gain if (holding_period_known and short_term and gain > 0) else 0.0

    total_costs = brokerage + stt + slippage + stcg_tax
    net_proceeds = sell_value - total_costs
    net_pct = ((net_proceeds - cost_basis) / cost_basis * 100.0) if cost_basis else 0.0

    return CostBreakdown(
        sell_value=round(sell_value, 2),
        cost_basis=round(cost_basis, 2),
        gain=round(gain, 2),
        brokerage=round(brokerage, 2),
        stt=round(stt, 2),
        slippage=round(slippage, 2),
        short_term=short_term,
        holding_period_known=holding_period_known,
        stcg_tax=round(stcg_tax, 2),
        total_costs=round(total_costs, 2),
        net_proceeds=round(net_proceeds, 2),
        net_pct=round(net_pct, 2),
    )
