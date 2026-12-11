"""Yahoo resilience: crumb errors, the shared cooldown, and quietly rate-limited price batches."""
import sys
import types
import unittest
from unittest import mock

import pandas as pd

from tests import helpers
import common
import config
import enrich_stocks as enrich
import refresh_all_prices as refresh


class Classify(unittest.TestCase):
    def test_auth_hiccup(self):
        self.assertTrue(common.is_auth_hiccup(Exception(
            'HTTP Error 401: {"finance":{"error":{"code":"Unauthorized","description":"Invalid Crumb"}}}')))
        self.assertTrue(common.is_auth_hiccup(Exception("401 Client Error: Unauthorized")))
        self.assertFalse(common.is_auth_hiccup(Exception("HTTP Error 404: Quote not found for symbol: KEL.NS")))
        self.assertFalse(common.is_auth_hiccup(Exception("boom")))

    def test_retryable(self):
        rate = type("YFRateLimitError", (Exception,), {})("Too Many Requests. Rate limited.")
        self.assertTrue(common.is_retryable_yf_error(rate))
        self.assertTrue(common.is_retryable_yf_error(Exception("Invalid Crumb")))
        self.assertFalse(common.is_retryable_yf_error(Exception("Quote not found")))


class Cooldown(unittest.TestCase):
    def setUp(self):
        common._YF_COOLDOWN_UNTIL = 0.0

    def tearDown(self):
        common._YF_COOLDOWN_UNTIL = 0.0

    def test_idle_does_not_wait(self):
        slept = []
        common.yf_cooldown_wait(sleep=slept.append)
        self.assertEqual(slept, [])

    def test_wait_after_trigger(self):
        common.yf_cooldown_trigger(5)
        slept = []
        common.yf_cooldown_wait(sleep=slept.append)
        self.assertEqual(len(slept), 1)
        self.assertTrue(0 < slept[0] <= 5)

    def test_a_shorter_trigger_never_shortens_the_pause(self):
        common.yf_cooldown_trigger(10)
        common.yf_cooldown_trigger(1)
        slept = []
        common.yf_cooldown_wait(sleep=slept.append)
        self.assertGreater(slept[0], 5)


class EnrichRetry(unittest.TestCase):
    STOCK = {"symbol": "XYZ", "instrument_group": "EQUITY"}

    def setUp(self):
        self._retry = enrich.retry
        enrich.retry = lambda fn, **kw: common.retry(fn, sleep=lambda s: None, **kw)   # no real backoff in tests

    def tearDown(self):
        enrich.retry = self._retry

    def test_crumb_error_is_retried_then_succeeds(self):
        calls = []

        def info(t):
            calls.append(t)
            if len(calls) == 1:
                raise Exception("HTTP Error 401: Invalid Crumb")
            return {"marketCap": 5e11, "sector": "Energy"}
        got = enrich.enrich_one(self.STOCK, info_fn=info)
        self.assertEqual(got["enrich_status"], "OK")
        self.assertEqual(len(calls), 2)

    def test_persistent_crumb_error_ends_as_no_info(self):
        calls = []

        def info(t):
            calls.append(t)
            raise Exception("HTTP Error 401: Invalid Crumb")
        got = enrich.enrich_one(self.STOCK, info_fn=info)
        self.assertEqual(got["enrich_status"], "NO_INFO")
        self.assertIn("Crumb", got["enrich_error"])
        self.assertEqual(len(calls), config.MAX_RETRIES)

    def test_other_errors_are_not_retried(self):
        calls = []

        def info(t):
            calls.append(t)
            raise Exception("HTTP Error 404: Quote not found")
        got = enrich.enrich_one(self.STOCK, info_fn=info)
        self.assertEqual(got["enrich_status"], "NO_INFO")
        self.assertEqual(len(calls), 1)

    def test_yf_info_starts_the_shared_cooldown_on_a_crumb_error(self):
        class Ticker:
            def __init__(self, t):
                pass

            def get_info(self):
                raise Exception("401 Unauthorized: Invalid Crumb")
        fake = types.ModuleType("yfinance")
        fake.Ticker = Ticker
        triggered = []
        with mock.patch.dict(sys.modules, {"yfinance": fake}), \
                mock.patch.object(enrich, "yf_cooldown_trigger", lambda *a: triggered.append(1)):
            with self.assertRaises(Exception):
                enrich._yf_info("XYZ.NS")
        self.assertEqual(triggered, [1])


def _frame(v):
    idx = pd.date_range("2026-09-14", periods=3)
    return pd.DataFrame({"Open": v, "High": v, "Low": v, "Close": v}, index=idx)


class PriceRetry(unittest.TestCase):
    def test_throttled_symbols_are_retried_after_waiting(self):
        helpers.seed_file(["AAA", "BBB", "CCC"])
        calls = []

        def dl(tickers):
            calls.append(list(tickers))
            throttled = len(calls) == 1               # first request: Yahoo quietly returns nothing for BBB and CCC
            parts = {t: _frame(10.0) for t in tickers if not (throttled and t in ("BBB.NS", "CCC.NS"))}
            return pd.concat(parts, axis=1) if parts else pd.DataFrame()
        slept = []
        with mock.patch.object(config, "PRICE_RETRY_WAIT", 30.0), mock.patch.object(config, "PRICE_BATCH_PAUSE", 3.0):
            self.assertEqual(refresh.main([], download=dl, sleep=slept.append), 0)
        d = {s["symbol"]: s for s in helpers.read()}
        for sym in ("AAA", "BBB", "CCC"):
            self.assertEqual(d[sym]["price_status"], "OK", sym)
        self.assertEqual(calls[1], ["BBB.NS", "CCC.NS"])      # only the misses were asked for again
        self.assertIn(30.0, slept)

    def test_pause_between_batches_but_not_after_the_last(self):
        helpers.seed_file(["A1", "A2", "A3", "A4", "A5"])

        def dl(tickers):
            return pd.concat({t: _frame(10.0) for t in tickers}, axis=1)
        slept = []
        with mock.patch.object(config, "PRICE_RETRY_WAIT", 30.0), mock.patch.object(config, "PRICE_BATCH_PAUSE", 3.0):
            self.assertEqual(refresh.main(["--batch", "2"], download=dl, sleep=slept.append), 0)
        self.assertEqual(slept, [3.0, 3.0])                   # 3 batches -> 2 pauses; nothing missing -> no retry wait

    def test_retry_pass_can_be_switched_off(self):
        helpers.seed_file(["AAA", "BBB"])
        calls = []

        def dl(tickers):
            calls.append(list(tickers))
            parts = {t: _frame(10.0) for t in tickers if t != "BBB.NS"}
            return pd.concat(parts, axis=1) if parts else pd.DataFrame()
        with mock.patch.object(config, "PRICE_RETRY_PASSES", 0):
            refresh.main([], download=dl, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)
        self.assertEqual({s["symbol"]: s for s in helpers.read()}["BBB"]["price_status"], "NO_DATA")


if __name__ == "__main__":
    unittest.main()
