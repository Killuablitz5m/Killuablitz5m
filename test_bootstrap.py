"""Offline tests for the candle-history bootstrap lookback.

Run:  python test_bootstrap.py

Covers the weekend case: gold closes Fri ~21:58 UTC and reopens Sun
~23:02 UTC (~49h), and _bootstrap runs only after the bot stops
waiting for the reopen. The normal ~25h lookback therefore contains
zero candles on Monday morning; the bootstrap must widen its window
until Friday's bars come back, or signals stay blocked for ~22 bars
(~110 min) while live ticks refill the history.
"""
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
from bot import Bot, BotConfig
from exness_client import ExnessApiError


def make_bot(client):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.client = client
    b.tz = ZoneInfo("UTC")
    b._max_candles = 300
    b.bars = []
    return b


def candles(end, count):
    """count closed M5 bars ending just before ``end``."""
    out = []
    for i in range(count):
        t = end - timedelta(minutes=5 * (count - i))
        out.append({"time": t.isoformat(),
                    "bid": {"open": 2600, "high": 2601,
                            "low": 2599, "close": 2600.5},
                    "volume": 10})
    return out


def test_weekend_widens_lookback():
    class Weekend:
        def get_candles(self, sym, tf, start, to_dt=None, price_type=None):
            hours = (to_dt - start).total_seconds() / 3600
            if hours < 50:
                return []  # 25h / 48h windows: only weekend, no candles
            if hours < 80:
                return candles(to_dt - timedelta(hours=49), 264)
            raise ExnessApiError(400, "RANGE", "range too large")

    b = make_bot(Weekend())
    b._bootstrap()
    assert len(b.bars) == 264, len(b.bars)
    print("PASS weekend bootstrap widens lookback (264 Friday bars)")


def test_normal_weekday_single_request():
    class Normal:
        calls = 0

        def get_candles(self, sym, tf, start, to_dt=None, price_type=None):
            Normal.calls += 1
            return candles(to_dt, 305)

    b = make_bot(Normal())
    b._bootstrap()
    assert len(b.bars) >= 300 and Normal.calls == 1
    print("PASS normal bootstrap unchanged (one request)")


def test_stale_truncated_response_rejected():
    class Stale:
        def get_candles(self, sym, tf, start, to_dt=None, price_type=None):
            hours = (to_dt - start).total_seconds() / 3600
            if hours < 50:
                return []
            if hours < 80:
                return candles(to_dt - timedelta(hours=49), 264)
            return candles(to_dt - timedelta(hours=70), 400)

    b = make_bot(Stale())
    b._bootstrap()
    assert len(b.bars) == 264, len(b.bars)
    print("PASS stale truncated response does not replace fresher bars")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} bootstrap tests passed.")
