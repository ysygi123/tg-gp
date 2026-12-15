"""只读复核第 12 版回测快照。输入和运行方法见 score-review-2026-12-14.md。"""

import json
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import numpy as np

from training.channel import CHANNEL_FEATURES
from training.model import enough_for_fit, fit_candidates, predict_rows, probability_metrics, wins
from training.strategy import FEATURES, RATIO_FEATURES, SHANGHAI

VARIANTS = ("klines", "positioning", "channel")
CANDIDATE = "策略类型 × 多空 × 止损距离"


def midnight(day):
    return int(datetime.combine(day, time.min, SHANGHAI).timestamp() * 1000)


def signal_day(row):
    return datetime.fromtimestamp(row["signal_ms"] / 1000, SHANGHAI).date()


def dashboard_high(row):
    detail = row["detail"]
    scores = {**detail.get("reference_scores", {}), **detail.get("scores", {})}
    return all(scores.get(k, 0) > .6 for k in VARIANTS)


def split(rows, start, end):
    boundary = midnight(start - timedelta(days=5))
    cutoff, until = midnight(start), midnight(end)
    train, calibration, test = [], [], []
    for row in rows:
        timestamp = row["signal_ms"]
        known = row["detail"]["outcome_known_ms"]
        if timestamp < boundary and known < boundary:
            train.append(row)
        elif boundary <= timestamp < cutoff and known < cutoff:
            calibration.append(row)
        elif cutoff <= timestamp < until:
            test.append(row)
    return train, calibration, test


def distance_bin(row):
    # 用原始挂单价，避免实际成交价带来未来信息和浮点边界误差。
    detail = row["detail"]
    entry, stop = Decimal(str(detail["limit"])), Decimal(str(detail["stop"]))
    return min(6, int(100 * abs(entry - stop) // entry))


def group_score(history, test, key):
    totals = Counter(key(row) for row in history)
    positives = Counter(key(row) for row in history if row["net_return"] > 0)
    return [(positives[group] + 10) / (totals[group] + 20) for group in map(key, test)]


def type_and_side(row):
    return row["detail"]["strategy_type"], row["detail"]["side"]


def compare(train, calibration, test, *, saved=False):
    if not enough_for_fit({"train": train, "validation": calibration}) or not test:
        raise ValueError("训练、校准或测试样本不足")
    # 全部模型只使用相同的两段历史，跨段样本均剔除。
    history = train + calibration
    scores = {
        "止损距离": group_score(history, test, distance_bin),
        "策略类型 × 多空": group_score(history, test, type_and_side),
        CANDIDATE: group_score(history, test, lambda r: (*type_and_side(r), distance_bin(r))),
    }
    observed = tuple(f for f in CHANNEL_FEATURES if any(r["detail"]["features"].get(f) is not None for r in train))
    for model, names in (("klines", FEATURES), ("positioning", FEATURES + RATIO_FEATURES),
                         ("channel", FEATURES + RATIO_FEATURES + observed)):
        if saved:
            scores[model] = [r["detail"]["scores"][model] for r in test]
        else:
            fitted, _ = fit_candidates(train, calibration, names)
            scores[model] = predict_rows(fitted, test)
    return [(row, {key: float(values[i]) for key, values in scores.items()}) for i, row in enumerate(test)]


def result(rows):
    if not rows:
        return "0 笔"
    count = sum(wins(rows))
    net = 25 * sum(row["net_return"] for row in rows)
    return f"{count}/{len(rows)} ({count / len(rows):.2%}) {net:+.2f} U"


def summary(pairs):
    rows, scores = zip(*pairs)
    if len({r["signal_id"] for r in rows}) != len(rows):
        raise ValueError("测试样本重复")
    print("全部", result(rows))
    for key in scores[0]:
        metrics = probability_metrics(rows, [s[key] for s in scores])
        auc = metrics["roc_auc"]
        selected = [r for r, s in pairs if s[key] > .6]
        print(key, f'Brier {metrics["brier_loss"]:.5f}', "AUC", "—" if auc is None else f"{auc:.4f}",
              "超过 60%", result(selected))
    joint = [r for r, s in pairs if all(s[k] > .6 for k in VARIANTS)]
    selected = [r for r, s in pairs if s[CANDIDATE] > .6]
    print("三版均超过 60%", result(joint))
    print("三版高分构成", Counter(map(type_and_side, joint)))
    print("分组高分构成", Counter(map(type_and_side, selected)))
    print("分组高分剔除 12 月 7 日", result([r for r in selected if signal_day(r) != date(2026, 12, 7)]))
    print("距离在 [2%, 3%)", result([r for r in rows if distance_bin(r) == 2]))


def daily_interval(pairs, baseline="klines", candidate=CANDIDATE):
    # 对同一信号日的两组预测成对采样。每次用抽中的总笔数加权。
    days = {}
    for row, scores in pairs:
        day = signal_day(row)
        actual = int(row["net_return"] > 0)
        difference = (scores[candidate] - actual) ** 2 - (scores[baseline] - actual) ** 2
        days.setdefault(day, []).append(difference)
    sums = np.array([sum(values) for values in days.values()])
    counts = np.array([len(values) for values in days.values()])
    samples = np.random.default_rng(12).integers(len(days), size=(20000, len(days)))
    effects = sums[samples].sum(axis=1) / counts[samples].sum(axis=1)
    return np.quantile(effects, [.025, .975])


def main():
    snapshot = [json.loads(line) for line in sys.stdin if line.strip()]
    if not snapshot or len({r["signal_id"] for r in snapshot}) != len(snapshot):
        raise ValueError("请提供单个非空批次的逐单 JSON 行")
    settled = [r for r in snapshot if r["status"] == "settled"]
    matched = [r for r in settled if all(k in (r["detail"].get("features") or {}) for k in RATIO_FEATURES)]
    print(len(snapshot), "条，已结算", result(settled))
    print("含参考分，仅作口径核对", result([r for r in settled if dashboard_high(r)]))
    for name in ("train", "validation", "test"):
        part = [r for r in settled if r["detail"].get("split") == name]
        print(name, result(part), "距离在 [2%, 3%)", result([r for r in part if distance_bin(r) == 2]))
    print("原批次共同测试集")
    groups = [[r for r in matched if r["detail"].get("split") == name] for name in ("train", "validation", "test")]
    summary(compare(*groups, saved=True))

    rolling = []
    for i in range(8):
        start = date(2026, 11, 12) + timedelta(days=4 * i)
        end = start + timedelta(days=4 if i < 7 else 5)
        pairs = compare(*split(matched, start, end))
        rolling.extend(pairs)
        selected = [r for r, s in pairs if s[CANDIDATE] > .6]
        print(start, "测试", len(pairs), CANDIDATE, "超过 60%", result(selected))
    print("滚动汇总")
    summary(rolling)
    print("分组减 K 线的 Brier 差值，按日重采样中间 95%", daily_interval(rolling))


if __name__ == "__main__":
    main()
