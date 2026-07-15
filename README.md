# Portfolio Doctor — Milestone 1 (Holdings Doctor)

A ₹0, **decision-support** tool for Indian equities. Twice a day it reads my
existing holdings, has a skeptical LLM stress-test each one against its original
thesis, models the real after-tax cost of any sell, and sends me an actionable
brief. I read, I decide, I trade manually on Groww.

> It is **not** a trading bot. No broker integration, no order placement, no live
> broker API anywhere. The CSV is the only input.

## What it does (per run)

`holdings.csv` → for each holding fetch **price** (yfinance), **24h news**
(Google News RSS), **NSE filings** → **skeptical LLM analysis** (Groq
`llama-3.1-8b-instant`, JSON-only) → **net-after-costs** for any TRIM/EXIT (0.1%
brokerage + 0.001% STT + 0.1% slippage + 20% STCG §111A if held ≤12mo) →
**Telegram** message (+ optional email) → **log every analysis to SQLite**.

The system is built to say **"✅ No action today"** — and to do so often. Forced
recommendations are worse than silence.

## Stack (all free)

yfinance · Google News RSS · NSE corporate-announcements · Groq free tier ·
Telegram Bot API · SQLite. No paid APIs.

## Setup

```bash
cd portfolio-doctor
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env                 # then fill in your keys
cp holdings.csv.example holdings.csv # then enter your real holdings
```

### Environment variables (`.env`)

| Var | Required | Purpose |
|---|---|---|
| `GROQ_API_KEY` | yes | Groq free tier — https://console.groq.com |
| `TELEGRAM_BOT_TOKEN` | yes | Bot token from @BotFather |
| `TELEGRAM_CHAT_ID` | yes | Your chat id (from `getUpdates`) |
| `EMAIL_ENABLED` | no | `1` to also send via SMTP (default `0`) |
| `SMTP_HOST/PORT/USER/PASS`, `EMAIL_FROM`, `EMAIL_TO` | if email on | Gmail: use an App Password |
| `DRY_RUN` | no | `1` prints the message instead of sending |
| `WATCH_UNTHESISED` | no | `1` analyses no-thesis holdings as a neutral watch (default `0`) |
| `HOLDINGS_PATH`, `DB_PATH`, `LLM_CACHE_PATH` | no | override default file locations |

### `holdings.csv`

Columns: `ticker, quantity, avg_buy_price, buy_date, thesis` (plus optional
`isin, instrument_type` written by the sync). **A thesis is still required to be
analysed** — a holding without one is marked `PENDING_THESIS` and shown in the
brief with a nudge to supply one, rather than being silently analysed on a reason
the system invented. Dates accept `YYYY-MM-DD` (also `DD-MM-YYYY`); a blank
`buy_date` means the holding period is unknown (STCG is reported as unknown, not
assumed). By default the thesis requirement is preserved, never bypassed.

**Neutral watch mode (`WATCH_UNTHESISED=1`).** If you hold names without a written
thesis and want them monitored anyway, set this flag. No-thesis equities are then
sent to the LLM as an evidence-only **watch** — it reads price, 24h news and NSE
filings and can still say TRIM/EXIT with the exit math, but it is explicitly told
there is *no* thesis and must **not invent one**. These lines are tagged *"no
stated thesis — neutral watch"* in the brief, and `thesis_intact` is logged as
`NULL` (N/A) rather than guessed — so grading in `outcomes` stays honest. With the
flag off (default), such holdings remain `PENDING_THESIS` and are skipped.

## Running

```bash
# Safe verification — composes and prints, sends nothing:
DRY_RUN=1 .venv/bin/python -m src.runner morning

# Real runs:
.venv/bin/python -m src.runner morning   # 7am IST pre-market brief
.venv/bin/python -m src.runner evening   # 4pm IST end-of-day (only what changed)
```

There is intentionally no on-demand / intraday command — the whole point is the
fixed twice-daily cadence. See [scripts/schedule.md](scripts/schedule.md) for the
weekday cron lines (IST and UTC servers).

## Auto-sync from Groww (M1.5)

Keep `holdings.csv` current by forwarding your Groww
**`Stocks_Holdings_Statement_*.xlsx`** to the Telegram bot — no Groww API, the
file is the input.

```bash
.venv/bin/python -m src.telegram_bot     # long-polls for statements + thesis replies
```

On a forwarded statement the bot: refreshes quantity/avg-buy on existing holdings
(**thesis stays sticky**), **archives** any names no longer held to
`holdings_archive.csv` with a `sold_date` (never deletes — the ledger needs the
trail), and **adds new names with an empty thesis**, then replies asking you to
supply one. Reply formats:

- `TICKER your 1–2 line reason` → saves the thesis for a pending holding.
- `SYMBOL=<NSE_symbol>; THESIS=<your reason>` → resolves an **unknown ISIN** (one
  not yet in [data/isin_map.json](data/isin_map.json)); both the map and
  `holdings.csv` are updated.

ISIN→symbol mappings live in `data/isin_map.json` (seeded with your current
holdings, grows as new ones appear). **Verify each NSE symbol on nseindia.com**
before relying on it. ETFs/MFs (`instrument_type != EQUITY`) are tracked for
portfolio totals and shown in a separate **Passive holdings** section, but are
never sent to the LLM.

## The ledger is the point

Every per-holding analysis is written to SQLite (`analyses` table) with its full
reasoning and the raw LLM response. Later, grade calls by hand in the `outcomes`
table (`RIGHT|WRONG|EARLY|NOISE`) — that graded history, not any backtest, is how
you learn whether the system actually helps.

```bash
sqlite3 portfolio_doctor.db \
  "SELECT run_datetime, ticker, status, urgency FROM analyses ORDER BY id DESC LIMIT 5;"
```

The DB, `.env`, and `holdings.csv` are git-ignored — they're your private track
record and secrets. Back the DB up yourself.

## Tests

```bash
.venv/bin/python -m pytest          # all
.venv/bin/python -m pytest tests/test_costs.py   # tax math (must be exact)
```

`test_analyzer.py` mocks Groq, so the suite needs no network or API key.

## Definition of done (M1) & the 5-day success criterion

M1 is the Holdings Doctor only (universe scan, allocation, multi-LLM opinions,
and performance reporting are M2–M4 — deliberately not built). It's "done" when
the runs go out twice daily, every analysis is logged, and the tax math is
locked by tests.

**5-day success criterion:** run morning + evening every trading day for a week,
then read back the `analyses` ledger. Success is not "it made money" — it's that
the calls were *defensible*: each TRIM/EXIT had a real reason tied to news/filings
or a broken thesis, the after-cost math was right, and "No action today" showed up
on the quiet days instead of manufactured noise. Grade them in `outcomes` and keep
the score.
