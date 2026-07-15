"""
Entrypoint: the twice-daily Holdings Doctor.

    python -m src.runner morning     # 7am IST pre-market brief
    python -m src.runner evening     # 4pm IST end-of-day update (changed-only)

Pipeline per holding: fetch price/news/filings → skeptical LLM analysis →
cost/tax math for any TRIM/EXIT → log to the ledger → compose & deliver. Every
analysis is logged regardless of whether it makes it into the message. There is
deliberately no on-demand / intraday entrypoint.
"""
from __future__ import annotations
import sys
from dataclasses import dataclass
from datetime import datetime

from . import config, ledger
from .analyzer import AnalysisResult, analyze, analyze_watch, pending_thesis_result
from .costs import compute_exit_costs
from .data_sources import get_filings, get_news, get_quote
from .holdings import load_holdings
from .reporter import IST, LineItem, PortfolioSummary, compose, deliver


@dataclass
class _Row:
    item: LineItem
    changed: bool


def _run(run_type: str) -> str:
    assert run_type in ("morning", "evening")
    ledger.init_db()

    now = datetime.now(IST)
    run_dt = now.isoformat()
    run_date = now.date().isoformat()

    holdings, flagged = load_holdings(config.HOLDINGS_PATH)
    flags = [f"{f.ticker}: {f.reason}" for f in flagged]

    rows: list[_Row] = []
    invested = current = 0.0

    for h in holdings:
        quote = get_quote(h.ticker)
        price = quote.price
        h.company = quote.name  # consumed by analyzer.build_prompts
        if quote.error:
            flags.append(f"{h.ticker}: {quote.error}")

        invested += h.quantity * h.avg_buy_price
        current += h.quantity * (price if price is not None else h.avg_buy_price)
        pnl_pct = ((price - h.avg_buy_price) / h.avg_buy_price * 100.0) if price else None

        # Route the holding: ETF/MF tracked but not analysed; equity with no thesis
        # is PENDING (no LLM, no invented reason) — unless WATCH_UNTHESISED opts it
        # into a neutral, evidence-only watch; otherwise full thesis analysis.
        if not h.is_equity:
            result = AnalysisResult(ticker=h.ticker, status="PASSIVE", raw="<<passive>>",
                                    reason="ETF/MF — tracked for totals, not analysed.")
        elif h.pending_thesis and not config.WATCH_UNTHESISED:
            result = pending_thesis_result(h.ticker)
        elif h.pending_thesis:
            news = get_news(h.ticker, quote.name)
            filings = get_filings(h.ticker)
            result = analyze_watch(h, price, pnl_pct, news.items, filings.items, run_date=run_date)
        else:
            news = get_news(h.ticker, quote.name)
            filings = get_filings(h.ticker)
            result = analyze(h, price, pnl_pct, news.items, filings.items, run_date=run_date)

        # Read the prior status for today BEFORE inserting this run's row, so the
        # evening run can tell what changed since the morning.
        prior = ledger.latest_status(h.ticker, run_date)
        ledger.log_analysis(run_dt, run_type, price, result)

        net_after, net_note = None, ""
        if result.status in ("TRIM", "EXIT") and price is not None:
            cb = compute_exit_costs(h.quantity, h.avg_buy_price, price, h.buy_date)
            net_after = cb.net_proceeds
            if not cb.holding_period_known:
                net_note = "excl. STCG — buy date unknown"

        item = LineItem(
            ticker=h.ticker, status=result.status, price=price, pnl_pct=pnl_pct,
            reason=result.reason, urgency=result.urgency, risks=result.risks,
            net_after=net_after, net_note=net_note,
            credibility_flag=result.credibility_flag, passive=not h.is_equity,
            watch_mode=result.watch_mode,
        )
        # Passive holdings never drive the evening "what changed" filter.
        changed = h.is_equity and (
            (prior is None) or (result.status != prior) or (result.urgency == "HIGH"))
        rows.append(_Row(item=item, changed=changed))

    summary = PortfolioSummary(n=len(holdings), invested=invested, current=current)
    if run_type == "morning":
        msg_items = [r.item for r in rows]
    else:  # evening: only what changed since this morning
        msg_items = [r.item for r in rows if r.changed]

    text = compose(run_type, summary, msg_items, flags)
    deliver(text, subject=f"Portfolio Doctor — {run_type.capitalize()}")
    print(f"[runner] {run_type} done: {len(holdings)} holdings analyzed, "
          f"{len(msg_items)} in message, {len(flags)} flag(s). DB: {config.DB_PATH}")
    return text


def morning() -> str:
    return _run("morning")


def evening() -> str:
    return _run("evening")


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 1 or argv[0] not in ("morning", "evening"):
        print("usage: python -m src.runner {morning|evening}", file=sys.stderr)
        return 2
    _run(argv[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
