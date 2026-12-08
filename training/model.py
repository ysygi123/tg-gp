import base64
import io
from collections import Counter
from datetime import datetime, time

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from threadpoolctl import threadpool_limits

from .channel import CHANNEL_FEATURES
from .strategy import FEATURES, RATIO_FEATURES, SHANGHAI


def matrix(rows, names):
    return [[row["detail"]["features"][name] for name in names] for row in rows]


def wins(rows):
    return [int(row["net_return"] > 0) for row in rows]


def predict(bundle, values):
    with threadpool_limits(limits=1):
        raw = bundle["estimator"].decision_function(values).reshape(-1, 1)
        return bundle["calibrator"].predict_proba(raw)[:, 1]


def fit(train, validation, names):
    with threadpool_limits(limits=1):
        estimator = HistGradientBoostingClassifier(
            max_iter=100, max_depth=3, max_leaf_nodes=7, min_samples_leaf=15,
            learning_rate=0.06, l2_regularization=1, early_stopping=False, random_state=0,
        )
        estimator.fit(matrix(train, names), wins(train))
        raw = estimator.decision_function(matrix(validation, names)).reshape(-1, 1)
        calibrator = LogisticRegression().fit(raw, wins(validation))
    return {"estimator": estimator, "calibrator": calibrator, "features": names}


def split_rows(rows):
    dates = sorted({datetime.fromtimestamp(row["signal_ms"] / 1000, SHANGHAI).date()
                    for row in rows if row["signal_ms"]})
    if len(dates) < 5:
        raise RuntimeError("按时间划分训练、校准和回测至少需要覆盖 5 个本地日期")
    boundaries = [datetime.combine(dates[int(len(dates) * pct)], time.min, SHANGHAI) for pct in (0.6, 0.8)]
    valid_ms, test_ms = [int(boundary.timestamp() * 1000) for boundary in boundaries]
    splits = {"train": [], "validation": [], "test": []}
    counts = Counter()
    for row in rows:
        if row["status"] != "settled" or not row["detail"]["features"]:
            continue
        stamp = row["signal_ms"]
        known_at = row["detail"]["outcome_known_ms"]
        if stamp < valid_ms and known_at < valid_ms:
            split = "train"
        elif valid_ms <= stamp < test_ms and known_at < test_ms:
            split = "validation"
        elif stamp >= test_ms:
            split = "test"
        else:
            split = "purged"
        row["detail"]["split"] = split
        counts[split] += 1
        if split in splits:
            splits[split].append(row)
    return splits, {
        "validation_start": boundaries[0].isoformat(), "test_start": boundaries[1].isoformat(),
        "eligible_counts": dict(counts),
    }


def enough(splits):
    for name, minimum in (("train", 80), ("validation", 25), ("test", 25)):
        rows = splits[name]
        if len(rows) < minimum or len(set(wins(rows))) < 2:
            return False
    return True


def strategy_stats(rows, sizes):
    trades = [(row, size) for row, size in zip(rows, sizes) if size > 0]
    trades.sort(key=lambda item: item[0]["detail"]["outcome_known_ms"])
    changes = {}
    for row, size in trades:
        stamp = row["detail"]["outcome_known_ms"]
        changes[stamp] = changes.get(stamp, 0.0) + row["net_return"] * size
    equity = peak = drawdown = 0.0
    for pnl in changes.values():
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    count = len(trades)
    return {
        "trades": count, "coverage": count / len(rows) if rows else None,
        "wins": sum(row["net_return"] > 0 for row, _ in trades),
        "win_rate": sum(row["net_return"] > 0 for row, _ in trades) / count if count else None,
        "total_notional_u": sum(size for _, size in trades), "net_pnl_u": equity,
        "average_net_pnl_u": equity / count if count else None, "realized_max_drawdown_u": drawdown,
    }


def evaluate(rows, scores, cutoff, threshold, high, low):
    actual = wins(rows)
    return {
        "samples": len(rows),
        "brier_loss": float(brier_score_loss(actual, scores)),
        "roc_auc": float(roc_auc_score(actual, scores)) if len(set(actual)) == 2 else None,
        "all_follow": strategy_stats(rows, [high] * len(rows)),
        "score_sizing": strategy_stats(rows, [high if p >= threshold else low for p in scores]),
        "high_scores_only": strategy_stats(rows, [high if p >= cutoff else 0 for p in scores]),
    }


def by_strategy(rows, scores, cutoff, high):
    result = {}
    for kind in ("range", "trend"):
        pairs = [(row, probability) for row, probability in zip(rows, scores)
                 if row["detail"].get("strategy_type") == kind]
        if pairs:
            records, probabilities = zip(*pairs)
            result[kind] = {
                "all_follow": strategy_stats(records, [high] * len(records)),
                "high_scores_only": strategy_stats(records, [high if p >= cutoff else 0 for p in probabilities]),
            }
    return result


def channel_rule_stats(rows, notional):
    result = {}
    for name, candidates in [("all", rows)] + [
        (kind, [row for row in rows if row["detail"].get("strategy_type") == kind])
        for kind in ("range", "trend")
    ]:
        either, both = [], []
        for row in candidates:
            vector = row["detail"]["features"]
            passed = (vector.get("sequence_rule") == 1, vector.get("technical_rule") == 1)
            either.append(notional if any(passed) else 0)
            both.append(notional if all(passed) else 0)
        result[name] = {"either": strategy_stats(candidates, either),
                        "both": strategy_stats(candidates, both)}
    return result


def train_models(rows, settings):
    full, report = split_rows(rows)
    if not enough(full):
        raise RuntimeError(f"有效样本或盈亏类别不足，分段计数 {report['eligible_counts']}")
    matched = {name: [row for row in split if all(key in row["detail"]["features"] for key in RATIO_FEATURES)]
               for name, split in full.items()}
    compare_ratios = settings["positioning"] and enough(matched)
    train_data = matched if compare_ratios else full
    report["matched_counts"] = {name: len(split) for name, split in matched.items()}
    report["fit_and_calibrate_counts"] = {name: len(train_data[name]) for name in ("train", "validation")}
    report["positioning_compared"] = compare_ratios
    report["variants"] = {}
    report["reference_score_counts"] = {}
    models = {}
    variants = {"klines": FEATURES}
    if compare_ratios:
        variants["positioning"] = (*FEATURES, *RATIO_FEATURES)
    if settings.get("channel_features"):
        report["channel_rules"] = channel_rule_stats(train_data["test"], settings["high_notional_u"])
        observed = tuple(name for name in CHANNEL_FEATURES
                         if any(row["detail"]["features"].get(name) is not None for row in train_data["train"]))
        if observed:
            variants["channel"] = (*variants.get("positioning", FEATURES), *observed)
            report["channel_fields_without_training_samples"] = sorted(set(CHANNEL_FEATURES) - set(observed))
    for variant, names in variants.items():
        bundle = fit(train_data["train"], train_data["validation"], names)
        cutoff = float(np.quantile(predict(bundle, matrix(train_data["validation"], names)),
                                   1 - settings["target_coverage"]))
        bundle["high_only_cutoff"] = cutoff
        scored = full["test"] if variant == "klines" else train_data["test"]
        scores = predict(bundle, matrix(scored, names))
        for row, score in zip(scored, scores):
            row["detail"].setdefault("scores", {})[variant] = float(score)

        required_features = set(names)
        reference = [
            row for row in rows
            if variant not in row["detail"].get("scores", {})
            and required_features.issubset(row["detail"].get("features") or {})
        ]
        if reference:
            probabilities = predict(bundle, matrix(reference, names))
            for row, probability in zip(reference, probabilities):
                row["detail"].setdefault("reference_scores", {})[variant] = float(probability)
        report["reference_score_counts"][variant] = len(reference)

        args = (cutoff, settings["size_threshold"], settings["high_notional_u"], settings["low_notional_u"])
        metrics = {"high_only_cutoff": cutoff, "test": evaluate(scored, scores, *args)}
        if compare_ratios:
            common_scores = [row["detail"]["scores"][variant] for row in matched["test"]]
            metrics["matched_test"] = evaluate(matched["test"], common_scores, *args)
        if settings.get("channel_features"):
            metrics["by_strategy"] = by_strategy(train_data["test"],
                [row["detail"]["scores"][variant] for row in train_data["test"]], cutoff, settings["high_notional_u"])
        report["variants"][variant] = metrics

        buffer = io.BytesIO()
        joblib.dump(bundle, buffer, compress=3)
        models[variant] = base64.b64encode(buffer.getvalue()).decode()
    return models, report
