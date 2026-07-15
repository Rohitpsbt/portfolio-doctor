"""
Message composition + delivery.

Composes the brief's exact Markdown layout, then delivers via the Telegram Bot
API (primary) and, if EMAIL_ENABLED, via SMTP (optional secondary sink). DRY_RUN
prints the message instead of sending — used to verify the pipeline without
spamming the channel. Plain text (no markdown control chars) keeps LLM-written
reasons from ever breaking a send.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import config

DIVIDER = "━━━━━━━━━━━━━━━━"
IST = timezone(timedelta(hours=5, minutes=30))

_STATUS_EMOJI = {"HOLD": "🟢", "TRIM": "🟡", "EXIT": "🔴", "ADD-MORE": "🔵",
                 "PENDING_THESIS": "⏳"}
# Most-urgent first within the message body.
_STATUS_ORDER = {"EXIT": 0, "TRIM": 1, "ADD-MORE": 2, "HOLD": 3, "PENDING_THESIS": 4}


@dataclass
class PortfolioSummary:
    n: int
    invested: float
    current: float

    @property
    def pnl_pct(self) -> float:
        return ((self.current - self.invested) / self.invested * 100.0) if self.invested else 0.0


@dataclass
class LineItem:
    ticker: str
    status: str
    price: float | None
    pnl_pct: float | None
    reason: str
    urgency: str = "LOW"
    risks: list[str] = field(default_factory=list)
    net_after: float | None = None   # net rupees after costs/tax (TRIM/EXIT only)
    net_note: str = ""               # e.g. "excl. STCG — buy date unknown"
    credibility_flag: str = "NEUTRAL"
    passive: bool = False            # ETF/MF — shown in its own section, no status
    watch_mode: bool = False         # analysed with no stated thesis (neutral watch)


def _now_ist() -> str:
    return datetime.now(IST).strftime("%a %d %b %Y, %H:%M")


def _money(x: float | None) -> str:
    return f"₹{x:,.2f}" if x is not None else "₹—"


def _pct(x: float | None) -> str:
    return f"{x:+.2f}%" if x is not None else "—"


def compose(run_type: str, summary: PortfolioSummary,
            items: list[LineItem], flags: list[str] | None = None) -> str:
    title = "Morning Brief" if run_type == "morning" else "End-of-Day Update"
    flags = flags or []

    out = [
        f"📊 Portfolio Doctor — {title}",
        f"🕘 {_now_ist()} IST",
        "",
        (f"Portfolio: {summary.n} holdings, total invested {_money(summary.invested)}, "
         f"current {_money(summary.current)}, P&L {_pct(summary.pnl_pct)}"),
        "",
        DIVIDER,
    ]

    active = [i for i in items if not i.passive]
    passive = [i for i in items if i.passive]

    actionable = [i for i in active if i.status not in ("HOLD", "PENDING_THESIS")]
    if not active:
        # Evening run where nothing changed (among analysable holdings).
        out.append("✅ No action today on any holding.")
    else:
        if not actionable:
            out.append("✅ No action today on any holding.")
            out.append("")
        for item in sorted(active, key=lambda i: (_STATUS_ORDER.get(i.status, 9), i.ticker)):
            out.extend(_format_item(item))
            out.append("")

    # Passive holdings (ETF/MF): tracked for totals, not LLM-analysed — price/P&L only.
    if passive:
        out.append(DIVIDER)
        out.append("📦 Passive holdings (tracked, not analysed)")
        for item in sorted(passive, key=lambda i: i.ticker):
            out.append(f"   {item.ticker}  {_money(item.price)} ({_pct(item.pnl_pct)})")

    out.append(DIVIDER)

    watch = list(flags)
    for item in active:
        for r in item.risks:
            watch.append(f"{item.ticker}: {r}")
    if watch:
        out.append("🔍 Watch")
        out.extend(f"   - {w}" for w in watch)

    return "\n".join(out).rstrip()


def _format_item(item: LineItem) -> list[str]:
    emoji = _STATUS_EMOJI.get(item.status, "⚪")
    head = f"{emoji} {item.status}  {item.ticker}  {_money(item.price)} ({_pct(item.pnl_pct)})"
    lines = [head]
    if item.status == "EXIT" and item.urgency in ("MEDIUM", "HIGH"):
        lines.append(f"   ⚠ {item.urgency} urgency")
    if item.watch_mode:
        lines.append("   (no stated thesis — neutral watch)")
    lines.append(f"   {item.reason}")
    if item.status in ("TRIM", "EXIT") and item.net_after is not None:
        note = f" ({item.net_note})" if item.net_note else ""
        lines.append(f"   Net after costs/tax: {_money(item.net_after)}{note}")
    return lines


# --------------------------------------------------------------------------- #
# Delivery
# --------------------------------------------------------------------------- #
def deliver(text: str, subject: str = "Portfolio Doctor") -> None:
    """Route a composed message to the configured sinks. Honours DRY_RUN."""
    if config.DRY_RUN:
        print("[DRY_RUN] message not sent — would deliver:\n")
        print(text)
        return

    ok, err = send_telegram(text)
    if not ok:
        print(f"[reporter] Telegram delivery failed: {err}")

    if config.EMAIL_ENABLED:
        eok, eerr = send_email(subject, text)
        if not eok:
            print(f"[reporter] Email delivery failed: {eerr}")


def send_telegram(text: str) -> tuple[bool, str | None]:
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        return False, "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set"
    try:
        import requests
        url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(url, timeout=config.HTTP_TIMEOUT, data={
            "chat_id": config.TELEGRAM_CHAT_ID,
            "text": text,
            "disable_web_page_preview": True,
        })
        r.raise_for_status()
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def send_email(subject: str, text: str) -> tuple[bool, str | None]:
    if not (config.SMTP_USER and config.SMTP_PASS and config.EMAIL_TO):
        return False, "SMTP_USER / SMTP_PASS / EMAIL_TO not set"
    try:
        import smtplib
        from email.mime.text import MIMEText
        msg = MIMEText(text, _charset="utf-8")
        msg["Subject"] = subject
        msg["From"] = config.EMAIL_FROM
        msg["To"] = config.EMAIL_TO
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=config.HTTP_TIMEOUT) as s:
            s.starttls()
            s.login(config.SMTP_USER, config.SMTP_PASS)
            s.sendmail(config.EMAIL_FROM, [config.EMAIL_TO], msg.as_string())
        return True, None
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
