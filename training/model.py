import base64
import io
from collections import Counter
from datetime import datetime, time
from itertools import product

import joblib
import numpy as np
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import QuantileTransformer
from threadpoolctl import threadpool_limits

from .channel import CHANNEL_FEATURES
from .grouped import fit_grouped, group_estimate
from .strategy import DIRECTION_FEATURES, FEATURES, RATIO_FEATURES, SHANGHAI


LEGACY_VARIANTS = ("klines", "positioning", "channel")
VARIANTS = (*LEGACY_VARIANTS, "grouped")
STRATEGY_TYPES = ("range", "trend", "unknown")
TAKE_PROFIT_LEVELS = ("tp1", "tp2", "tp3")
MIN_CALIBRATION_SAMPLES = 25
MIN_FILTER_TRADES = 25
MIN_FILTER_TRADES_PER_PERIOD = 10


def requested_variants(choice):
    if choice == "all":
        return VARIANTS
    if choice == "legacy":
        return LEGACY_VARIANTS
    if choice not in VARIANTS:
        raise ValueError(f"未知评分模型 {choice}")
    return (choice,)


def matrix(rows, names):
    return [[row["detail"]["features"][name] for name in names] for row in rows]


def wins(rows):
    return [int(row["net_return"] > 0) for row in rows]


def strategy_type(row):
    return row["detail"].get("strategy_type") or "unknown"


def calibration_inputs(raw, kinds, use_model_score):
    groups = np.asarray([[kind == "range", kind == "trend"] for kind in kinds])
    return np.column_stack((raw, groups)) if use_model_score else groups


def model_logits(estimator, values):
    if isinstance(estimator, Pipeline):
        # The linear model has one coefficient vector for the binary outcome.
        transformed = estimator[:-1].transform(values)
        return (transformed * estimator[-1].coef_[0]).sum(axis=1) + estimator[-1].intercept_[0]
    return estimator.decision_function(values)


def predict(bundle, values, kinds=None):
    with threadpool_limits(limits=1):
        calibrator = bundle["calibrator"]
        if "use_model_score" not in bundle:
            raw = bundle["estimator"].decision_function(values).reshape(-1, 1)
            return calibrator.predict_proba(raw)[:, 1]
        use_model_score = bundle["use_model_score"]
        raw = model_logits(bundle["estimator"], values) if use_model_score else None
        inputs = calibration_inputs(raw, kinds, use_model_score)
        calibrated = expit((inputs * calibrator.coef_[0]).sum(axis=1) + calibrator.intercept_[0])
        if "training_win_rates" in bundle:
            rates = bundle["training_win_rates"]
            prior = np.array([rates.get(kind, rates["all"]) for kind in kinds])
            calibrated = (calibrated + prior) / 2
        return calibrated


def predict_rows(bundle, rows):
    if bundle.get("estimator_family") == "grouped":
        return np.array([group_estimate(bundle, row["detail"])[0] for row in rows])
    return predict(bundle, matrix(rows, bundle["features"]), [strategy_type(row) for row in rows])


def save_scores(bundle, rows, variant, field):
    if not rows:
        return []
    if variant == "grouped":
        scores = []
        for row in rows:
            score, stats = group_estimate(bundle, row["detail"])
            row["detail"]["grouped_stats"] = stats
            scores.append(score)
    else:
        scores = predict_rows(bundle, rows)
    for row, score in zip(rows, scores):
        row["detail"].setdefault(field, {})[variant] = float(score)
    return scores


def score_references(bundle, rows, variant):
    required = set(bundle["features"])

    def eligible(detail):
        if variant == "grouped":
            return all(k in detail for k in ("limit", "stop", "side"))
        return required.issubset(detail.get("features") or {})

    reference = [
        row for row in rows
        if variant not in row["detail"].get("scores", {})
        and eligible(row["detail"])
    ]
    save_scores(bundle, reference, variant, "reference_scores")
    return len(reference)


def calibrate(estimator, rows, names, training_win_rates):
    raw = model_logits(estimator, matrix(rows, names))
    kinds = [strategy_type(row) for row in rows]
    labels = wins(rows)
    calibrator = LogisticRegression(solver="liblinear", intercept_scaling=10)
    calibrator.fit(calibration_inputs(raw, kinds, True), labels)
    use_model_score = bool(calibrator.coef_[0, 0] > 0)
    if not use_model_score:
        calibrator.fit(calibration_inputs(raw, kinds, False), labels)
    return {"estimator": estimator, "calibrator": calibrator, "features": names,
            "use_model_score": use_model_score, "training_win_rates": training_win_rates}


def calibration_periods(rows):
    dates = sorted({datetime.fromtimestamp(row["signal_ms"] / 1000, SHANGHAI).date() for row in rows})
    if len(dates) < 2:
        return [], []
    midpoint = datetime.combine(dates[len(dates) // 2], time.min, SHANGHAI)
    midpoint_ms = int(midpoint.timestamp() * 1000)
    early = [row["signal_ms"] < midpoint_ms and row["detail"]["outcome_known_ms"] < midpoint_ms for row in rows]
    late = [row["signal_ms"] >= midpoint_ms for row in rows]
    return early, late


def fit(train, validation, names):
    labels = wins(train)
    totals = Counter(strategy_type(row) for row in train)
    positives = Counter(strategy_type(row) for row, label in zip(train, labels) if label)
    rates = {kind: positives[kind] / count for kind, count in totals.items()}
    rates["all"] = sum(labels) / len(labels)
    with threadpool_limits(limits=1):
        estimator = HistGradientBoostingClassifier(
            max_iter=100, max_depth=3, max_leaf_nodes=7, min_samples_leaf=15,
            learning_rate=0.06, l2_regularization=1, early_stopping=False, random_state=0,
        )
        values = matrix(train, names)
        estimator.fit(values, labels)
        family = "hist_gradient_boosting"
        early, late = calibration_periods(validation)
        first = [row for row, include in zip(validation, early) if include]
        last = [row for row, include in zip(validation, late) if include]
        comparison = {}
        if all(len(period) >= MIN_CALIBRATION_SAMPLES and len(set(wins(period))) == 2 for period in (first, last)):
            linear = make_pipeline(
                QuantileTransformer(n_quantiles=min(len(train), 100), output_distribution="normal", random_state=0),
                SimpleImputer(strategy="constant", fill_value=0, keep_empty_features=True),
                LogisticRegression(solver="liblinear", C=.05),
            ).fit(values, labels)
            choices = {family: estimator, "logistic_regression": linear}
            outcomes = wins(last)
            for candidate, model in choices.items():
                early_bundle = calibrate(model, first, names, rates)
                comparison[candidate] = float(brier_score_loss(outcomes, predict_rows(early_bundle, last)))
            family = min(comparison, key=comparison.get)
            estimator = choices[family]
        bundle = calibrate(estimator, validation, names, rates)
    bundle.update({"estimator_family": family, "estimator_validation_brier": comparison})
    return bundle


def fit_candidates(train, validation, names):
    """Compare on the same late calibration rows. Ties keep the original inputs."""
    base = fit(train, validation, names)
    candidates = {"base": base}
    if base["estimator_validation_brier"] and all(
            all(key in row["detail"]["features"] for key in DIRECTION_FEATURES)
            for group in (train, validation) for row in group):
        expanded = tuple(dict.fromkeys((*names, *DIRECTION_FEATURES)))
        candidates["directional"] = fit(train, validation, expanded)
    losses = {key: min(model["estimator_validation_brier"].values())
              for key, model in candidates.items() if model["estimator_validation_brier"]}
    selected = min(losses, key=losses.get) if losses else "base"
    bundle = candidates[selected]
    bundle.update(feature_set=selected, feature_validation_brier=losses, include_compact=True)
    return bundle, base


def split_rows(rows, *, grouped_only=False):
    dates = sorted({datetime.fromtimestamp(row["signal_ms"] / 1000, SHANGHAI).date()
                    for row in rows if row["signal_ms"]})
    if len(dates) < 5:
        raise RuntimeError("按时间划分训练、校准和回测至少需要覆盖 5 个本地日期")
    boundaries = [datetime.combine(dates[int(len(dates) * pct)], time.min, SHANGHAI) for pct in (0.6, 0.8)]
    valid_ms, test_ms = [int(boundary.timestamp() * 1000) for boundary in boundaries]
    splits = {"train": [], "validation": [], "test": []}
    counts = Counter()
    for row in rows:
        if row["status"] != "settled" or (not grouped_only and not row["detail"]["features"]):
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


def enough_for_fit(splits):
    for name, minimum in (("train", 80), ("validation", MIN_CALIBRATION_SAMPLES)):
        rows = splits[name]
        if len(rows) < minimum or len(set(wins(rows))) < 2:
            return False
    return True


def stop_rate(rows):
    outcomes = [row["detail"].get("stop_hit") for row in rows]
    if not outcomes or None in outcomes:
        return None
    return sum(outcomes) / len(outcomes)


def select_high_score_cutoffs(rows, scores, max_coverage, *, grouped=False):
    validation = {kind: {"tested_cutoffs": 0, "enough_samples_cutoffs": 0,
                         "profitable_cutoffs": 0, "qualified_cutoffs": 0} for kind in STRATEGY_TYPES}
    early, late = calibration_periods(rows)
    baselines = [stop_rate([row for row, include in zip(rows, period) if include]) for period in (early, late)]
    if None in baselines:
        return {}, validation

    budget = int(len(rows) * max_coverage)
    options = [[] for _ in STRATEGY_TYPES]
    for kind, candidates in zip(STRATEGY_TYPES, options):
        counts = validation[kind]
        candidates.append((None, 0, 0.0))
        group = [(row, float(score), first, last)
                 for row, score, first, last in zip(rows, scores, early, late) if strategy_type(row) == kind]
        ranked = sorted((score for _, score, _, _ in group), reverse=True)
        cutoffs = set()
        # A grouped score has at most 14 distinct levels per strategy. Check
        # the ends of whole tied groups instead of splitting them at a rank.
        sizes = (budget, budget // 2, budget // 4)
        if grouped:
            sizes = [i for i in range(1, min(budget, len(ranked)) + 1)
                     if i == len(ranked) or ranked[i - 1] > ranked[i]]
        for count in sizes:
            if min(count, len(group)) < MIN_FILTER_TRADES:
                continue
            cutoff = ranked[min(count, len(group)) - 1]
            selected = [(row, first, last) for row, score, first, last in group if score >= cutoff]
            if len(selected) > count or cutoff in cutoffs:
                continue
            cutoffs.add(cutoff)
            counts["tested_cutoffs"] += 1
            periods = ([row for row, first, _ in selected if first], [row for row, _, last in selected if last])
            # The coverage cap applies to all selected signals. Only outcomes
            # valid in their own period count towards the evidence minimum.
            if (sum(map(len, periods)) < MIN_FILTER_TRADES or
                    any(len(period) < MIN_FILTER_TRADES_PER_PERIOD for period in periods)):
                continue
            counts["enough_samples_cutoffs"] += 1
            if any(sum(row["net_return"] for row in period) <= 0 for period in periods):
                continue
            counts["profitable_cutoffs"] += 1
            if any(stop_rate(period) > baseline for period, baseline in zip(periods, baselines)):
                continue
            counts["qualified_cutoffs"] += 1
            pnl = sum(row["net_return"] for period in periods for row in period)
            candidates.append((cutoff, len(selected), pnl))

    best = max((combination for combination in product(*options)
                if sum(count for _, count, _ in combination) <= budget),
               key=lambda combination: sum(pnl for _, _, pnl in combination))
    chosen = {kind: cutoff for kind, (cutoff, _, _) in zip(STRATEGY_TYPES, best) if cutoff is not None}
    return chosen, validation


def passes_high_score(probability, cutoff):
    return cutoff is not None and probability >= cutoff


def strategy_stats(rows, sizes):
    trades = [(row, size) for row, size in zip(rows, sizes) if size > 0]
    trades.sort(key=lambda item: item[0]["detail"]["outcome_known_ms"])
    changes = {}
    target_counts = Counter()
    target_hits = Counter()
    for row, size in trades:
        detail = row["detail"]
        stamp = detail["outcome_known_ms"]
        changes[stamp] = changes.get(stamp, 0.0) + row["net_return"] * size
        configured = TAKE_PROFIT_LEVELS[:len(detail.get("targets", ()))]
        exits = {exit["event"] for exit in detail.get("exits", ())}
        target_counts.update(configured)
        target_hits.update(level for level in configured if level in exits)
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
        "stop_rate": stop_rate([row for row, _ in trades]),
        "take_profit_levels": {
            level: {"count": target_counts[level], "hits": target_hits[level],
                    "rate": target_hits[level] / target_counts[level] if target_counts[level] else None}
            for level in TAKE_PROFIT_LEVELS
        },
        "total_notional_u": sum(size for _, size in trades), "net_pnl_u": equity,
        "average_net_pnl_u": equity / count if count else None, "realized_max_drawdown_u": drawdown,
    }


def probability_metrics(rows, scores):
    actual = wins(rows)
    return {
        "samples": len(rows),
        "mean_probability": float(np.mean(scores)) if rows else None,
        "accuracy_at_0_5": float(np.mean((np.asarray(scores) >= .5) == actual)) if rows else None,
        "brier_loss": float(brier_score_loss(actual, scores)) if rows else None,
        "roc_auc": float(roc_auc_score(actual, scores)) if len(set(actual)) == 2 else None,
    }


def evaluate(rows, scores, cutoffs, threshold, high, low):
    approved = [passes_high_score(probability, cutoffs.get(strategy_type(row)))
                for row, probability in zip(rows, scores)]
    return {
        **probability_metrics(rows, scores),
        "all_follow": strategy_stats(rows, [high] * len(rows)),
        "above_60": strategy_stats(rows, [high if p > .6 else 0 for p in scores]),
        "score_sizing": strategy_stats(rows, [high if allowed and p >= threshold else low
                                              for p, allowed in zip(scores, approved)]),
        "high_scores_only": strategy_stats(rows, [high if allowed else 0 for allowed in approved]),
    }


def by_strategy(rows, scores, cutoffs, high):
    result = {}
    for kind in ("range", "trend"):
        pairs = [(row, probability) for row, probability in zip(rows, scores)
                 if row["detail"].get("strategy_type") == kind]
        if pairs:
            records, probabilities = zip(*pairs)
            result[kind] = {
                "all_follow": strategy_stats(records, [high] * len(records)),
                "high_scores_only": strategy_stats(records, [high if passes_high_score(p, cutoffs.get(kind)) else 0
                                                            for p in probabilities]),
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


def fit_variant(variant, train, calibration, names, coverage):
    if variant == "grouped":
        # Calibration outcomes must not influence their own predictions.
        initial = fit_grouped(train)
        probs = predict_rows(initial, calibration)
        cutoffs, validation = select_high_score_cutoffs(calibration, probs, coverage, grouped=True)
        bundle = fit_grouped(train + calibration)
        metrics = {"feature_set": "strategy_side_stop_bin", "group_count": len(bundle["groups"]),
                   "group_fit_samples": len(train) + len(calibration),
                   "group_validation": probability_metrics(calibration, probs)}
        base = None
    else:
        bundle, base = fit_candidates(train, calibration, names)
        cutoffs, validation = select_high_score_cutoffs(calibration, predict_rows(bundle, calibration), coverage)
        metrics = {"feature_set": bundle["feature_set"],
                   "feature_validation_brier": bundle["feature_validation_brier"],
                   "calibration_uses_model_score": bundle["use_model_score"],
                   "estimator_validation_brier": bundle["estimator_validation_brier"]}
    bundle["high_only_cutoffs"] = cutoffs
    metrics.update(high_only_cutoffs=cutoffs, high_only_validation=validation,
                   estimator_family=bundle["estimator_family"])
    return bundle, base, metrics


def train_models(rows, settings):
    default = "all" if settings.get("implementation_version", 0) >= 13 else "legacy"
    selected = requested_variants(settings.get("variant", default))
    # A repeated fit on a replay snapshot must not carry previous model scores.
    for row in rows:
        for field in ("scores", "reference_scores", "split", "grouped_stats"):
            row["detail"].pop(field, None)
    full, report = split_rows(rows, grouped_only=selected == ("grouped",))
    if not enough_for_fit(full):
        raise RuntimeError(f"训练或校准样本、盈亏类别不足，分段计数 {report['eligible_counts']}")
    if len(full["test"]) < 25:
        raise RuntimeError(f"独立测试至少需要 25 笔有效样本，分段计数 {report['eligible_counts']}")
    matched = {name: [row for row in split if all(key in (row["detail"].get("features") or {}) for key in RATIO_FEATURES)]
               for name, split in full.items()}
    compare_ratios = (settings["positioning"] and ("positioning" in selected or "channel" in selected)
                      and enough_for_fit(matched))
    train_data = matched if compare_ratios else full
    report["matched_counts"] = {name: len(split) for name, split in matched.items()}
    report["fit_and_calibrate_counts"] = {name: len(train_data[name]) for name in ("train", "validation")}
    report["positioning_compared"] = compare_ratios
    report["variants"] = {}
    report["reference_score_counts"] = {}
    models = {}
    variants = {}
    if "klines" in selected:
        variants["klines"] = FEATURES
    if "positioning" in selected and compare_ratios:
        variants["positioning"] = (*FEATURES, *RATIO_FEATURES)
    if "channel" in selected and settings.get("channel_features"):
        report["channel_rules"] = channel_rule_stats(train_data["test"], settings["high_notional_u"])
        observed = tuple(name for name in CHANNEL_FEATURES
                         if any(row["detail"]["features"].get(name) is not None for row in train_data["train"]))
        if observed:
            variants["channel"] = (*FEATURES, *(RATIO_FEATURES if compare_ratios else ()), *observed)
            report["channel_fields_without_training_samples"] = sorted(set(CHANNEL_FEATURES) - set(observed))
    if "grouped" in selected:
        variants["grouped"] = ()
    if not variants:
        raise RuntimeError(f"缺少 {selected[0]} 模型所需的训练或校准数据，无法生成该批次")
    for variant, names in variants.items():
        calibration = train_data["validation"]
        bundle, base, metrics = fit_variant(variant, train_data["train"], calibration, names,
                                            settings["target_coverage"])
        cutoffs = bundle["high_only_cutoffs"]
        scored = full["test"] if variant in ("klines", "grouped") else train_data["test"]
        scores = save_scores(bundle, scored, variant, "scores")

        report["reference_score_counts"][variant] = score_references(bundle, rows, variant)

        sizing = (settings["size_threshold"], settings["high_notional_u"], settings["low_notional_u"])
        test = evaluate(scored, scores, cutoffs, *sizing)
        metrics["test"] = test
        if base is not None:
            metrics["base_features_test"] = test
            if bundle is not base:
                base_cutoffs, _ = select_high_score_cutoffs(calibration, predict_rows(base, calibration),
                                                           settings["target_coverage"])
                base_scores = predict_rows(base, scored) if scored else []
                metrics["base_features_test"] = evaluate(scored, base_scores, base_cutoffs, *sizing)
            rates = bundle["training_win_rates"]
            prior = [rates.get(strategy_type(row), rates["all"]) for row in scored]
            metrics["strategy_prior_test"] = probability_metrics(scored, prior)
        else:
            for label, side in (("long", 1), ("short", -1)):
                records = [r for r in scored if r["detail"]["side"] == side]
                probabilities = [r["detail"]["scores"][variant] for r in records]
                metrics.setdefault("by_direction", {})[label] = evaluate(records, probabilities, cutoffs, *sizing)
        if compare_ratios:
            common_scores = [row["detail"]["scores"][variant] for row in matched["test"]]
            metrics["matched_test"] = evaluate(matched["test"], common_scores, cutoffs, *sizing)
        comparison = train_data["test"]
        metrics["by_strategy"] = by_strategy(comparison, [row["detail"]["scores"][variant] for row in comparison],
                                             cutoffs, settings["high_notional_u"])
        report["variants"][variant] = metrics

        buffer = io.BytesIO()
        joblib.dump(bundle, buffer, compress=3)
        models[variant] = base64.b64encode(buffer.getvalue()).decode()
    return models, report
