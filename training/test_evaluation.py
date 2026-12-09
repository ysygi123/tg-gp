import io
import unittest
from unittest.mock import Mock, patch

import joblib

from .__main__ import parser, score, train
from .market import DAY, MINUTE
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
        self.assertEqual(result["settings"]["implementation_version"], 12)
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
