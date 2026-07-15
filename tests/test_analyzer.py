"""Analyzer: prompt skeleton, JSON hardening, fallback, and input-hash caching.
All offline — the Groq call is monkeypatched, never hits the network."""
import json
from datetime import date

import pytest

from src import analyzer, config
from src.analyzer import (SYSTEM_PROMPT, WATCH_SYSTEM_PROMPT, analyze,
                          analyze_watch, build_prompts, build_watch_prompts)
from src.holdings import Holding


def _holding(ticker="TCS"):
    return Holding(ticker=ticker, quantity=10, avg_buy_price=3850.0,
                   buy_date=date(2025, 2, 10), thesis="margin recovery over 2-3 quarters")


def _unthesised(ticker="SUZLON"):
    return Holding(ticker=ticker, quantity=100, avg_buy_price=60.0,
                   buy_date=None, thesis="")


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Point the cache at a temp file and enable it, for every test."""
    monkeypatch.setattr(config, "CACHE_PATH", str(tmp_path / "cache.json"))
    monkeypatch.setattr(config, "LLM_CACHE_ENABLED", True)


def test_prompt_follows_brief_skeleton():
    captured = {}

    def fake(system, user):
        captured["system"] = system
        captured["user"] = user
        return json.dumps({"status": "HOLD", "reason": "ok", "thesis_intact": True,
                           "urgency": "LOW", "credibility_flag": "NEUTRAL", "risks": []})

    h = _holding()
    sys_p, user_p = build_prompts(h, 3900.0, 1.3, ["headline A — ET"], ["filing X"])
    assert sys_p == SYSTEM_PROMPT
    for fragment in ["Holding: TCS", "Original thesis (logged on 2025-02-10)",
                     "Last 24h news:", "headline A — ET", "Latest filings:",
                     "filing X", "Analyze."]:
        assert fragment in user_p


def test_watch_prompt_declares_no_thesis_and_drops_thesis_intact():
    sys_p, user_p = build_watch_prompts(_unthesised(), 68.0, 13.3,
                                        ["news X — ET"], ["filing Y"])
    assert sys_p == WATCH_SYSTEM_PROMPT
    assert "thesis_intact" not in sys_p          # not asked for in watch mode
    assert "NONE ON RECORD" in user_p
    assert "Do not assume one." in user_p
    assert "Original thesis (logged on" not in user_p  # never fabricates a thesis
    for fragment in ["Holding: SUZLON", "news X — ET", "filing Y", "Analyze."]:
        assert fragment in user_p


def test_watch_mode_leaves_thesis_intact_na(monkeypatch):
    payload = {"status": "HOLD", "reason": "No material news; nothing to act on.",
               "urgency": "LOW", "credibility_flag": "NEUTRAL", "risks": []}
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: json.dumps(payload))
    r = analyze_watch(_unthesised(), 68.0, 13.3, [], [])
    assert r.status == "HOLD"
    assert r.watch_mode is True
    assert r.thesis_intact is None               # N/A, not guessed False


def test_watch_mode_can_still_flag_exit_on_evidence(monkeypatch):
    payload = {"status": "EXIT", "reason": "Fraud probe disclosed in today's filing.",
               "urgency": "HIGH", "credibility_flag": "CAUTION", "risks": ["governance"]}
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: json.dumps(payload))
    r = analyze_watch(_unthesised(), 55.0, -8.0, [], [])
    assert r.status == "EXIT"
    assert r.is_actionable is True
    assert r.watch_mode is True


def test_watch_mode_fallback_hold_keeps_na(monkeypatch):
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: None)
    r = analyze_watch(_unthesised(), 68.0, 13.3, [], [])
    assert r.status == "HOLD"
    assert r.watch_mode is True
    assert r.thesis_intact is None


def test_normalizes_synonyms_and_clamps(monkeypatch):
    payload = {
        "status": "SELL",                # -> EXIT
        "reason": "Thesis broken on weak guidance.",
        "thesis_intact": "no",           # -> False
        "urgency": "med",                # -> MEDIUM
        "credibility_flag": "caution",   # -> CAUTION
        "risks": ["a", "b", "c", "d", "e"],  # -> truncated to 3
    }
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: json.dumps(payload))
    r = analyze(_holding(), 3000.0, -22.0, [], [])
    assert r.status == "EXIT"
    assert r.thesis_intact is False
    assert r.urgency == "MEDIUM"
    assert r.credibility_flag == "CAUTION"
    assert r.risks == ["a", "b", "c"]
    assert r.is_actionable is True


def test_fallback_hold_when_llm_unavailable(monkeypatch):
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: None)
    r = analyze(_holding(), 3900.0, 1.0, [], [])
    assert r.status == "HOLD"
    assert r.is_actionable is False
    assert "unavailable" in r.reason.lower()
    assert r.raw == "<<no-llm-response>>"


def test_fallback_hold_on_unparseable_output(monkeypatch):
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: "sorry, I cannot comply")
    r = analyze(_holding(), 3900.0, 1.0, [], [])
    assert r.status == "HOLD"
    assert "json" in r.reason.lower()


def test_recovers_fenced_json(monkeypatch):
    fenced = "```json\n{\"status\": \"TRIM\", \"reason\": \"rich\", \"risks\": []}\n```"
    monkeypatch.setattr(analyzer, "_call_groq", lambda s, u: fenced)
    r = analyze(_holding(), 4200.0, 9.0, [], [])
    assert r.status == "TRIM"


def test_cache_avoids_second_call_for_same_inputs(monkeypatch):
    calls = {"n": 0}

    def counting(system, user):
        calls["n"] += 1
        return json.dumps({"status": "HOLD", "reason": "steady", "risks": []})

    monkeypatch.setattr(analyzer, "_call_groq", counting)
    h = _holding()
    analyze(h, 3900.0, 1.0, ["same news"], ["same filing"], run_date="2026-06-28")
    analyze(h, 3900.0, 1.0, ["same news"], ["same filing"], run_date="2026-06-28")
    assert calls["n"] == 1                       # second served from cache

    # Changing an input (price) changes the hash -> a fresh call.
    analyze(h, 4100.0, 6.0, ["same news"], ["same filing"], run_date="2026-06-28")
    assert calls["n"] == 2
