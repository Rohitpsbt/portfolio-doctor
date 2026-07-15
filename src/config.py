"""
Central configuration for Portfolio Doctor.

Loads secrets from a `.env` in the project root (no dependency), exposes the
₹0-stack settings, the locked-in LLM model, the cost/tax rates, and the local
file paths. Everything that reads the environment imports from here.
"""
from __future__ import annotations
import os

# Project root = the directory that contains src/ (where .env and the DB live).
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_dotenv(path: str | None = None) -> None:
    """Minimal .env loader (no dependency). Reads KEY=VALUE lines from a .env in
    the project root so API keys persist in a file instead of a shell session.
    Real environment variables always win (we never overwrite them). .env is
    git-ignored — keep your keys out of version control."""
    path = path or os.path.join(PROJECT_ROOT, ".env")
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


# Load .env BEFORE anything below reads os.getenv.
_load_dotenv()


def _env_flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Data source — yfinance uses Yahoo suffixes: ".NS" for NSE.
# ---------------------------------------------------------------------------
EXCHANGE_SUFFIX = ".NS"

# A few holdings don't resolve on Yahoo under their NSE ".NS" symbol (BSE-only
# listings on Yahoo). Map the NSE symbol -> the Yahoo ticker that actually returns
# a price. The NSE symbol stays the identity everywhere else (news, filings, ledger);
# only the price lookup uses the override. Verify the target resolves on Yahoo.
YF_SYMBOL_OVERRIDES = {
    "LADDERUP": "530577.BO",   # Ladderup Finance — no NSE feed on Yahoo; BSE scrip 530577
}


def ticker_to_yf(symbol: str) -> str:
    """RELIANCE -> RELIANCE.NS. Honour explicit overrides; leave already-suffixed
    symbols untouched."""
    override = YF_SYMBOL_OVERRIDES.get(symbol.upper())
    if override:
        return override
    return symbol if "." in symbol else f"{symbol}{EXCHANGE_SUFFIX}"


# ---------------------------------------------------------------------------
# LLM — Groq free tier. Model is brief-locked to llama-3.1-8b-instant.
# ---------------------------------------------------------------------------
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_MODEL = "llama-3.1-8b-instant"

# Unthesised holdings: default behaviour is PENDING_THESIS (no LLM call — the human
# must supply a reason). Opt in to WATCH_UNTHESISED to instead run a neutral,
# evidence-only "watch" that never invents a thesis (see analyzer.analyze_watch).
WATCH_UNTHESISED = _env_flag("WATCH_UNTHESISED", False)

# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

EMAIL_ENABLED = _env_flag("EMAIL_ENABLED", False)
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
EMAIL_FROM = os.getenv("EMAIL_FROM") or SMTP_USER
EMAIL_TO = os.getenv("EMAIL_TO")

# DRY_RUN prints the composed message instead of sending it (safe verification).
DRY_RUN = _env_flag("DRY_RUN", False)

# ---------------------------------------------------------------------------
# Cost / tax model (see costs.py). Rates are fractions, not percents.
# ---------------------------------------------------------------------------
BROKERAGE_PCT = 0.001     # 0.1% on the transacted side
STT_PCT = 0.00001         # 0.001% per brief
SLIPPAGE_PCT = 0.001      # 0.1% assumed slippage
STCG_RATE = 0.20          # flat 20% under Section 111A on short-term gains
SHORT_TERM_DAYS = 365     # held for <= this many days => short-term (else LTCG)

# ---------------------------------------------------------------------------
# Local file paths & network timeouts
# ---------------------------------------------------------------------------
HOLDINGS_PATH = os.getenv("HOLDINGS_PATH", os.path.join(PROJECT_ROOT, "holdings.csv"))
ARCHIVE_PATH = os.getenv("ARCHIVE_PATH", os.path.join(PROJECT_ROOT, "holdings_archive.csv"))
DB_PATH = os.getenv("DB_PATH", os.path.join(PROJECT_ROOT, "portfolio_doctor.db"))
CACHE_PATH = os.getenv("LLM_CACHE_PATH", os.path.join(PROJECT_ROOT, ".llm_cache.json"))
LLM_CACHE_ENABLED = _env_flag("LLM_CACHE", True)

# Groww-sync (M1.5): ISIN→symbol map and the pending-unknown queue used by the bot.
DATA_DIR = os.getenv("DATA_DIR", os.path.join(PROJECT_ROOT, "data"))
ISIN_MAP_PATH = os.getenv("ISIN_MAP_PATH", os.path.join(DATA_DIR, "isin_map.json"))
PENDING_PATH = os.getenv("PENDING_PATH", os.path.join(DATA_DIR, "pending_unknown.json"))
BOT_OFFSET_PATH = os.getenv("BOT_OFFSET_PATH", os.path.join(DATA_DIR, "bot_offset.json"))
STATEMENT_PATTERN = "Stocks_Holdings_Statement_"  # expected uploaded filename prefix

HTTP_TIMEOUT = 15         # seconds, per network call
NEWS_LOOKBACK_HOURS = 24  # brief: last 24h headlines
