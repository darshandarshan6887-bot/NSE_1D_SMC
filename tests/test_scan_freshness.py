"""Scan stamps, missing candles and the retry pass."""
import json
from datetime import datetime, timedelta

from tests.scan_helpers import NOW_UTC, env, fake_history  # noqa: F401

import config
import market_data
import scan_market_structure_combined as scan
import schedule
from common import IST


def at(day, h, m):
    return datetime(2026, 11, day, h, m, tzinfo=IST)


def test_missing_candle_keeps_symbol_due_then_gives_up():
    assert not schedule.candle_arrived(at(5, 15, 45), "1d", at(6, 16, 0))
    assert schedule.candle_arrived(at(6, 15, 45), "1d", at(6, 16, 0))
    assert schedule.candle_arrived(at(6, 11, 15), "1h", at(6, 11, 20))
    assert not schedule.candle_arrived(at(6, 10, 15), "1h", at(6, 11, 20))
    assert schedule.candle_arrived(at(5, 15, 45), "1d", at(7, 16, 0))  # over 24h: stop retrying


def test_incomplete_result_is_saved_but_not_marked_scanned():
    s = {"symbol": "TCS"}
    res = {"fields": {"scanner_status": "OK"}, "status": "OK", "error": "", "complete": False,
           "stamp": "2026-11-06 16:00:00 IST"}
    scan.apply_result(s, "1d", res, "2026-11-06 17:00:00 IST")
    assert "scanned_at" not in s and s["last_updated"] == "2026-11-06 16:00:00 IST"


def test_stamp_is_download_time_not_save_time():
    r = scan.scan_symbol({"symbol": "TCS"}, ["1d"], history_fn=fake_history, now_utc=NOW_UTC)["1d"]
    assert r["stamp"] == (NOW_UTC + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S IST")


def test_failed_download_is_retried(env, monkeypatch):
    monkeypatch.setattr(config, "SCAN_RETRY_WAIT", 0)
    monkeypatch.setattr(config, "YF_COOLDOWN_SECONDS", 0)
    calls = []

    def flaky(ticker, interval, start):
        if ticker == "TCS.NS":
            calls.append(1)
            if len(calls) <= config.MAX_RETRIES:
                raise KeyError("tradingPeriods")
        return fake_history(ticker, interval, start)
    monkeypatch.setattr(market_data, "_history", flaky)
    stocks = json.loads((env / "stocks.json").read_text())
    counts = scan.run_scan(stocks, lambda s: ["1d"], workers=2, now_utc=NOW_UTC)
    assert counts["1d:OK"] == 4 and counts["1d:ERROR"] == 0
