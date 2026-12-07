import unittest
from datetime import datetime

from .market import DAY, HOUR, MINUTE
from .model import split_rows
from .strategy import ReplayRules, SHANGHAI, Signal, closed_candles, positioning_features, replay


class MarketFixture:
    invalid_symbol = False

    def __init__(self, bars, as_of_ms=DAY):
        self.bars = bars
        self.as_of_ms = as_of_ms

    def candles(self, interval, start, end):
        return self.bars

    def ratios(self, start, end):
        return self.bars


class StrategyTest(unittest.TestCase):
    def setUp(self):
        self.signal = Signal(1, "BTCUSDT", 0, 10, 1, 100, 98, (102, 104), 0, 0, {})
        self.rules = ReplayRules(entry_minutes=2, hold_minutes=3, fee_bps=0, slippage_bps=0)

    def test_uses_only_completed_input_bars_and_lagged_ratios(self):
        bars = MarketFixture({0: "closed", 5 * MINUTE: "in progress"})
        self.assertEqual(closed_candles(bars, "5m", 5 * MINUTE, 1, 6 * MINUTE), ["closed"])
        signal_ms = 2 * HOUR + MINUTE
        ratios = MarketFixture({
            2 * HOUR: (9, 9),
            115 * MINUTE: (2, 3),
            100 * MINUTE: (1, 3),
            55 * MINUTE: (1, 1),
        })
        vector = positioning_features(ratios, signal_ms)
        self.assertAlmostEqual(vector["account_change_15m"], 0.6931471805599453)
        self.assertAlmostEqual(vector["position_change_15m"], 0)

    def test_partial_profit_followed_by_stop(self):
        market = MarketFixture({
            0: (1, 1, 1, 1, 0),
            MINUTE: (100, 103, 99, 102, 10),
            2 * MINUTE: (101, 102, 97, 99, 10),
        })
        status, net, detail = replay(self.signal, market, self.rules)
        self.assertEqual(status, "settled")
        self.assertAlmostEqual(net, 0)
        self.assertEqual([row["event"] for row in detail["exits"]], ["tp1", "stop"])
        self.assertEqual(detail["entry_ms"], MINUTE)
        self.assertEqual(detail["outcome_known_ms"], 3 * MINUTE - 1)

    def test_unknown_intrabar_order_and_incomplete_replay(self):
        both = MarketFixture({MINUTE: (100, 103, 97, 101, 10)})
        waiting = MarketFixture({MINUTE: (101, 102, 100.5, 101, 10)}, as_of_ms=2 * MINUTE)
        self.assertEqual(replay(self.signal, both, self.rules)[:2], ("ambiguous_bar", None))
        self.assertEqual(replay(self.signal, waiting, self.rules)[:2], ("pending", None))
        self.assertEqual(replay(self.signal, MarketFixture({}), self.rules)[:2], ("market_gap", None))

    def test_outcome_crossing_validation_boundary_is_not_trained(self):
        start = int(datetime(2026, 11, 1, tzinfo=SHANGHAI).timestamp() * 1000)
        rows = []
        for index in range(5):
            signal_ms = start + index * DAY + MINUTE
            known_ms = signal_ms + (DAY if index == 2 else MINUTE)
            rows.append({"signal_ms": signal_ms, "status": "settled",
                         "detail": {"features": {"value": 1}, "outcome_known_ms": known_ms}})
        separated, report = split_rows(rows)
        self.assertEqual(len(separated["train"]), 2)
        self.assertEqual(report["eligible_counts"]["purged"], 1)
        self.assertEqual(rows[2]["detail"]["split"], "purged")


if __name__ == "__main__":
    unittest.main()
