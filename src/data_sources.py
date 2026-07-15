"""
Free data sources, one defensive function each. The cardinal rule: a source
that fails returns an empty/neutral result with a reason — it never raises and
never aborts the run. Partial data is normal on a ₹0 stack.

  - get_quote(ticker)   : current price + company name via yfinance
  - get_news(...)       : last-24h headlines via Google News RSS (free, no key)
  - get_filings(ticker) : latest NSE corporate announcements (public endpoint)
"""
from __future__ import annotations
import re
import ssl
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import config

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# Stock macOS Python often isn't wired to the system trust store, so the default
# SSL context throws CERTIFICATE_VERIFY_FAILED and silently kills the news feed.
# certifi ships transitively with yfinance/requests.
try:
    import certifi
    _SSL_CTX: ssl.SSLContext | None = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _SSL_CTX = None


@dataclass
class Quote:
    ticker: str
    name: str = ""
    price: float | None = None
    error: str | None = None


@dataclass
class SourceResult:
    """Headlines or filings plus a non-fatal error reason if the source failed."""
    items: list[str] = field(default_factory=list)
    error: str | None = None


# --------------------------------------------------------------------------- #
# yfinance: current price + company name
# --------------------------------------------------------------------------- #
def get_quote(ticker: str) -> Quote:
    """Current price and short name. Defensive: yfinance is patchy and offline in
    sandboxes, so every access is guarded and failure yields a price-less Quote."""
    yt = config.ticker_to_yf(ticker)
    try:
        import yfinance as yf
        t = yf.Ticker(yt)
        info = {}
        try:
            info = t.info or {}
        except Exception:
            info = {}
        name = info.get("shortName") or info.get("longName") or ticker
        # Yahoo sometimes returns a junk "name" for BSE scrip tickers (e.g.
        # "530577.BO,0P0000BJ52,31404"); a real shortName never contains a comma.
        # Fall back to the ticker so news/LLM aren't fed the noise.
        if "," in name or yt.split(".")[0] in name:
            name = ticker
        price = info.get("currentPrice") or info.get("regularMarketPrice")
        if price is None:  # fall back to the last close from history
            hist = t.history(period="5d")
            if hist is not None and not hist.empty:
                price = float(hist["Close"].dropna().iloc[-1])
        return Quote(ticker=ticker, name=name, price=float(price) if price else None)
    except Exception as e:
        return Quote(ticker=ticker, name=ticker, price=None,
                     error=f"price fetch failed ({type(e).__name__}): {e}")


# --------------------------------------------------------------------------- #
# Google News RSS: last-24h headlines (free, no key)
# --------------------------------------------------------------------------- #
def get_news(ticker: str, company: str = "",
             lookback_hours: int | None = None, limit: int = 8) -> SourceResult:
    """Search Google News RSS for `ticker company` and keep items from the last
    `lookback_hours`. Returns headline strings ("title — source")."""
    import feedparser

    lookback_hours = lookback_hours or config.NEWS_LOOKBACK_HOURS
    days = max(1, round(lookback_hours / 24))
    query = " ".join(p for p in [ticker, company] if p).strip()
    q = urllib.parse.quote(f"{query} when:{days}d")
    url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"

    raw = _http_get(url)
    if isinstance(raw, str):  # error string
        return SourceResult(error=raw)

    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    feed = feedparser.parse(raw)
    headlines: list[str] = []
    for entry in feed.entries[: limit * 2]:
        published = getattr(entry, "published_parsed", None)
        if published:
            ts = datetime(*published[:6], tzinfo=timezone.utc)
            if ts < cutoff:
                continue
        title = getattr(entry, "title", "").strip()
        source = getattr(getattr(entry, "source", None), "title", "") or ""
        if title:
            headlines.append(f"{title} — {source}" if source else title)
        if len(headlines) >= limit:
            break
    return SourceResult(items=headlines)


# --------------------------------------------------------------------------- #
# NSE corporate announcements (public endpoint, browser-gated)
# --------------------------------------------------------------------------- #
def get_filings(ticker: str, limit: int = 5) -> SourceResult:
    """Latest corporate announcements for an NSE symbol.

    NSE's public JSON endpoint rejects non-browser requests, so we prime a cookie
    by hitting the symbol's quote page first, then call the API with browser-like
    headers. The endpoint is flaky/rate-limited; any failure degrades to empty.
    """
    try:
        import requests
    except Exception as e:
        return SourceResult(error=f"requests unavailable ({e})")

    symbol = ticker.split(".")[0].upper()
    headers = {
        "User-Agent": _UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": f"https://www.nseindia.com/get-quotes/equity?symbol={symbol}",
    }
    api = ("https://www.nseindia.com/api/corporate-announcements"
           f"?index=equities&symbol={urllib.parse.quote(symbol)}")
    try:
        s = requests.Session()
        s.headers.update(headers)
        # Prime cookies (homepage + quote page) — NSE 401s an un-cookied API call.
        s.get("https://www.nseindia.com", timeout=config.HTTP_TIMEOUT)
        s.get(f"https://www.nseindia.com/get-quotes/equity?symbol={symbol}",
              timeout=config.HTTP_TIMEOUT)
        r = s.get(api, timeout=config.HTTP_TIMEOUT)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        return SourceResult(error=f"NSE filings fetch failed ({type(e).__name__}): {e}")

    rows = data if isinstance(data, list) else data.get("data", []) if isinstance(data, dict) else []
    items: list[str] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        subject = (row.get("subject") or row.get("desc") or row.get("attchmntText") or "").strip()
        when = (row.get("an_dt") or row.get("sort_date") or "").strip()
        if subject:
            items.append(f"{subject} ({when})" if when else subject)
    return SourceResult(items=items)


# --------------------------------------------------------------------------- #
# Shared HTTP helper: one retry, certifi SSL, returns bytes or an error string.
# --------------------------------------------------------------------------- #
def _http_get(url: str, retries: int = 1) -> bytes | str:
    last_err = "unknown error"
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT, context=_SSL_CTX) as resp:
                return resp.read()
        except Exception as e:
            last_err = f"fetch failed ({type(e).__name__}): {e}"
            if attempt < retries:
                time.sleep(1.0)
    return last_err
