"""Estimate net win probabilities from facts available when the order is posted."""

from collections import Counter
from decimal import Decimal


def group_key(detail):
    # Use the limit from the message, never the simulated fill or the exit.
    entry, stop = Decimal(str(detail["limit"])), Decimal(str(detail["stop"]))
    bucket = min(6, int(100 * abs(entry - stop) // entry))
    return detail.get("strategy_type") or "unknown", detail["side"], bucket


def fit_grouped(rows):
    counts = Counter(group_key(row["detail"]) for row in rows)
    wins = Counter(group_key(row["detail"]) for row in rows if row["net_return"] > 0)
    return {
        "estimator_family": "grouped", "features": (), "include_compact": True,
        "groups": {key: (wins[key], n) for key, n in counts.items()},
        "prior_wins": 10, "prior_count": 20,
    }


def group_estimate(bundle, detail):
    key = group_key(detail)
    wins, count = bundle["groups"].get(key, (0, 0))
    score = (wins + bundle["prior_wins"]) / (count + bundle["prior_count"])
    return score, {"strategy_type": key[0], "side": key[1], "stop_distance_bin": key[2],
                   "wins": wins, "count": count}
