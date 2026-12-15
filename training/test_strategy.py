import io
import json
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import date, datetime
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from .__main__ import analyze_symbol, parser, replay_unbacktested
from .channel import parse_channel
from .market import ApiError, Client, DAY, HOUR, MINUTE, Market
from .model import fit, predict_rows, select_high_score_cutoffs, split_rows, strategy_stats, train_models
from .strategy import (CONTRACT_ADJUSTMENTS, FEATURES, ContractAdjustment, ReplayRules, SHANGHAI, Signal,
                       closed_candles, features, hourly_feature_start, positioning_features, replay, signal_sequence)


class MarketFixture:
    invalid_symbol = False

    def __init__(self, bars, as_of_ms=DAY):
        self.bars = bars
        self.as_of_ms = as_of_ms

    def candles(self, interval, start, end):
        return self.bars

    def ratios(self, start, end):
        return self.bars

    def candle_unavailable(self, interval, timestamp):
        return False


class StrategyTest(unittest.TestCase):
    def setUp(self):
        self.signal = Signal(1, "BTCUSDT", 0, 10, 1, 100, 98, (102, 104), 0, 0, {})
        self.rules = ReplayRules(entry_minutes=2, hold_minutes=3, fee_bps=0, slippage_bps=0)

    def test_targeted_replay_preserves_covered_signals_for_repeat_detection(self):
        channel = {"kind": "range", "format": "basic", "reported_model": None, "reported_rule": None, "features": {}}
        first = replace(self.signal, channel=channel)
        second = replace(first, id=2, original_ms=MINUTE, available_ms=MINUTE + 10)
        with patch("training.__main__.features", return_value={"test_feature": 1}) as make_features:
            rows, failures = analyze_symbol(None, first.symbol, [first, second], 0, HOUR,
                                            self.rules, False, {second.id})
        self.assertEqual([row["signal_id"] for row in rows], [second.id])
        self.assertEqual(rows[0]["status"], "repeat_within_hour")
        self.assertEqual(rows[0]["detail"]["first_signal_id"], first.id)
        self.assertEqual(failures, [])
        self.assertEqual(rows[0]["detail"]["features"], {"test_feature": 1})
        make_features.assert_called_once()

    def test_replay_saves_reference_scores_in_a_new_batch(self):
        client = Mock()
        base_id = "11111111-1111-4111-8111-111111111111"
        new_id = "22222222-2222-4222-8222-222222222222"
        missing = {"id": 1, "gp_name": "BTCUSDT", "date": date(2026, 11, 1).isoformat()}
        test = {"samples": 100}
        client.json.return_value = {"settings": {}, "report": {"signal_count": 100,
                                    "variants": {"klines": {"test": test}}}}
        client.put.return_value = json.dumps({"id": new_id, "created_at": 1793534400}).encode()
        row = {"signal_id": 1, "signal_ms": 0, "symbol": "BTCUSDT", "status": "pending",
               "net_return": None, "detail": {"features": {"long": 1}}}
        with patch("training.__main__.read_signal_page", side_effect=[
                {"backtest_run_id": base_id, "unbacktested": True, "items": [missing]}, {"items": [missing]}]), \
                patch("training.__main__.group_signals", return_value=({"BTCUSDT": [self.signal]}, [])), \
                patch("training.__main__.load_replay_models", return_value={"klines": {"features": ["long"]}}), \
                patch("training.__main__.analyze_symbols", return_value=([row], [])), \
                patch("training.model.predict_rows", return_value=[0.72]), redirect_stderr(io.StringIO()):
            result = replay_unbacktested(client, parser().parse_args(["replay"]))

        path, body, content_type = client.put.call_args.args
        self.assertTrue(path.startswith("/api/ml/runs/"))
        self.assertEqual(content_type, "application/json")
        payload = json.loads(body)
        self.assertEqual(payload["base_run_id"], base_id)
        self.assertTrue(payload["require_latest"])
        self.assertEqual(payload["signals"][0]["detail"]["reference_scores"], {"klines": 0.72})
        self.assertEqual(payload["report"]["signal_count"], 101)
        self.assertEqual(payload["report"]["variants"]["klines"]["test"], test)
        self.assertEqual(result["run_id"], new_id)
        self.assertEqual(result["created_at"], 1793534400)

    def test_replay_replaces_market_unavailable_rows_in_report_totals(self):
        client = Mock()
        base_id = "11111111-1111-4111-8111-111111111111"
        client.json.return_value = {"settings": {}, "report": {
            "signal_count": 5, "replay_status_counts": {"settled": 3, "market_unavailable": 2},
            "reference_score_counts": {"klines": 3, "grouped": 2}}}
        client.put.return_value = b'{"id":"new"}'
        candidate = {"id": 1, "gp_name": "BTCUSDT", "date": "2026-11-01", "backtest": {
            "status": "market_unavailable", "reference_scores": {"klines": 0.6, "grouped": 0.5}}}
        new_row = {"signal_id": 1, "signal_ms": 0, "symbol": "BTCUSDT", "status": "settled",
                   "net_return": 0.02, "detail": {"features": {"long": 1}}}

        with patch("training.__main__.read_signal_page", side_effect=[
                {"backtest_run_id": base_id, "unbacktested": True, "items": [candidate]}, {"items": [candidate]}]), \
                patch("training.__main__.group_signals", return_value=({"BTCUSDT": [self.signal]}, [])), \
                patch("training.__main__.load_replay_models", return_value={"klines": {"features": ["long"]}}), \
                patch("training.__main__.analyze_symbols", return_value=([new_row], [])), \
                patch("training.model.predict_rows", return_value=[0.72]), redirect_stderr(io.StringIO()):
            result = replay_unbacktested(client, parser().parse_args(["replay", "--variant", "klines"]))

        report = json.loads(client.put.call_args.args[1])["report"]
        self.assertEqual(result["retried_signal_count"], 1)
        self.assertEqual(report["replay"]["retried_signal_count"], 1)
        self.assertEqual(report["signal_count"], 5)
        self.assertEqual(report["replay_status_counts"], {"settled": 4, "market_unavailable": 1})
        self.assertEqual(report["reference_score_counts"], {"klines": 3, "grouped": 1})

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

    def test_hourly_feature_start_includes_oldest_bar_for_non_hourly_signal(self):
        self.assertEqual(hourly_feature_start(30 * HOUR + MINUTE), 5 * HOUR)

    def test_equity_contract_uses_its_own_closed_candles(self):
        signal = replace(self.signal, symbol="NVDAUSDT", available_ms=30 * HOUR + MINUTE)
        regular = (100, 101, 99, 100, 10)
        bars = dict.fromkeys(range(5 * HOUR, 30 * HOUR, HOUR), regular)
        bars.update(dict.fromkeys(range(30 * HOUR - 65 * MINUTE, 30 * HOUR, 5 * MINUTE), regular))
        bars[5 * HOUR] = (80, 80, 80, 80, 10)
        bars[29 * HOUR] = (120, 120, 120, 120, 10)
        bars[30 * HOUR] = (500, 500, 500, 500, 10)

        vector = features(signal, MarketFixture(bars))
        self.assertAlmostEqual(vector["return_4h"], .20)
        self.assertAlmostEqual(vector["return_24h"], .50)
        self.assertNotIn("btc_return_4h", vector)
        self.assertNotIn("btc_return_24h", vector)

    def test_directional_bodies_use_only_the_closed_window_and_flip_for_shorts(self):
        signal = replace(self.signal, available_ms=30 * HOUR + MINUTE, technical=.25)
        flat = (100, 100, 100, 100, 1)
        slow = dict.fromkeys(range(5 * HOUR, 30 * HOUR, HOUR), flat)
        fast = dict.fromkeys(range(30 * HOUR - 65 * MINUTE, 30 * HOUR, 5 * MINUTE), flat)
        slow[5 * HOUR] = slow[30 * HOUR] = (100, 500, 1, 100, 1)
        slow[10 * HOUR] = (100, 120, 100, 100, 1)
        slow[29 * HOUR] = (100, 110, 100, 105, 1)
        fast[30 * HOUR - 5 * MINUTE] = (100, 100, 90, 95, 1)
        market = Mock()
        market.candles.side_effect = lambda interval, start, end: fast if interval == "5m" else slow
        for side in (1, -1):
            vector = features(replace(signal, side=side), market)
            self.assertAlmostEqual(vector["body_with_side_1h"], -.5 * side)
            self.assertAlmostEqual(vector["body_with_side_4h"], .5 * side)
            self.assertAlmostEqual(vector["body_with_side_24h"], .25 * side)
            self.assertAlmostEqual(vector["technical_with_side"], .25 * side)
        vector = features(signal, MarketFixture(dict.fromkeys([*slow, *fast], flat)))
        self.assertEqual(vector["body_with_side_1h"], 0)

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
        self.assertIs(detail["stop_hit"], True)
        self.assertEqual(detail["entry_ms"], MINUTE)
        self.assertEqual(detail["outcome_known_ms"], 3 * MINUTE - 1)

    def test_tp1_share_moves_original_stop_to_breakeven_by_strategy(self):
        market = MarketFixture({
            MINUTE: (100, 101, 99, 101, 10),
            2 * MINUTE: (102, 103, 101, 101, 10),
            3 * MINUTE: (101, 102, 99, 99, 10),
        })
        for kind, share in (("range", .6), ("trend", .5)):
            with self.subTest(kind=kind):
                signal = replace(self.signal, channel={"kind": kind})
                status, net, detail = replay(signal, market, self.rules)
                self.assertEqual(status, "settled")
                self.assertAlmostEqual(net, .02 * share)
                self.assertEqual([item["event"] for item in detail["exits"]], ["tp1", "breakeven"])
                self.assertAlmostEqual(detail["exits"][0]["fraction"], share)
                self.assertFalse(detail["stop_hit"])

    def test_opposing_strategy_cancels_only_entries_that_have_not_filled(self):
        market = MarketFixture({
            MINUTE: (101, 102, 100.5, 101, 10),
            2 * MINUTE: (101, 102, 99, 101, 10),
        })
        status, net, detail = replay(self.signal, market, self.rules, opposing_at=2 * MINUTE)
        self.assertEqual((status, net, detail["entry_ms"]), ("opposing_signal", None, None))

    def test_channel_formats_use_content_and_leave_new_fields_missing_in_old_text(self):
        base = ("🔴做空BTCUSDT.P\n4H | 准备: ✓8↓ | 引导: 8\n"
                "1W ｜ 准备: ✓★6↑ ｜ 引导: 6\n偏空分歧｜偏空｜轻转强｜评分-0.21\n震荡策略\n"
                "规则通过（1/2）\n模型通过(3/4)\n")
        old = parse_channel({"text": base + "低波动 · 短期波动明显收敛"}, -1, -4, -.21, 2)
        modern = parse_channel({"text": [{"text": base}, "大户空头强重仓↓人均1.71\n"
            "空头超高拥挤Z-2.1\n活跃0.55x｜成交量0.83x"]}, -1, -4, -.21, 2)
        self.assertEqual((old["format"], modern["format"]), ("legacy_volatility", "december_position"))
        self.assertEqual(modern["kind"], "range")
        self.assertEqual(modern["features"]["arrow_4h"], 1)
        self.assertEqual(modern["features"]["arrow_1w"], -1)
        self.assertIsNone(old["features"]["channel_whale_per_account"])
        self.assertEqual(modern["features"]["channel_whale_per_account"], 1.71)
        self.assertEqual(modern["features"]["channel_crowding_z_with_side"], 2.1)
        self.assertEqual(modern["reported_model"], {"passed": 3, "total": 4})

    def test_unknown_intrabar_order_and_incomplete_replay(self):
        both = MarketFixture({MINUTE: (100, 103, 97, 101, 10)})
        waiting = MarketFixture({MINUTE: (101, 102, 100.5, 101, 10)}, as_of_ms=2 * MINUTE)
        status, net, detail = replay(self.signal, both, self.rules)
        self.assertEqual((status, net), ("ambiguous_bar", None))
        self.assertIsNone(detail["stop_hit"])
        self.assertEqual(replay(self.signal, waiting, self.rules)[:2], ("pending", None))
        self.assertEqual(replay(self.signal, MarketFixture({}), self.rules)[:2], ("market_gap", None))

    def test_all_targets_close_without_stop(self):
        market = MarketFixture({MINUTE: (100, 105, 99, 104, 10)})
        status, _, detail = replay(self.signal, market, self.rules)
        self.assertEqual(status, "settled")
        self.assertIs(detail["stop_hit"], False)

    def test_unlimited_hold_checks_hourly_and_resolves_a_stop_after_two_days(self):
        trigger_hour = 2 * DAY
        trigger = trigger_hour + 5 * MINUTE
        neutral = (100, 101, 99, 100, 10)
        stop_bar = (100, 101, 97, 99, 10)

        class LongHoldMarket(MarketFixture):
            def __init__(self):
                super().__init__({}, as_of_ms=trigger_hour + HOUR)
                self.minute_starts = []

            def candles(self, interval, start, end):
                if interval == "1h":
                    return {start: stop_bar if start == trigger_hour else neutral}
                self.minute_starts.append(start)
                return {stamp: stop_bar if stamp == trigger else neutral
                        for stamp in range(start, end, MINUTE)}

        market = LongHoldMarket()
        status, _, detail = replay(replace(self.signal, available_ms=0), market, ReplayRules())
        self.assertEqual(status, "settled")
        self.assertEqual(detail["exits"][0]["known_ms"], trigger + MINUTE - 1)
        self.assertIs(detail["stop_hit"], True)
        self.assertEqual(market.minute_starts, [0, trigger_hour])

    def test_position_is_pending_when_available_prices_end_before_any_exit(self):
        neutral = (100, 101, 99, 100, 10)
        market = MarketFixture({MINUTE: neutral, 2 * MINUTE: neutral}, as_of_ms=3 * MINUTE)
        status, net, detail = replay(self.signal, market, ReplayRules())
        self.assertEqual((status, net), ("pending", None))
        self.assertEqual(detail["entry_ms"], MINUTE)
        self.assertIsNone(detail["stop_hit"])

    def test_contract_adjustment_is_not_booked_as_a_profitable_exit(self):
        adjustment = ContractAdjustment(starts_ms=2 * MINUTE, resumes_ms=4 * MINUTE)
        market = MarketFixture({
            MINUTE: (100, 101, 99, 100, 10),
            4 * MINUTE: (800, 801, 799, 800, 10),
        })
        with patch.dict(CONTRACT_ADJUSTMENTS, {"BTCUSDT": (adjustment,)}):
            status, net, detail = replay(self.signal, market, ReplayRules())
        self.assertEqual((status, net), ("contract_adjustment", None))
        self.assertEqual(detail["outcome_known_ms"], adjustment.starts_ms)
        self.assertEqual(detail["exits"], [])

    def test_cooldown_is_measured_from_first_accepted_signal(self):
        second = replace(self.signal, id=2, original_ms=35 * MINUTE, side=-1)
        third = replace(self.signal, id=3, original_ms=HOUR)
        self.assertEqual(list(signal_sequence([third, second, self.signal])),
                         [(self.signal, None), (second, self.signal), (third, None)])

    def test_timeout_is_not_labeled_as_loss_or_nonfill(self):
        class UnavailableMarket(MarketFixture):
            def candle_unavailable(self, interval, timestamp):
                return True

        self.assertEqual(replay(self.signal, UnavailableMarket({}), self.rules)[:2],
                         ("market_unavailable", None))

    def test_timed_out_chunk_does_not_prevent_the_next_chunk_from_caching(self):
        class ClientFixture:
            def __init__(self):
                self.cached = []

            def get_blob(self, path):
                raise ApiError(404, "无缓存")

            def json(self, path, query, *, kline_weight):
                stamp = query["start_time"]
                if stamp == 0:
                    raise ApiError(504, "超时")
                return {"items": [{"open_time": stamp, "close_time": stamp + MINUTE - 1,
                                   "open": "100", "high": "101", "low": "99",
                                   "close": "100", "quote_volume": "5000"}]}

            def put(self, path, payload, content_type):
                self.cached.append(path)

        client = ClientFixture()
        market = Market(client, "BTCUSDT", DAY + MINUTE)
        with redirect_stderr(io.StringIO()):
            bars = market.candles("1m", 0, 8 * HOUR + MINUTE)
        self.assertEqual(list(bars), [8 * HOUR])
        self.assertTrue(market.candle_unavailable("1m", 0))
        self.assertEqual(client.cached, [f"/api/ml/cache/kline-1m/BTCUSDT/{8 * HOUR}"])

    def test_market_retries_share_rate_limit_with_archive_and_rest(self):
        client = Client("http://127.0.0.1:8080", kline_weight_per_second=1)
        now = 0.0
        attempts = []

        def sleep(delay):
            nonlocal now
            now += delay

        def open_request(req, timeout):
            attempts.append(now)
            if len(attempts) == 1:
                raise HTTPError(req.full_url, 429, "限流", {"Retry-After": "0"}, io.BytesIO(b"{}"))
            return io.BytesIO(b"{}")

        with patch("training.market.time.monotonic", side_effect=lambda: now), \
                patch("training.market.time.sleep", side_effect=sleep), \
                patch("training.market.random.uniform", return_value=0), \
                patch("training.market.DIRECT_HTTP.open", side_effect=open_request), \
                patch("training.market.ENVIRONMENT_HTTP.open", side_effect=open_request):
            client.market_archive("https://data.binance.vision/test.zip", max_bytes=1024)
            client.get_blob("/api/ml/cache/kline-1m/BTCUSDT/0")
            client.json("/api/market/klines", kline_weight=2)
            client.json("/api/market/top-long-short-account-ratio")
            client.json("/api/market/klines", kline_weight=1)

        self.assertEqual(attempts, [0.0, 0.5, 0.5, 1.0, 1.5, 3.0])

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

    def test_high_score_filter_requires_profit_in_both_calibration_periods(self):
        start = int(datetime(2026, 11, 1, tzinfo=SHANGHAI).timestamp() * 1000)
        rows, scores = [], []
        for day in range(4):
            for kind, probability, net in (("trend", .7, .02), ("range", .9, -.01 if day < 2 else .04)):
                for index in range(15):
                    stamp = start + day * DAY + index * MINUTE
                    rows.append({"signal_ms": stamp, "net_return": net, "detail": {
                        "outcome_known_ms": stamp, "strategy_type": kind, "stop_hit": net < 0,
                    }})
                    scores.append(probability)
        cutoffs, validation = select_high_score_cutoffs(rows, scores, .5)
        self.assertEqual(cutoffs, {"trend": .7})
        self.assertEqual(validation["trend"]["qualified_cutoffs"], 1)
        self.assertEqual(validation["range"]["enough_samples_cutoffs"], 1)
        self.assertEqual(validation["range"]["profitable_cutoffs"], 0)
        narrower, validation = select_high_score_cutoffs(rows, scores, .25)
        self.assertEqual(narrower, {})
        self.assertEqual(validation["range"]["tested_cutoffs"], 0)

    def test_negative_calibration_slope_does_not_reverse_base_model(self):
        train, calibration = [], []
        stamp = int(datetime(2026, 11, 1, tzinfo=SHANGHAI).timestamp() * 1000)
        for score in (0, 1):
            for _ in range(40):
                detail = {"features": {"raw": score}, "strategy_type": "trend", "outcome_known_ms": stamp}
                train.append({"net_return": 1 if score else -1, "detail": detail})
                calibration.append({"signal_ms": stamp, "net_return": -1 if score else 1, "detail": detail})
        bundle = fit(train, calibration, ("raw",))
        self.assertFalse(bundle["use_model_score"])
        self.assertAlmostEqual(*predict_rows(bundle, [train[0], train[-1]]))

    def test_probability_blends_calibration_with_training_strategy_rate(self):
        stamp = int(datetime(2026, 11, 1, tzinfo=SHANGHAI).timestamp() * 1000)
        detail = {"features": {"raw": 1}, "strategy_type": "range", "outcome_known_ms": stamp}
        train = [{"net_return": 1 if index < 20 else -1, "detail": detail} for index in range(80)]
        calibration = [{"signal_ms": stamp, "net_return": 1 if index < 30 else -1, "detail": detail}
                       for index in range(40)]
        bundle = fit(train, calibration, ("raw",))
        unblended = dict(bundle)
        del unblended["training_win_rates"]
        raw = predict_rows(unblended, train[:1])[0]
        self.assertAlmostEqual(predict_rows(bundle, train[:1])[0], (raw + .25) / 2)

    def test_replay_take_profit_rates_count_only_selected_trades_with_each_level(self):
        rows = [
            {"net_return": .01, "detail": {"outcome_known_ms": 1, "targets": [102, 104], "stop_hit": False,
                                          "exits": [{"event": "tp1"}, {"event": "breakeven"}]}},
            {"net_return": -.01, "detail": {"outcome_known_ms": 2, "targets": [102, 104, 106], "stop_hit": True,
                                           "exits": [{"event": "stop"}]}},
            {"net_return": .03, "detail": {"outcome_known_ms": 3, "targets": [102, 104, 106], "stop_hit": False,
                                          "exits": [{"event": "tp1"}, {"event": "tp2"}, {"event": "tp3"}]}},
        ]
        selected = strategy_stats(rows, [25, 25, 0])["take_profit_levels"]
        self.assertEqual(selected, {"tp1": {"count": 2, "hits": 1, "rate": .5},
                                    "tp2": {"count": 2, "hits": 0, "rate": 0},
                                    "tp3": {"count": 1, "hits": 0, "rate": 0}})
        missing = strategy_stats(rows, [25, 0, 0])["take_profit_levels"]["tp3"]
        self.assertEqual(missing, {"count": 0, "hits": 0, "rate": None})

    def test_reference_scores_do_not_enter_independent_test_metrics(self):
        start = int(datetime(2026, 11, 1, tzinfo=SHANGHAI).timestamp() * 1000)
        rows = []
        for day in range(10):
            for index in range(20):
                stamp = start + day * DAY + index * MINUTE
                rows.append({"signal_ms": stamp, "status": "settled",
                             "net_return": 0.1 if index % 2 else -0.1,
                             "detail": {"features": dict.fromkeys(FEATURES, index), "outcome_known_ms": stamp}})
        unfilled = {"signal_ms": start, "status": "no_fill", "net_return": None,
                    "detail": {"features": dict.fromkeys(FEATURES, 1)}}
        rows.append(unfilled)
        settings = {"positioning": False, "target_coverage": .5, "size_threshold": .5,
                    "high_notional_u": 25, "low_notional_u": 12}
        _, report = train_models(rows, settings)
        self.assertEqual(report["variants"]["klines"]["test"]["samples"], 40)
        self.assertEqual(report["reference_score_counts"]["klines"], 161)
        self.assertIn("klines", unfilled["detail"]["reference_scores"])
        self.assertNotIn("scores", unfilled["detail"])


if __name__ == "__main__":
    unittest.main()
