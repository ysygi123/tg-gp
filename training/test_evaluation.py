import base64
import io
import json
import unittest
from unittest.mock import Mock, patch

import joblib

from .__main__ import load_replay_models, parser, replay_unbacktested, score, train
from .grouped import fit_grouped, group_estimate, group_key
from .market import ApiError, DAY, MINUTE
from .model import evaluate, fit_candidates, predict_rows, select_high_score_cutoffs, train_models
from .strategy import DIRECTION_FEATURES, FEATURES, RATIO_FEATURES


SETTINGS = {"positioning": True, "target_coverage": .5, "size_threshold": .5,
            "high_notional_u": 25, "low_notional_u": 12}


def sample_rows():
    rows = []
    for day in range(5):
        for i in range(30):
            stamp = (day + 1) * DAY + i * MINUTE
            features = dict.fromkeys(FEATURES, i)
            if day < 4:
                features.update(dict.fromkeys(RATIO_FEATURES, i))
            rows.append({"signal_ms": stamp, "status": "settled", "net_return": .01 if i % 2 else -.01,
                         "detail": {"features": features, "outcome_known_ms": stamp + MINUTE}})
    return rows


class EvaluationTest(unittest.TestCase):
    def test_directional_candidate_must_improve_late_calibration(self):
        rows = sample_rows()
        for row in rows:
            value = int(row["net_return"] > 0)
            row["detail"]["features"] = {"constant": 0, **dict.fromkeys(DIRECTION_FEATURES, value)}
        names = ("constant", "technical_with_side")
        for row in rows:
            row["detail"]["features"]["technical_with_side"] = 0
        chosen, base = fit_candidates(rows[:90], rows[90:], names)
        self.assertEqual(chosen["feature_set"], "directional")
        self.assertEqual(chosen["features"].count("technical_with_side"), 1)
        self.assertLess(chosen["feature_validation_brier"]["directional"],
                        chosen["feature_validation_brier"]["base"])
        self.assertTrue(chosen["include_compact"])
        self.assertGreater(predict_rows(chosen, rows[1:2])[0], predict_rows(base, rows[1:2])[0])

        for row in rows:
            row["detail"]["features"].update(dict.fromkeys(DIRECTION_FEATURES, 0))
        chosen, base = fit_candidates(rows[:90], rows[90:], names)
        self.assertIs(chosen, base)
        self.assertEqual(chosen["feature_set"], "base")
        chosen, _ = fit_candidates(rows[:90], rows[90:120], names)
        self.assertEqual(chosen["feature_validation_brier"], {})

    def test_single_score_uses_saved_channel_format(self):
        client = Mock()
        client.json.return_value = {"total": 1, "items": [{
            "id": 1, "date": "2026-01-01", "gp_name": "BTCUSDT", "rc": "100", "zs": "98",
            "tp1": "102", "tp2": "104", "tp3": "0", "xuliezhuangtai_score": "0",
            "jishupingji_score": "0", "messages": {"date_unixtime": "1", "text": "4H | ▲: ↑ | ▼: 2"},
            "is_tp1": 0, "is_tp2": 0, "is_tp3": 0, "is_fail": None, "is_cancle": 0,
        }]}
        args = parser().parse_args(["score", "--run-id", "11111111-1111-4111-8111-111111111111",
                                    "--signal-id", "1", "--date", "2026-01-01", "--variant", "channel"])
        for flags, expected in [({}, None), ({"include_compact": True}, 1)]:
            artifact = io.BytesIO()
            joblib.dump({"features": ["arrow_4h"], "high_only_cutoffs": {}, **flags}, artifact)
            client.get_blob.return_value = artifact.getvalue()
            with patch("training.__main__.features", return_value={"long": 1}), \
                    patch("training.__main__.predict", return_value=[.5]) as predict:
                score(client, args)
            self.assertEqual(predict.call_args.args[1], [[expected]])

    def test_dry_run_does_not_submit_a_batch(self):
        args = parser().parse_args(["train", "--start", "2026-01-01", "--end", "2026-01-05", "--dry-run"])
        client = Mock()
        with patch("training.__main__.read_signals", return_value=[]), \
                patch("training.__main__.group_signals", return_value=({"BTCUSDT": []}, [])), \
                patch("training.__main__.analyze_symbols", return_value=([], [])), \
                patch("training.__main__.train_models", return_value=({}, {"variants": {}})):
            result = train(client, args)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["settings"]["implementation_version"], 13)
        self.assertEqual(result["settings"]["variant"], "all")
        self.assertIn("variants", result["report"])
        client.put.assert_not_called()

    def test_holdout_coverage_and_labels_do_not_decide_which_models_are_trained(self):
        rows = sample_rows()
        for row in rows[-30:]:
            row["net_return"] = .01
        _, report = train_models(rows, SETTINGS)
        self.assertTrue(report["positioning_compared"])
        full = report["variants"]["klines"]["test"]
        self.assertEqual(full["samples"], 30)
        self.assertIsNone(full["roc_auc"])
        self.assertIsNotNone(full["brier_loss"])
        for variant in ("klines", "positioning"):
            common = report["variants"][variant]["matched_test"]
            self.assertEqual(common["samples"], 0)
            for metric in ("roc_auc", "brier_loss", "mean_probability", "accuracy_at_0_5"):
                self.assertIsNone(common[metric])
            self.assertEqual(common["all_follow"]["trades"], 0)
            self.assertIsNone(common["all_follow"]["win_rate"])
        positioning = report["variants"]["positioning"]
        self.assertEqual(positioning["test"], positioning["matched_test"])

        covered = sample_rows()
        for row in covered[-30:]:
            row["detail"]["features"].update(dict.fromkeys(RATIO_FEATURES, 1))
        _, other = train_models(covered, SETTINGS)
        self.assertEqual(other["variants"]["positioning"]["test"]["samples"], 30)
        self.assertEqual([r["detail"]["scores"]["klines"] for r in rows[-30:]],
                         [r["detail"]["scores"]["klines"] for r in covered[-30:]])

    def test_minimum_test_size_and_fit_classes_are_still_required(self):
        with self.assertRaisesRegex(RuntimeError, "25"):
            train_models(sample_rows()[:-6], SETTINGS)
        for period in (slice(0, 90), slice(90, 120)):
            rows = sample_rows()
            for row in rows[period]:
                row["net_return"] = -.01
            with self.assertRaisesRegex(RuntimeError, "盈亏类别"):
                train_models(rows, SETTINGS)

    def test_probability_summary_uses_fixed_inclusive_half_threshold(self):
        rows = [{"net_return": net, "detail": {"outcome_known_ms": 1}} for net in (1, 0, -1)]
        result = evaluate(rows, [.5, .3, .7], {}, .8, 25, 12)
        self.assertAlmostEqual(result["mean_probability"], .5)
        self.assertAlmostEqual(result["accuracy_at_0_5"], 2 / 3)

    def test_outcomes_crossing_midpoint_do_not_count_towards_25(self):
        rows = [{"signal_ms": stamp, "net_return": .01,
                 "detail": {"outcome_known_ms": stamp, "strategy_type": "trend", "stop_hit": False}}
                for stamp in [DAY] * 13 + [2 * DAY] * 12]
        scores = [.7] * len(rows)
        self.assertEqual(select_high_score_cutoffs(rows, scores, 1)[0], {"trend": .7})
        rows[0]["detail"]["outcome_known_ms"] = 2 * DAY
        chosen, validation = select_high_score_cutoffs(rows, scores, 1)
        self.assertEqual(chosen, {})
        self.assertEqual(validation["trend"]["enough_samples_cutoffs"], 0)


class GroupedEvaluationTest(unittest.TestCase):
    run_id = "11111111-1111-4111-8111-111111111111"

    def setUp(self):
        self.rows = sample_rows()
        for i, row in enumerate(self.rows):
            row.update(signal_id=i+1, symbol="BTCUSDT")
            row["detail"].update(strategy_type="range", side=1, limit=100, stop=98, stop_hit=False)
            row["detail"]["features"]["trend_strategy"] = 0
        self.signal = {
            "id": 1, "date": "2026-01-01", "gp_name": "BTCUSDT", "rc": "100", "zs": "98",
            "tp1": "102", "tp2": "104", "tp3": "0", "xuliezhuangtai_score": "0",
            "jishupingji_score": "0", "messages": {"date_unixtime": "1"},
            "is_tp1": 0, "is_tp2": 0, "is_tp3": 0, "is_fail": None, "is_cancle": 0,
        }

    def test_buckets_use_limit_and_original_stop(self):
        detail = {"strategy_type": "range", "side": -1, "limit": .01, "entry_price": 1}
        for stop, expected in ((.01019999, 1), (.0102, 2), (.0103, 3), (.011, 6)):
            self.assertEqual(group_key(dict(detail, stop=stop)), ("range", -1, expected))
        self.assertEqual(group_key(dict(detail, stop=.0098, side=1)), ("range", 1, 2))
        self.assertEqual(group_estimate(fit_grouped([]), dict(detail, stop=.0102))[0], .5)

    def test_group_fit_purges_late_results_and_ignores_test_labels(self):
        for row in self.rows:
            row["detail"]["features"] = None
        self.rows[0]["detail"]["outcome_known_ms"] = self.rows[90]["signal_ms"]
        self.rows[90]["detail"]["outcome_known_ms"] = self.rows[120]["signal_ms"]
        self.rows[91]["net_return"] = -.01
        self.rows[-1]["detail"]["side"] = -1
        self.rows[-1]["detail"]["stop"] = 102
        self.rows.append({"status": "invalid_signal", "signal_ms": 0, "detail": {}})
        settings = dict(SETTINGS, variant="grouped", positioning=False)
        models, report = train_models(self.rows, settings)
        bundle = joblib.load(io.BytesIO(base64.b64decode(models["grouped"])))
        self.assertEqual(bundle["groups"], {("range", 1, 2): (59, 118)})
        metrics = report["variants"]["grouped"]
        self.assertEqual(metrics["group_fit_samples"], 118)
        self.assertAlmostEqual(metrics["group_validation"]["mean_probability"], 55/109)
        self.assertEqual(metrics["test"]["samples"], 30)
        self.assertEqual(self.rows[120]["detail"]["grouped_stats"]["count"], 118)
        self.assertNotIn("reference_scores", self.rows[120]["detail"])
        self.assertEqual(self.rows[0]["detail"]["split"], "purged")
        self.assertIn("grouped", self.rows[0]["detail"]["reference_scores"])
        self.assertEqual(self.rows[-2]["detail"]["scores"]["grouped"], .5)
        self.assertNotIn("reference_scores", self.rows[-1]["detail"])
        for row in self.rows[120:-1]:
            row["net_return"] = .01
        other, _ = train_models(self.rows, settings)
        self.assertEqual(models, other)

    def test_group_threshold_uses_whole_ties_and_preserves_strict_60_percent(self):
        rows = self.rows[:60]
        for i, row in enumerate(rows):
            row["signal_ms"] = (1 + i % 2) * DAY
            row["detail"]["outcome_known_ms"] = row["signal_ms"]
            row["net_return"] = .02
        scores = [.7] * 26 + [.6] * 34
        self.assertEqual(select_high_score_cutoffs(rows, scores, .5, grouped=True)[0], {"range": .7})
        self.assertEqual(select_high_score_cutoffs(rows, scores, .4, grouped=True)[0], {})
        result = evaluate(rows, scores, {}, .5, 25, 12)
        self.assertEqual(result["above_60"]["trades"], 26)
        self.assertEqual(result["high_scores_only"]["trades"], 0)

    def test_variant_selection_and_legacy_compatibility(self):
        settings = dict(SETTINGS, channel_features=True)
        models, full = train_models(self.rows, dict(settings, variant="all"))
        self.assertEqual(set(models), {"klines", "positioning", "channel", "grouped"})
        self.assertEqual(full["variants"]["grouped"]["matched_test"]["samples"], 0)
        self.assertEqual(full["variants"]["grouped"]["test"]["samples"], 30)
        legacy, old = train_models(self.rows, dict(settings, variant="legacy"))
        self.assertEqual(set(legacy), set(models) - {"grouped"})
        for key in legacy:
            self.assertEqual(old["variants"][key]["test"], full["variants"][key]["test"])
        self.assertNotIn("grouped_stats", self.rows[0]["detail"])
        for key in models:
            only, _ = train_models(self.rows, dict(settings, variant=key))
            self.assertEqual(list(only), [key])
            self.assertEqual(list(self.rows[0]["detail"]["reference_scores"]), [key])
        with self.assertRaisesRegex(RuntimeError, "positioning"):
            train_models(self.rows, dict(settings, variant="positioning", positioning=False))

    def test_grouped_training_all_dates_writes_new_ids_and_skips_ratio_requests(self):
        client = Mock()
        client.json.return_value = {"total": 1, "items": [self.signal]}
        client.put.return_value = b'{"id":"test"}'
        args = parser().parse_args(["train", "--all-dates", "--variant", "grouped"])
        with patch("training.__main__.analyze_symbols", return_value=(self.rows, [])) as analyze:
            train(client, args)
            train(client, args)
        self.assertNotEqual(*[call.args[0] for call in client.put.call_args_list])
        payload = json.loads(client.put.call_args.args[1])
        self.assertEqual(client.json.call_args.args[1], {"all_dates": 1})
        self.assertFalse(analyze.call_args.args[6])
        self.assertTrue(analyze.call_args.kwargs["grouped_only"])
        self.assertEqual(payload["settings"]["variants"], ["grouped"])
        self.assertEqual(list(payload["models"]), ["grouped"])

    def test_grouped_single_and_partial_replay_use_saved_counts(self):
        models, report = train_models(self.rows, dict(SETTINGS, variant="grouped", positioning=False))
        client = Mock()
        client.get_blob.return_value = base64.b64decode(models["grouped"])
        client.json.return_value = {"items": [self.signal], "total": 1}
        args = parser().parse_args(["score", "--date", self.signal["date"], "--run-id", self.run_id,
                                    "--signal-id", "1", "--variant", "grouped"])
        with patch("training.__main__.Market") as market:
            result = score(client, args)
            market.assert_not_called()
        self.assertEqual(result["grouped_stats"]["count"], 120)
        client.json.return_value = {"settings": {"implementation_version": 13}, "report": report}
        client.put.return_value = b'{"id":"new"}'
        new_row = {"signal_ms": 1, "signal_id": 1, "status": "pending", "net_return": None,
                   "detail": {"side": 1, "limit": 100, "stop": 98, "strategy_type": "range", "features": None}}
        for dry in (True, False):
            flags = ["--dry-run"] if dry else []
            args = parser().parse_args(["replay", "--variant", "grouped", "--symbol", "btcusdt.p",
                                        "--start", "2026-01-01", "--end", "2026-01-01", *flags])
            with patch("training.__main__.read_signal_page", side_effect=[
                    {"backtest_run_id": self.run_id, "unbacktested": True, "items": [self.signal]},
                    {"items": [self.signal]}]) as read, \
                    patch("training.__main__.analyze_symbols", return_value=([new_row], [])):
                output = replay_unbacktested(client, args)
            self.assertEqual(read.call_args_list[0].args[1]["symbol"], "BTCUSDT")
            self.assertEqual(output["variants"], ["grouped"])
            if dry:
                client.put.assert_not_called()
        payload = json.loads(client.put.call_args.args[1])
        self.assertEqual(payload["settings"]["replay"]["variants"], ["grouped"])
        self.assertEqual(payload["base_run_id"], self.run_id)
        self.assertEqual(new_row["detail"]["reference_scores"], {"grouped": result["score"]})
        self.assertEqual(new_row["detail"]["grouped_stats"], result["grouped_stats"])
        self.assertNotIn("scores", new_row["detail"])
        self.assertNotIn("models", payload)

    def test_unavailable_grouped_model_never_silently_falls_back(self):
        client = Mock()
        client.get_blob.side_effect = ApiError(404, "missing")
        with self.assertRaisesRegex(RuntimeError, "缺少 grouped"):
            load_replay_models(client, self.run_id, "grouped")
        client.get_blob.assert_called_once_with(f"/api/ml/runs/{self.run_id}/models/grouped")
