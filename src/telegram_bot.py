"""
Telegram intake bot (M1.5) — run as its own process:

    python -m src.telegram_bot

Long-polls for two things and nothing else:
  1. A forwarded `Stocks_Holdings_Statement_*.xlsx`  → parse, reconcile, update
     holdings.csv, then ask for a thesis on anything new.
  2. A text reply                                     → either a thesis for a
     pending ticker ("TICKER my reason…"), or `SYMBOL=<sym>; THESIS=<reason>` to
     resolve the next unknown ISIN.

It never fetches from a Groww API and never invents a thesis — the file is the
input and the reasons are the human's. The message handlers are pure functions
(`process_document` / `process_text`) so they can be tested without a network.
"""
from __future__ import annotations
import json
import os
import re
import tempfile

from . import config
from .groww_sync import (add_unknown, apply, current_holdings, load_isin_map,
                         parse_statement, reconcile, set_thesis, StatementRow)

_UNKNOWN_RE = re.compile(r"SYMBOL\s*=\s*([^;\n]+)\s*;?\s*THESIS\s*=\s*(.+)",
                         re.IGNORECASE | re.DOTALL)


# --------------------------------------------------------------------------- #
# Pure message handlers (testable, no network)
# --------------------------------------------------------------------------- #
def process_document(file_name: str, local_path: str) -> str:
    if not (file_name.startswith(config.STATEMENT_PATTERN) and file_name.lower().endswith(".xlsx")):
        return ("That doesn't look like a Groww holdings statement "
                f"(expected {config.STATEMENT_PATTERN}*.xlsx). Ignored.")
    try:
        rows = parse_statement(local_path)
    except Exception as e:
        return f"Could not parse the statement: {e}"

    plan = reconcile(rows, current_holdings(), load_isin_map())
    pending = apply(plan)                       # mutates holdings.csv, archives sold
    _save_pending_unknowns(plan.new_unknown)

    lines = [f"Statement parsed. {len(rows)} holdings: {plan.summary()}."]
    new_known = [e["symbol"] for _sr, e in plan.new_known]
    if new_known:
        lines.append("New (known): " + ", ".join(new_known))
    if plan.sold:
        lines.append("Sold (archived): " + ", ".join(h.ticker for h in plan.sold))
    if pending:
        lines.append("Reply with a thesis for: " + ", ".join(pending)
                     + '  →  e.g. "' + pending[0] + ' your 1-2 line reason"')
    for sr in plan.new_unknown:
        lines.append(f"Unknown ISIN: {sr.isin} for {sr.stock_name}. "
                     "Reply: SYMBOL=<NSE_symbol>; THESIS=<your 1-2 lines>")
    return "\n".join(lines)


def process_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""

    m = _UNKNOWN_RE.search(text)
    if m:
        symbol, thesis = m.group(1).strip(), m.group(2).strip()
        queue = _load_pending_unknowns()
        if not queue:
            return "No unknown ISIN is currently pending. Forward a statement first."
        sr = StatementRow(**queue.pop(0))
        add_unknown(sr, symbol, thesis)
        _write_pending_unknowns(queue)
        tail = (f"\nNext unknown: {queue[0]['isin']} ({queue[0]['stock_name']}) — "
                "reply SYMBOL=…; THESIS=…") if queue else ""
        return f"Mapped {sr.isin} → {symbol.upper()} and saved its thesis.{tail}"

    # Otherwise: "TICKER thesis text…" sets the thesis on a pending holding.
    parts = text.split(None, 1)
    ticker = parts[0].upper()
    if len(parts) == 2 and set_thesis(parts[0], parts[1]):
        return f"Thesis saved for {ticker}. It will be analysed on the next run."

    # A bare pending ticker (e.g. "HFCL") — nudge for the thesis instead of the
    # generic help, since that's almost certainly what the user is about to send.
    pending = {h.ticker.upper() for h in current_holdings()
               if h.is_equity and h.pending_thesis}
    if len(parts) == 1 and ticker in pending:
        return f'{ticker} is awaiting a thesis — reply:  {ticker} <your 1-2 line reason>'

    return ('Send a thesis as "TICKER your reason", or resolve an unknown ISIN with '
            "SYMBOL=<sym>; THESIS=<reason>.")


# --------------------------------------------------------------------------- #
# Pending-unknown queue (persisted so a reply can match the right ISIN)
# --------------------------------------------------------------------------- #
def _save_pending_unknowns(rows: list[StatementRow]) -> None:
    _write_pending_unknowns([r.__dict__ for r in rows])


def _load_pending_unknowns() -> list[dict]:
    try:
        with open(config.PENDING_PATH) as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return []


def _write_pending_unknowns(rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(config.PENDING_PATH) or ".", exist_ok=True)
    with open(config.PENDING_PATH, "w") as fh:
        json.dump(rows, fh)


def _load_offset():
    try:
        with open(config.BOT_OFFSET_PATH) as fh:
            return json.load(fh).get("offset")
    except (FileNotFoundError, ValueError):
        return None


def _save_offset(offset: int) -> None:
    os.makedirs(os.path.dirname(config.BOT_OFFSET_PATH) or ".", exist_ok=True)
    with open(config.BOT_OFFSET_PATH, "w") as fh:
        json.dump({"offset": offset}, fh)


# --------------------------------------------------------------------------- #
# Telegram Bot API (network)
# --------------------------------------------------------------------------- #
def _api(method: str):
    return f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/{method}"


def _send(chat_id, text: str) -> None:
    import requests
    requests.post(_api("sendMessage"), timeout=config.HTTP_TIMEOUT,
                  data={"chat_id": chat_id, "text": text})


def _download(file_id: str, dest_dir: str) -> str:
    import requests
    meta = requests.get(_api("getFile"), params={"file_id": file_id},
                        timeout=config.HTTP_TIMEOUT).json()
    file_path = meta["result"]["file_path"]
    url = f"https://api.telegram.org/file/bot{config.TELEGRAM_BOT_TOKEN}/{file_path}"
    local = os.path.join(dest_dir, os.path.basename(file_path))
    with requests.get(url, timeout=config.HTTP_TIMEOUT, stream=True) as r:
        r.raise_for_status()
        with open(local, "wb") as fh:
            for chunk in r.iter_content(8192):
                fh.write(chunk)
    return local


def main() -> int:
    import requests
    if not config.TELEGRAM_BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN not set", flush=True)
        return 2
    print("[telegram_bot] long-polling for statements & thesis replies… Ctrl-C to stop", flush=True)
    offset = _load_offset()      # resume after a restart — don't reprocess the backlog
    while True:
        try:
            resp = requests.get(_api("getUpdates"), timeout=60,
                                params={"timeout": 50, "offset": offset}).json()
        except Exception as e:
            print(f"[telegram_bot] getUpdates error: {e}", flush=True)
            continue
        for upd in resp.get("result", []):
            offset = upd["update_id"] + 1
            _save_offset(offset)
            msg = upd.get("message") or upd.get("channel_post")
            if not msg:
                continue
            chat_id = msg["chat"]["id"]
            try:
                if "document" in msg:
                    doc = msg["document"]
                    with tempfile.TemporaryDirectory() as td:
                        local = _download(doc["file_id"], td)
                        reply = process_document(doc.get("file_name", os.path.basename(local)), local)
                elif "text" in msg:
                    reply = process_text(msg["text"])
                else:
                    reply = ""
                if reply:
                    _send(chat_id, reply)
            except Exception as e:
                _send(chat_id, f"Error handling your message: {e}")


if __name__ == "__main__":
    raise SystemExit(main())
