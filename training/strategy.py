import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import fmean, pstdev
from typing import Optional
from zoneinfo import ZoneInfo

from .market import HOUR, KLINE_CHUNK_MS, MINUTE, floor
from .channel import parse_channel


SHANGHAI = ZoneInfo("Asia/Shanghai")
HOURLY_BARS = 25
FEATURES = (
    "long", "stop_distance", "tp1_distance", "target_count", "sequence_score", "technical_score",
    "return_15m", "return_30m", "return_60m", "volatility_60m", "relative_quote_volume",
    "return_4h", "return_24h", "entry_vs_last_close",
)
DIRECTION_FEATURES = ("body_with_side_1h", "body_with_side_4h", "body_with_side_24h", "technical_with_side")
LEGACY_BTC_FEATURES = ("btc_return_4h", "btc_return_24h")
RATIO_FEATURES = (
    "account_ratio", "position_ratio", "account_change_15m", "position_change_15m",
    "account_change_1h", "position_change_1h",
)
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9_]{0,63}\Z")


@dataclass(frozen=True)
class ContractAdjustment:
    starts_ms: int
    resumes_ms: int


CONTRACT_ADJUSTMENTS = {
    # Binance canceled TP/SL orders and changed the contract size for the SNXX reverse split.
    "SNXXUSDT": (ContractAdjustment(
        int(datetime(2026, 12, 8, 1, tzinfo=timezone.utc).timestamp() * 1000),
        int(datetime(2026, 12, 8, 2, 30, tzinfo=timezone.utc).timestamp() * 1000),
    ),),
}


@dataclass(frozen=True)
class Signal:
    id: int
    symbol: str
    original_ms: int
    available_ms: int
    side: int
    entry: float
    stop: float
    targets: tuple
    sequence: float
    technical: float
    reported: dict
    channel: Optional[dict] = None

    @property
    def strategy_type(self):
        return self.channel["kind"] if self.channel else None

    @classmethod
    def from_api(cls, row, *, include_compact=True):
        message = row["messages"] or {}
        if not isinstance(message, dict):
            message = {}
        original = message.get("date_unixtime")
        if original:
            original_ms = int(original) * 1000
        else:
            original_ms = int(datetime.fromisoformat(row["datetime"]).replace(tzinfo=SHANGHAI).timestamp() * 1000)
        available_ms = max(original_ms, int(message.get("edited_unixtime") or 0) * 1000)
        entry, stop = float(row["rc"]), float(row["zs"])
        targets = tuple(float(row[key]) for key in ("tp1", "tp2", "tp3"))
        if targets[0] <= 0 or (targets[1] <= 0 < targets[2]):
            raise ValueError("缺少止盈点")
        targets = tuple(target for target in targets if target > 0)
        side = 1 if targets[0] > entry else -1
        sequence, technical = float(row["xuliezhuangtai_score"]), float(row["jishupingji_score"])
        if not all(map(math.isfinite, (entry, stop, sequence, technical, *targets))):
            raise ValueError("无效数字")
        if min(entry, stop) <= 0 or side * (entry - stop) <= 0:
            raise ValueError("入场和止损方向冲突")
        if any(side * (target - previous) <= 0 for previous, target in zip((entry, *targets), targets)):
            raise ValueError("止盈点方向或顺序错误")
        symbol = row["gp_name"].strip().upper()
        if symbol.endswith(".P"):
            symbol = symbol[:-2]
        if not SYMBOL.fullmatch(symbol):
            raise ValueError("无效的币安合约标的")
        reported = {key: row[key] for key in ("is_tp1", "is_tp2", "is_tp3", "is_fail", "is_cancle")}
        channel = parse_channel(message, side, sequence, technical, len(targets), include_compact=include_compact)
        return cls(row["id"], symbol, original_ms, available_ms, side, entry, stop,
                   targets, sequence, technical, reported, channel)


def closed_candles(market, interval, step, count, as_of):
    end = floor(as_of, step)
    expected = range(end - step * count, end, step)
    candles = market.candles(interval, expected.start, end)
    if not all(timestamp in candles for timestamp in expected):
        return None
    return [candles[timestamp] for timestamp in expected]


def hourly_feature_start(time_ms):
    return floor(time_ms, HOUR) - HOURLY_BARS * HOUR


def directional_body(bars, side):
    span = max(bar[1] for bar in bars) - min(bar[2] for bar in bars)
    return side * (bars[-1][3] - bars[0][0]) / span if span else 0.0


def features(signal, market):
    time_ms = signal.available_ms
    hourly_start = hourly_feature_start(time_ms)
    if any(hourly_start < event.resumes_ms and event.starts_ms <= time_ms
           for event in CONTRACT_ADJUSTMENTS.get(signal.symbol, ())):
        return None
    fast = closed_candles(market, "5m", 5 * MINUTE, 13, time_ms)
    slow = closed_candles(market, "1h", HOUR, HOURLY_BARS, time_ms)
    if fast is None or slow is None:
        return None
    fast_close = [bar[3] for bar in fast]
    slow_close = [bar[3] for bar in slow]
    ratios = [math.log(b / a) for a, b in zip(fast_close, fast_close[1:])]
    average_volume = fmean(bar[4] for bar in fast[:-3])
    vector = dict(zip(FEATURES, (
        int(signal.side == 1), abs(signal.entry - signal.stop) / signal.entry,
        abs(signal.targets[0] - signal.entry) / signal.entry, len(signal.targets),
        signal.sequence, signal.technical,
        fast_close[-1] / fast_close[-4] - 1, fast_close[-1] / fast_close[-7] - 1,
        fast_close[-1] / fast_close[0] - 1, pstdev(ratios),
        fmean(bar[4] for bar in fast[-3:]) / average_volume if average_volume else 0.0,
        slow_close[-1] / slow_close[-5] - 1, slow_close[-1] / slow_close[0] - 1,
        signal.entry / fast_close[-1] - 1,
    )))
    # The oldest close is needed for returns, but is outside each OHLC window.
    vector.update({
        "body_with_side_1h": directional_body(fast[-12:], signal.side),
        "body_with_side_4h": directional_body(slow[-4:], signal.side),
        "body_with_side_24h": directional_body(slow[-24:], signal.side),
        "technical_with_side": signal.side * signal.technical,
    })
    return vector


def legacy_btc_features(market, time_ms):
    hourly = closed_candles(market, "1h", HOUR, HOURLY_BARS, time_ms)
    if hourly is None:
        return None
    last = hourly[-1][3]
    return dict(zip(LEGACY_BTC_FEATURES, (last / hourly[-5][3] - 1, last / hourly[0][3] - 1)))


def positioning_features(market, time_ms):
    step = 5 * MINUTE
    cutoff = time_ms - step
    data = market.ratios(cutoff - HOUR - step, cutoff + 1)
    pairs = []
    for offset in (0, 15 * MINUTE, HOUR):
        target = cutoff - offset
        latest = max((stamp for stamp in data if target - step < stamp <= target), default=None)
        if latest is None:
            return None
        pairs.append(tuple(math.log(ratio) for ratio in data[latest]))
    current, earlier, hourly = pairs
    return dict(zip(RATIO_FEATURES, (*current, current[0] - earlier[0], current[1] - earlier[1],
                                    current[0] - hourly[0], current[1] - hourly[1])))


@dataclass(frozen=True)
class ReplayRules:
    entry_minutes: int = 60
    hold_minutes: Optional[int] = None
    fee_bps: float = 5.0
    slippage_bps: float = 2.0


def signal_sequence(signals):
    first = None
    for signal in sorted(signals, key=lambda item: (item.original_ms, item.id)):
        if first is not None and signal.original_ms < first.original_ms + HOUR:
            yield signal, first
        else:
            first = signal
            yield signal, None


def write_exit(events, name, stamp, price, fraction):
    events.append({"event": name, "known_ms": stamp, "price": price, "fraction": fraction})


def replay(signal, market, rules, opposing_at=None):
    first_bar = floor(signal.available_ms + MINUTE - 1, MINUTE)
    pending_end = first_bar + rules.entry_minutes * MINUTE
    cutoff = floor(market.as_of_ms, MINUTE)
    adjustment = next((event for event in CONTRACT_ADJUSTMENTS.get(signal.symbol, ())
                       if first_bar < event.resumes_ms and event.starts_ms <= cutoff), None)
    replay_end = min(cutoff, adjustment.starts_ms) if adjustment else cutoff
    bars = {}
    chunk_end = first_bar
    events = []
    filled = None
    filled_ms = None
    deadline = None
    hit_count = 0
    remaining = len(signal.targets)
    first_share = {"range": .60, "trend": .50}.get(signal.strategy_type) if remaining > 1 else None
    fractions = ((first_share,) + ((1 - first_share) / (remaining - 1),) * (remaining - 1)
                 if first_share is not None else (1 / remaining,) * remaining)
    active_stop = signal.stop
    stop_event = "stop"
    direction = signal.side
    status = "no_fill"
    known_ms = None
    cursor = first_bar
    while cursor < replay_end:
        stamp = cursor
        cursor += MINUTE
        if filled is None and stamp >= pending_end:
            break
        if filled is None and opposing_at is not None and opposing_at <= stamp:
            status, known_ms = "opposing_signal", opposing_at
            break
        # An already open position cannot change during a full hour that stays inside its levels.
        if (filled is not None and stamp % HOUR == 0 and stamp + HOUR <= replay_end
                and (deadline is None or stamp + HOUR < deadline)):
            hour = market.candles("1h", stamp, stamp + HOUR).get(stamp)
            if hour is not None:
                best, worst = (hour[1], hour[2]) if direction == 1 else (hour[2], hour[1])
                if direction * (best - signal.targets[hit_count]) < 0 and direction * (worst - active_stop) > 0:
                    cursor = stamp + HOUR
                    continue
        when_closed = stamp + MINUTE - 1
        if stamp >= chunk_end:
            span = KLINE_CHUNK_MS["1m"]
            chunk_end = min(floor(stamp, span) + span, replay_end)
            bars = market.candles("1m", stamp, chunk_end)
        if stamp not in bars:
            if market.candle_unavailable("1m", stamp):
                status = "market_unavailable"
            else:
                status = "invalid_market" if market.invalid_symbol else "market_gap"
            break
        o, h, l, c, _ = bars[stamp]
        best, worst = (h, l) if direction == 1 else (l, h)
        intrabar_entry = False
        if filled is None:
            if opposing_at is not None and opposing_at <= when_closed and direction * (o - signal.entry) > 0:
                status, known_ms = "opposing_signal", opposing_at
                break
            if direction * (worst - signal.entry) > 0:
                known_ms = when_closed
                continue
            intrabar_entry = direction * (o - signal.entry) > 0
            filled = signal.entry if intrabar_entry else o
            filled_ms = when_closed if intrabar_entry else stamp
            if rules.hold_minutes is not None:
                deadline = stamp + rules.hold_minutes * MINUTE

        if not intrabar_entry:
            if direction * (o - active_stop) <= 0:
                write_exit(events, stop_event, stamp, o, sum(fractions[hit_count:]))
                status, known_ms = "settled", stamp
                break
            while hit_count < len(signal.targets) and direction * (o - signal.targets[hit_count]) >= 0:
                write_exit(events, f"tp{hit_count + 1}", stamp, o, fractions[hit_count])
                hit_count += 1
                remaining -= 1
                if hit_count == 1 and first_share is not None:
                    active_stop, stop_event = filled, "breakeven"
            if not remaining:
                status, known_ms = "settled", stamp
                break

        hit_stop = direction * (worst - active_stop) <= 0
        hit_target = direction * (best - signal.targets[hit_count]) >= 0
        if hit_target and (hit_stop or intrabar_entry):
            status, known_ms = "ambiguous_bar", when_closed
            break
        if hit_stop:
            write_exit(events, stop_event, when_closed, active_stop, sum(fractions[hit_count:]))
            status, known_ms = "settled", when_closed
            break
        while hit_count < len(signal.targets) and direction * (best - signal.targets[hit_count]) >= 0:
            write_exit(events, f"tp{hit_count + 1}", when_closed, signal.targets[hit_count], fractions[hit_count])
            hit_count += 1
            remaining -= 1
            if hit_count == 1 and first_share is not None:
                active_stop, stop_event = filled, "breakeven"
                if direction * (worst - active_stop) <= 0:
                    second_target_hit = direction * (best - signal.targets[hit_count]) >= 0
                    if not second_target_hit and direction * (c - active_stop) <= 0:
                        write_exit(events, stop_event, when_closed, active_stop, sum(fractions[hit_count:]))
                        status, known_ms = "settled", when_closed
                    else:
                        status, known_ms = "ambiguous_bar", when_closed
                    break
        if status in ("settled", "ambiguous_bar"):
            break
        if not remaining:
            status, known_ms = "settled", when_closed
            break
        if stamp + MINUTE == deadline:
            write_exit(events, "expiry", when_closed, c, sum(fractions[hit_count:]))
            status, known_ms = "settled", when_closed
            break
    else:
        if filled is not None or replay_end < pending_end:
            if adjustment:
                status, known_ms = "contract_adjustment", adjustment.starts_ms
            else:
                status = "pending"

    net = None
    if status == "settled":
        # Costs are a conservative per-side rate applied to entry and actual simulated exit notionals.
        cost_rate = (rules.fee_bps + rules.slippage_bps) / 10_000
        net = sum(event["fraction"] * (direction * (event["price"] / filled - 1)
                  - cost_rate * (1 + event["price"] / filled)) for event in events)
    stop_hit = any(event["event"] == "stop" for event in events) if status == "settled" else None
    return status, net, {
        "entry_ms": filled_ms, "entry_price": filled, "outcome_known_ms": known_ms,
        "exits": events, "stop_hit": stop_hit,
    }
