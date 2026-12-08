import argparse
import io
import json
import math
import os
import sys
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import date, datetime, time as wall_time, timedelta

import joblib
import sklearn

from .market import Client, Market
from .model import predict, train_models
from .strategy import RATIO_FEATURES, ReplayRules, SHANGHAI, Signal, features, hourly_feature_start, positioning_features, replay, signal_sequence


def read_signals(client, start, end):
    result = client.json("/api/gp-data", {"start_date": start, "end_date": end})
    if result["total"] != len(result["items"]):
        raise RuntimeError("群单接口没有返回完整日期范围")
    return result["items"]


def analyze_symbol(client, symbol, signals, start_ms, as_of_ms, rules, btc, use_positioning):
    market = Market(client, symbol, as_of_ms, use_kline_archive=True)
    rows = []
    sequence = list(signal_sequence(signals))
    opposing = {}
    for signal, first in sequence:
        if (first is not None and signal.side != first.side and signal.strategy_type and first.strategy_type
                and signal.strategy_type != first.strategy_type):
            opposing[first.id] = min(opposing.get(first.id, signal.available_ms), signal.available_ms)
    for signal, first in sequence:
        if signal.original_ms < start_ms:
            continue
        detail = {"original_signal_ms": signal.original_ms, "side": signal.side, "limit": signal.entry,
                  "stop": signal.stop, "targets": signal.targets, "reported": signal.reported,
                  "strategy_type": signal.strategy_type,
                  "channel_format": signal.channel["format"],
                  "channel_model_pass": signal.channel["reported_model"],
                  "channel_rule_pass": signal.channel["reported_rule"]}
        row = {"signal_id": signal.id, "symbol": symbol, "signal_ms": signal.available_ms, "detail": detail}
        vector = features(signal, market, btc)
        if vector and use_positioning:
            extra = positioning_features(market, signal.available_ms)
            if extra:
                vector.update(extra)
        if vector:
            vector.update(signal.channel["features"])
        detail["features"] = vector
        if first is not None:
            detail.update({"first_signal_id": first.id, "gap_ms": signal.original_ms - first.original_ms,
                           "direction_conflict": signal.side != first.side})
            rows.append({**row, "status": "repeat_within_hour", "net_return": None})
            continue
        status, net, result = replay(signal, market, rules, opposing.get(signal.id))
        detail.update(result)
        rows.append({**row, "status": status, "net_return": net})
    return rows, list(market.failures.values())


def train(client, args):
    if args.start > args.end:
        raise ValueError("结束日期必须等于或晚于开始日期")
    rows = []
    grouped = defaultdict(list)
    start_ms = int(datetime.combine(args.start, wall_time.min, SHANGHAI).timestamp() * 1000)
    source = read_signals(client, args.start - timedelta(days=1), args.end)
    count_in_range = sum(row["date"] >= args.start.isoformat() for row in source)
    for row in source:
        try:
            signal = Signal.from_api(row)
        except (TypeError, ValueError, KeyError) as error:
            if row["date"] >= args.start.isoformat():
                rows.append({"signal_id": row["id"], "symbol": row["gp_name"], "signal_ms": 0,
                             "status": "invalid_signal", "net_return": None, "detail": {"reason": str(error)}})
        else:
            grouped[signal.symbol].append(signal)
    if not grouped:
        raise RuntimeError("日期范围内没有有效群单")
    print(f"开始回放 {count_in_range} 笔、{len(grouped)} 个标的", file=sys.stderr, flush=True)
    as_of_ms = time.time_ns() // 1_000_000
    signal_times = [signal.available_ms for group in grouped.values() for signal in group]
    btc_market = Market(client, "BTCUSDT", as_of_ms, use_kline_archive=True)
    btc = btc_market.candles("1h", hourly_feature_start(min(signal_times)), max(signal_times))
    if not btc:
        raise RuntimeError("币安未返回该区间的 BTC 小时行情")

    rules = ReplayRules(args.entry_minutes, args.hold_minutes, args.fee_bps, args.slippage_bps)
    market_failures = list(btc_market.failures.values())
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        work = {executor.submit(analyze_symbol, client, symbol, group, start_ms, as_of_ms, rules, btc, args.positioning): symbol
                for symbol, group in grouped.items()}
        for count, task in enumerate(as_completed(work), 1):
            try:
                results, failures = task.result()
                rows.extend(results)
                market_failures.extend(failures)
            except Exception as error:
                for pending in work:
                    pending.cancel()
                raise RuntimeError(f"处理 {work[task]} 失败：{error}") from error
            if count % 20 == 0 or count == len(work):
                print(f"行情回放 {count}/{len(work)} 个标的，{len(rows)} 笔", file=sys.stderr, flush=True)
    rows.sort(key=lambda row: (row["signal_ms"], row["signal_id"]))
    settings = {
        **asdict(rules), "market": "binance_usdm_contract_price", "start_date": args.start.isoformat(),
        "end_date": args.end.isoformat(), "as_of_ms": as_of_ms, "positioning": args.positioning,
        "target_coverage": args.target_coverage, "size_threshold": args.size_threshold,
        "high_notional_u": args.high_notional, "low_notional_u": args.low_notional,
        "sklearn_version": sklearn.__version__, "implementation_version": 8,
        "channel_features": True, "take_profit_plan": "channel_tp1_breakeven",
        "same_symbol_cooldown_minutes": 60, "historical_klines": "binance_archive_with_go_api_fallback",
    }
    models, report = train_models(rows, settings)
    report.update({
        "signal_count": len(rows), "market_count": len(grouped),
        "replay_status_counts": dict(Counter(row["status"] for row in rows)),
        "market_request_failures": sorted(market_failures, key=lambda x: (x["symbol"], x["series"], x["start_ms"])),
        "repeat_direction_conflicts": sum(row["detail"].get("direction_conflict", False) for row in rows),
        "strategy_type_counts": dict(Counter(row["detail"].get("strategy_type") or "unknown" for row in rows)),
        "channel_format_counts": dict(Counter(row["detail"].get("channel_format") or "unknown" for row in rows)),
        "settled_without_features": sum(row["status"] == "settled" and not row["detail"]["features"] for row in rows),
        "reported_cancellations": sum(signal.reported["is_cancle"] == 1
                                      for group in grouped.values() for signal in group),
        "edited_signals": sum(signal.available_ms > signal.original_ms for group in grouped.values() for signal in group),
    })
    run_id = str(uuid.uuid4())
    body = json.dumps({"settings": settings, "report": report, "models": models, "signals": rows},
                      separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    saved = json.loads(client.put(f"/api/ml/runs/{run_id}", body, "application/json"))
    return {"run_id": run_id, "stop_loss_updated": saved.get("stop_loss_updated", 0), "report": report}


def score(client, args):
    run_id = str(args.run_id)
    rows = read_signals(client, args.date - timedelta(days=1), args.date)
    row = next((row for row in rows if row["id"] == args.signal_id and row["date"] == args.date.isoformat()), None)
    if row is None:
        raise RuntimeError("指定日期未找到该群单")
    signal = Signal.from_api(row)
    nearby = []
    for row in rows:
        if row["gp_name"].strip().upper().removesuffix(".P") == signal.symbol:
            try:
                nearby.append(Signal.from_api(row))
            except (TypeError, ValueError, KeyError):
                continue
    first = next(first for current, first in signal_sequence(nearby) if current.id == signal.id)
    if first is not None:
        return {"signal_id": signal.id, "symbol": signal.symbol, "status": "repeat_within_hour",
                "first_signal_id": first.id}
    now = time.time_ns() // 1_000_000
    if signal.available_ms > now:
        raise RuntimeError("群单的可用时间晚于当前时间")
    artifact = client.get_blob(f"/api/ml/runs/{run_id}/models/{args.variant}")
    bundle = joblib.load(io.BytesIO(artifact))
    btc = Market(client, "BTCUSDT", now).candles("1h", hourly_feature_start(signal.available_ms), signal.available_ms)
    market = Market(client, signal.symbol, now)
    vector = features(signal, market, btc)
    if not vector:
        raise RuntimeError("缺少信号发出前的完整 K 线")
    if any(name in RATIO_FEATURES for name in bundle["features"]):
        extra = positioning_features(market, signal.available_ms)
        if extra is None:
            raise RuntimeError("缺少信号发出前的大户指标，可指定 --variant klines")
        vector.update(extra)
    vector.update(signal.channel["features"])
    probability = float(predict(bundle, [[vector[name] for name in bundle["features"]]])[0])
    return {"run_id": run_id, "signal_id": signal.id, "symbol": signal.symbol, "variant": args.variant,
            "signal_ms": signal.available_ms, "score": probability, "high_only_cutoff": bundle["high_only_cutoff"]}


def parser():
    commands = argparse.ArgumentParser(description="GP 群单 Gradient Boosting 训练及打分")
    commands.add_argument("--api-url", default=os.environ.get("GP_API_URL", "http://127.0.0.1:8080"))
    commands.add_argument("--kline-weight-per-second", type=float, default=24)
    modes = commands.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("train", help="按时间训练、回测并写入 MySQL")
    run.add_argument("--start", type=date.fromisoformat, required=True)
    run.add_argument("--end", type=date.fromisoformat, required=True)
    run.add_argument("--workers", type=int, default=6)
    run.add_argument("--entry-minutes", type=int, default=60)
    run.add_argument("--hold-minutes", type=int, help="可选的模拟持仓上限，省略时持有到策略出场或行情截止")
    run.add_argument("--fee-bps", type=float, default=5)
    run.add_argument("--slippage-bps", type=float, default=2)
    run.add_argument("--target-coverage", type=float, default=0.5)
    run.add_argument("--size-threshold", type=float, default=0.5)
    run.add_argument("--high-notional", type=float, default=25)
    run.add_argument("--low-notional", type=float, default=12)
    run.add_argument("--no-positioning", dest="positioning", action="store_false")
    single = modes.add_parser("score", help="从 MySQL 加载模型并为一笔群单打分")
    single.add_argument("--date", type=date.fromisoformat, default=datetime.now(SHANGHAI).date())
    single.add_argument("--signal-id", type=int, required=True)
    single.add_argument("--run-id", type=uuid.UUID, required=True)
    single.add_argument("--variant", choices=("klines", "positioning", "channel"), default="klines")
    return commands


def main():
    input_parser = parser()
    args = input_parser.parse_args()
    token = os.environ.get("TRAINING_API_TOKEN")
    if not token:
        input_parser.error("需要设置与 Go 服务端相同的 TRAINING_API_TOKEN")
    if not math.isfinite(args.kline_weight_per_second) or args.kline_weight_per_second <= 0:
        input_parser.error("K 线每秒权重需要是正数")
    if args.mode == "train":
        amounts = (args.fee_bps, args.slippage_bps, args.high_notional, args.low_notional)
        if not all(map(math.isfinite, amounts)) or min(amounts) < 0 or not 0 <= args.low_notional <= args.high_notional or args.high_notional <= 0:
            input_parser.error("交易成本和名义仓位必须是有限的有效数值")
        if not 0 < args.target_coverage < 1 or not 0 < args.size_threshold < 1:
            input_parser.error("覆盖率和仓位阈值必须介于 0 和 1 之间")
        if min(args.workers, args.entry_minutes) < 1 or (args.hold_minutes is not None and args.hold_minutes < 1):
            input_parser.error("并发、入场时限及显式指定的持仓时限必须为正整数")
    client = Client(args.api_url, token, args.kline_weight_per_second)
    try:
        output = train(client, args) if args.mode == "train" else score(client, args)
    except (RuntimeError, ValueError, OSError) as error:
        print(f"训练工具：{error}", file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
