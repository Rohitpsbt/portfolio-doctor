"""
LLM analysis of a single holding.

Builds the exact skeptical-analyst prompt from the brief, calls Groq
(llama-3.1-8b-instant) in JSON mode, then hardens the response into a fixed
shape. Small models return loose JSON, so every field is normalised to an
allowed value; on no key / network failure / unparseable output we fall back to
a HOLD (silence over a forced call).

Responses are cached on disk keyed by (ticker, run-date, hash-of-inputs). The
input hash is derived from the user prompt — which embeds price, P&L, news and
filings — so the key self-invalidates the moment any input changes.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
from dataclasses import dataclass, field

from . import config

SYSTEM_PROMPT = (
    "You are a skeptical equity analyst for Indian markets. Be adversarial "
    "toward the bull case. Output JSON only with keys: status "
    "(HOLD|ADD-MORE|TRIM|EXIT), reason (1-2 sentences), thesis_intact (bool), "
    "urgency (LOW|MEDIUM|HIGH), credibility_flag (CREDIBLE|NEUTRAL|CAUTION), "
    "risks (list of 1-3 short strings). Never invent facts not in the input. "
    "If data is insufficient, return status=HOLD with reason saying so."
)

# Watch mode: the holding has NO stated thesis. We must NOT fabricate a reason the
# holder bought it — the LLM judges only the evidence (price, news, filings) and
# there is no thesis to test, so thesis_intact is dropped and left N/A downstream.
WATCH_SYSTEM_PROMPT = (
    "You are a skeptical equity analyst for Indian markets monitoring a holding "
    "that has NO stated investment thesis. Do NOT invent or assume any reason the "
    "holder bought it. Judge only the evidence given (price, P&L, news, filings): "
    "is there anything material the holder should act on? Output JSON only with "
    "keys: status (HOLD|TRIM|EXIT), reason (1-2 sentences), urgency "
    "(LOW|MEDIUM|HIGH), credibility_flag (CREDIBLE|NEUTRAL|CAUTION), risks (list "
    "of 1-3 short strings). Default to HOLD unless the evidence itself justifies "
    "acting. Never invent facts not in the input. If data is insufficient, return "
    "status=HOLD with reason saying so."
)

_STATUSES = {"HOLD", "ADD-MORE", "TRIM", "EXIT"}
_STATUS_SYNONYMS = {
    "ADD": "ADD-MORE", "ADD MORE": "ADD-MORE", "ADDMORE": "ADD-MORE",
    "ACCUMULATE": "ADD-MORE", "BUY": "ADD-MORE", "BUY MORE": "ADD-MORE",
    "REDUCE": "TRIM", "SELL PART": "TRIM", "PARTIAL": "TRIM",
    "SELL": "EXIT", "EXIT FULL": "EXIT", "CLOSE": "EXIT",
    "WAIT": "HOLD", "KEEP": "HOLD", "NONE": "HOLD",
}
_URGENCIES = {"LOW", "MEDIUM", "HIGH"}
_FLAGS = {"CREDIBLE", "NEUTRAL", "CAUTION"}


@dataclass
class AnalysisResult:
    ticker: str
    status: str = "HOLD"
    reason: str = ""
    thesis_intact: bool | None = True   # None = N/A (watch mode: no thesis to test)
    urgency: str = "LOW"
    credibility_flag: str = "NEUTRAL"
    risks: list[str] = field(default_factory=list)
    raw: str = ""           # raw LLM text (or fallback marker) for the ledger
    is_actionable: bool = False  # True for TRIM/EXIT/ADD-MORE (drives reporting)
    watch_mode: bool = False     # analysed with no stated thesis (neutral watch)


def build_prompts(holding, price: float | None, pnl_pct: float | None,
                  headlines: list[str], filings: list[str]) -> tuple[str, str]:
    """Return (system, user). User prompt follows the brief's exact skeleton."""
    price_s = f"₹{price:,.2f}" if price is not None else "unavailable"
    pnl_s = f"{pnl_pct:+.2f}%" if pnl_pct is not None else "unknown"
    news_block = "\n".join(f"- {h}" for h in headlines) or "- (none in last 24h)"
    filings_block = "\n".join(f"- {f}" for f in filings) or "- (none found)"
    user = (
        f"Holding: {holding.ticker} ({getattr(holding, 'company', '') or holding.ticker})\n"
        f"Original thesis (logged on {holding.buy_date}): {holding.thesis}\n"
        f"Avg buy: ₹{holding.avg_buy_price:,.2f}; current: {price_s}; "
        f"unrealized: {pnl_s}\n\n"
        f"Last 24h news:\n{news_block}\n\n"
        f"Latest filings:\n{filings_block}\n\nAnalyze."
    )
    return SYSTEM_PROMPT, user


def build_watch_prompts(holding, price: float | None, pnl_pct: float | None,
                        headlines: list[str], filings: list[str]) -> tuple[str, str]:
    """Return (system, user) for a no-thesis holding. Same evidence as
    build_prompts, but the prompt states there is NO thesis on record rather than
    fabricating one — the whole point of watch mode."""
    price_s = f"₹{price:,.2f}" if price is not None else "unavailable"
    pnl_s = f"{pnl_pct:+.2f}%" if pnl_pct is not None else "unknown"
    news_block = "\n".join(f"- {h}" for h in headlines) or "- (none in last 24h)"
    filings_block = "\n".join(f"- {f}" for f in filings) or "- (none found)"
    user = (
        f"Holding: {holding.ticker} ({getattr(holding, 'company', '') or holding.ticker})\n"
        f"Original thesis: NONE ON RECORD — the holder has not stated why they "
        f"bought this. Do not assume one.\n"
        f"Avg buy: ₹{holding.avg_buy_price:,.2f}; current: {price_s}; "
        f"unrealized: {pnl_s}\n\n"
        f"Last 24h news:\n{news_block}\n\n"
        f"Latest filings:\n{filings_block}\n\nAnalyze."
    )
    return WATCH_SYSTEM_PROMPT, user


def pending_thesis_result(ticker: str) -> AnalysisResult:
    """A holding synced from a statement but with no thesis yet. We deliberately do
    NOT call the LLM or invent a reason — the thesis must come from the human."""
    return AnalysisResult(
        ticker=ticker, status="PENDING_THESIS", urgency="LOW",
        reason="No thesis recorded yet — reply with a thesis to enable analysis.",
        raw="<<pending-thesis>>", is_actionable=False)


def analyze(holding, price: float | None, pnl_pct: float | None,
            headlines: list[str], filings: list[str],
            run_date: str | None = None) -> AnalysisResult:
    """Analyze one holding against its thesis. Never raises; falls back to HOLD."""
    system, user = build_prompts(holding, price, pnl_pct, headlines, filings)
    return _analyze(holding.ticker, system, user, run_date, watch_mode=False)


def analyze_watch(holding, price: float | None, pnl_pct: float | None,
                  headlines: list[str], filings: list[str],
                  run_date: str | None = None) -> AnalysisResult:
    """Neutral watch for a holding with no stated thesis: same evidence, but the
    LLM is told there is no thesis and must not invent one. thesis_intact is N/A."""
    system, user = build_watch_prompts(holding, price, pnl_pct, headlines, filings)
    return _analyze(holding.ticker, system, user, run_date, watch_mode=True)


def _analyze(ticker: str, system: str, user: str,
             run_date: str | None, watch_mode: bool) -> AnalysisResult:
    """Shared cache→call→normalize path. Never raises; falls back to HOLD."""
    run_date = run_date or _today()

    ck = _cache_key(ticker, run_date, user)
    raw = _cache_get(ck)
    if raw is None:
        raw = _call_groq(system, user)
        if raw:
            _cache_put(ck, raw)

    if not raw:
        return AnalysisResult(
            ticker=ticker, status="HOLD",
            reason="LLM unavailable (no key/network) — no call made; holding unchanged.",
            raw="<<no-llm-response>>",
            thesis_intact=None if watch_mode else True, watch_mode=watch_mode)
    return _normalize(ticker, raw, watch_mode=watch_mode)


# --------------------------------------------------------------------------- #
# Groq call — isolated so tests can monkeypatch it without any network.
# --------------------------------------------------------------------------- #
def _call_groq(system: str, user: str) -> str | None:
    if not config.GROQ_API_KEY:
        return None
    try:
        from groq import Groq
        client = Groq(api_key=config.GROQ_API_KEY)
        r = client.chat.completions.create(
            model=config.GROQ_MODEL,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            temperature=0.2,
            response_format={"type": "json_object"},
        )
        return r.choices[0].message.content
    except Exception as e:
        print(f"[analyzer] Groq call failed ({e}); falling back to HOLD.")
        return None


# --------------------------------------------------------------------------- #
# Response hardening
# --------------------------------------------------------------------------- #
def _normalize(ticker: str, raw: str, watch_mode: bool = False) -> AnalysisResult:
    try:
        data = json.loads(_extract_json(raw))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except Exception:
        return AnalysisResult(
            ticker=ticker, status="HOLD",
            reason="LLM output was not valid JSON — defaulting to HOLD.", raw=raw,
            thesis_intact=None if watch_mode else True, watch_mode=watch_mode)

    status = _norm_choice(data.get("status"), _STATUSES, _STATUS_SYNONYMS, "HOLD")
    urgency = _norm_choice(data.get("urgency"), _URGENCIES, {}, "LOW")
    flag = _norm_choice(data.get("credibility_flag"), _FLAGS, {}, "NEUTRAL")
    return AnalysisResult(
        ticker=ticker,
        status=status,
        reason=_clean_text(data.get("reason")).strip() or "(no reason given)",
        # No thesis in watch mode, so thesis_intact is left N/A rather than guessed.
        thesis_intact=None if watch_mode else _norm_bool(data.get("thesis_intact")),
        urgency=urgency,
        credibility_flag=flag,
        risks=_norm_risks(data.get("risks")),
        raw=raw,
        is_actionable=status in {"TRIM", "EXIT", "ADD-MORE"},
        watch_mode=watch_mode,
    )


def _norm_choice(value, allowed: set[str], synonyms: dict[str, str], default: str) -> str:
    s = str(value or "").upper().strip()
    if s in allowed:
        return s
    if s in synonyms:
        return synonyms[s]
    for a in allowed:                       # tolerate "MED", "HI", prefixes
        if s and a.startswith(s[:3]):
            return a
    return default


def _norm_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "yes", "1", "intact")


def _norm_risks(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    out = [_clean_text(v).strip() for v in value if _clean_text(v).strip()]
    return out[:3]


def _clean_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_clean_text(val)}" for k, val in v.items())
    if isinstance(v, (list, tuple)):
        return "; ".join(_clean_text(x) for x in v)
    return str(v)


def _extract_json(raw: str) -> str:
    """Recover the outermost {...}; Groq JSON mode is clean but be defensive."""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.S)
    if m:
        return m.group(1)
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        return raw[start:end + 1]
    return raw


# --------------------------------------------------------------------------- #
# Disk cache keyed by (ticker, run-date, hash-of-inputs)
# --------------------------------------------------------------------------- #
def _today() -> str:
    from datetime import date
    return date.today().isoformat()


def _cache_key(ticker: str, run_date: str, user_prompt: str) -> str:
    h = hashlib.sha256(user_prompt.encode("utf-8")).hexdigest()[:16]
    return f"{ticker}|{run_date}|{h}"


def _cache_load() -> dict:
    try:
        with open(config.CACHE_PATH) as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return {}


def _cache_get(key: str):
    if not config.LLM_CACHE_ENABLED:
        return None
    return _cache_load().get(key)


def _cache_put(key: str, value: str) -> None:
    if not config.LLM_CACHE_ENABLED:
        return
    cache = _cache_load()
    cache[key] = value
    try:
        os.makedirs(os.path.dirname(config.CACHE_PATH) or ".", exist_ok=True)
        with open(config.CACHE_PATH, "w") as fh:
            json.dump(cache, fh)
    except OSError:
        pass
