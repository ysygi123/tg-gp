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

from .grouped import group_estimate
from .market import ApiError, Client, Market
from .model import VARIANTS, passes_high_score, predict, requested_variants, score_references, train_models
from .strategy import (LEGACY_BTC_FEATURES, RATIO_FEATURES, SYMBOL, ReplayRules, SHANGHAI, Signal, features,
                       legacy_btc_features, positioning_features, replay, signal_sequence)


def read_signal_page(client, params):
    result = client.json("/api/gp-data", params)
    if result["total"] != len(result["items"]):
        raise RuntimeError("群单接口没有返回完整日期范围")
    return result


def read_signals(client, start, end):
    return read_signal_page(client, {"start_date": start, "end_date": end})["items"]


def analyze_symbol(client, symbol, signals, start_ms, as_of_ms, rules, use_positioning, target_ids=None,
                   use_legacy_btc=False, grouped_only=False):
    market = Market(client, symbol, as_of_ms, use_kline_archive=True)
    bitcoin = None
    if use_legacy_btc:
        bitcoin = market if symbol == "BTCUSDT" else Market(client, "BTCUSDT", as_of_ms, use_kline_archive=True)
    rows = []
    sequence = list(signal_sequence(signals))
    opposing = {}
    for signal, first in sequence:
        if (first is not None and signal.side != first.side and signal.strategy_type and first.strategy_type
                and signal.strategy_type != first.strategy_type):
            opposing[first.id] = min(opposing.get(first.id, signal.available_ms), signal.available_ms)
    for signal, first in sequence:
        if target_ids is None and signal.original_ms < start_ms:
            continue
        if target_ids is not None and signal.id not in target_ids:
            continue
        detail = {"original_signal_ms": signal.original_ms, "side": signal.side, "limit": signal.entry,
                  "stop": signal.stop, "targets": signal.targets, "reported": signal.reported,
                  "strategy_type": signal.strategy_type,
                  "channel_format": signal.channel["format"],
                  "channel_model_pass": signal.channel["reported_model"],
                  "channel_rule_pass": signal.channel["reported_rule"]}
        row = {"signal_id": signal.id, "symbol": symbol, "signal_ms": signal.available_ms, "detail": detail}
        vector = None if grouped_only else features(signal, market)
        if vector:
            if use_positioning:
                vector.update(positioning_features(market, signal.available_ms) or {})
            if bitcoin is not None:
                vector.update(legacy_btc_features(bitcoin, signal.available_ms) or {})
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
    failures = list(market.failures.values())
    if bitcoin is not None and bitcoin is not market:
        failures.extend(bitcoin.failures.values())
    return rows, failures


def group_signals(source, output_ids, *, include_compact=True):
    rows = []
    grouped = defaultdict(list)
    for row in source:
        try:
            signal = Signal.from_api(row, include_compact=include_compact)
        except (TypeError, ValueError, KeyError) as error:
            if row["id"] in output_ids:
                rows.append({"signal_id": row["id"], "symbol": row["gp_name"], "signal_ms": 0,
                             "status": "invalid_signal", "net_return": None, "detail": {"reason": str(error)}})
        else:
            grouped[signal.symbol].append(signal)
    return grouped, rows


def analyze_symbols(client, grouped, start_ms, as_of_ms, rules, workers, use_positioning, target_ids=None,
                    use_legacy_btc=False, grouped_only=False):
    rows = []
    market_failures = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        work = {executor.submit(analyze_symbol, client, symbol, group, start_ms, as_of_ms,
                                rules, use_positioning, target_ids, use_legacy_btc, grouped_only): symbol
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
    return rows, market_failures


def train(client, args):
    if args.all_dates:
        source = read_signal_page(client, {"all_dates": 1})["items"]
        if not source:
            raise ValueError("数据库中没有群单")
        dates = [date.fromisoformat(row["date"]) for row in source]
        start, end = min(dates), max(dates)
    else:
        start, end = args.start, args.end
        if not start or not end or start > end:
            raise ValueError("请指定有效的 --start 和 --end，或使用 --all-dates")
        source = read_signals(client, start - timedelta(days=1), end)
    start_ms = int(datetime.combine(start, wall_time.min, SHANGHAI).timestamp() * 1000)
    target_ids = {row["id"] for row in source if row["date"] >= start.isoformat()}
    grouped, rows = group_signals(source, target_ids)
    if not grouped:
        raise RuntimeError("日期范围内没有有效群单")
    print(f"开始回放 {len(target_ids)} 笔、{len(grouped)} 个标的", file=sys.stderr, flush=True)
    as_of_ms = time.time_ns() // 1_000_000
    rules = ReplayRules(args.entry_minutes, args.hold_minutes, args.fee_bps, args.slippage_bps)
    selected = requested_variants(args.variant)
    use_positioning = args.positioning and ("positioning" in selected or "channel" in selected)
    replayed, market_failures = analyze_symbols(client, grouped, start_ms, as_of_ms, rules,
                                                args.workers, use_positioning, grouped_only=args.variant == "grouped")
    rows.extend(replayed)
    rows.sort(key=lambda row: (row["signal_ms"], row["signal_id"]))
    settings = {
        **asdict(rules), "market": "binance_usdm_contract_price", "start_date": start.isoformat(),
        "end_date": end.isoformat(), "as_of_ms": as_of_ms, "positioning": use_positioning,
        "target_coverage": args.target_coverage, "size_threshold": args.size_threshold,
        "high_notional_u": args.high_notional, "low_notional_u": args.low_notional,
        "sklearn_version": sklearn.__version__, "implementation_version": 13, "variant": args.variant,
        "kline_scope": "signal_symbol",
        "channel_features": "channel" in selected, "take_profit_plan": "channel_tp1_breakeven",
        "same_symbol_cooldown_minutes": 60, "historical_klines": "binance_archive_with_go_api_fallback",
    }
    models, report = train_models(rows, settings)
    settings["variants"] = list(models)
    report.update({
        "signal_count": len(rows), "market_count": len(grouped),
        "replay_status_counts": dict(Counter(row["status"] for row in rows)),
        "market_request_failures": sorted(market_failures, key=lambda x: (x["symbol"], x["series"], x["start_ms"])),
        "repeat_direction_conflicts": sum(row["detail"].get("direction_conflict", False) for row in rows),
        "strategy_type_counts": dict(Counter(row["detail"].get("strategy_type") or "unknown" for row in rows)),
        "channel_format_counts": dict(Counter(row["detail"].get("channel_format") or "unknown" for row in rows)),
        "settled_without_features": sum(row["status"] == "settled" and "split" not in row["detail"] for row in rows),
        "reported_cancellations": sum(signal.reported["is_cancle"] == 1
                                      for group in grouped.values() for signal in group),
        "edited_signals": sum(signal.available_ms > signal.original_ms for group in grouped.values() for signal in group),
    })
    if args.dry_run:
        return {"dry_run": True, "settings": settings, "report": report}
    saved = save_run(client, {"settings": settings, "report": report, "models": models, "signals": rows})
    return {**saved, "variants": list(models), "report": report}


def save_run(client, payload):
    run_id = str(uuid.uuid4())
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    saved = json.loads(client.put(f"/api/ml/runs/{run_id}", body, "application/json"))
    return {"run_id": saved["id"], "created_at": saved.get("created_at"),
            "stop_loss_updated": saved.get("stop_loss_updated", 0)}


def load_replay_models(client, run_id, choice="all"):
    models = {}
    for variant in requested_variants(choice):
        try:
            artifact = client.get_blob(f"/api/ml/runs/{run_id}/models/{variant}")
        except ApiError as error:
            if error.status != 404:
                raise
            if choice in VARIANTS:
                raise RuntimeError(f"来源批次缺少 {choice} 模型，请选其他批次或先运行 train --variant {choice}") from error
        else:
            models[variant] = joblib.load(io.BytesIO(artifact))
    if not models:
        raise RuntimeError(f"所选批次没有可用的 {choice} 模型")
    return models


def replay_unbacktested(client, args):
    params = {"unbacktested": 1}
    if args.start is None:
        params["all_dates"] = 1
    else:
        params.update(start_date=args.start, end_date=args.end)
    symbol_filter = {"symbol": args.symbol, "symbol_exact": 1} if args.symbol else {}
    params.update(symbol_filter)
    if args.run_id:
        params["backtest_run_id"] = str(args.run_id)
    page = read_signal_page(client, params)
    if not page.get("unbacktested"):
        raise RuntimeError("策略接口尚未支持未回测筛选，请重启新版 Go 服务")

    candidates = page["items"]
    retried = [result for row in candidates if (result := row.get("backtest"))
               and result["status"] == "market_unavailable"]
    output = {"backtest_run_id": page.get("backtest_run_id"), "signal_count": len(candidates),
              "retried_signal_count": len(retried),
              "replay_status_counts": {}, "market_request_failures": [], "signals": []}
    if args.dry_run:
        output["dry_run"] = True
    if not candidates:
        return output
    base_id = output["backtest_run_id"]
    if not base_id:
        raise RuntimeError("请先用 train 保存一个含模型的回测批次")
    base = client.json(f"/api/ml/runs/{base_id}")
    models = load_replay_models(client, base_id, args.variant)
    model_features = {name for bundle in models.values() for name in bundle["features"]}

    symbols = {row["gp_name"].strip().upper().removesuffix(".P") for row in candidates}
    target_ids = {row["id"] for row in candidates}
    first = date.fromisoformat(min(row["date"] for row in candidates))
    last = date.fromisoformat(max(row["date"] for row in candidates))
    source = read_signal_page(client, {"start_date": first - timedelta(days=1),
                                       "end_date": last + timedelta(days=1), **symbol_filter})["items"]
    source = [row for row in source if row["gp_name"].strip().upper().removesuffix(".P") in symbols]
    include_compact = any(bundle.get("include_compact", False) for bundle in models.values())
    grouped, rows = group_signals(source, target_ids, include_compact=include_compact)
    grouped = {symbol: group for symbol, group in grouped.items() if any(s.id in target_ids for s in group)}
    print(f"开始回放 {len(target_ids)} 笔待回放策略，其中 {len(retried)} 笔行情待补", file=sys.stderr, flush=True)
    rule_values = asdict(ReplayRules())
    settings = base["settings"]
    rule_values.update({key: settings[key] for key in rule_values if key in settings})
    rule_values.update({key: getattr(args, key) for key in rule_values if getattr(args, key) is not None})
    rules = ReplayRules(**rule_values)
    as_of_ms = time.time_ns() // 1_000_000
    replayed, failures = analyze_symbols(client, grouped, 0, as_of_ms, rules, args.workers,
                                         bool(model_features.intersection(RATIO_FEATURES)), target_ids,
                                         bool(model_features.intersection(LEGACY_BTC_FEATURES)),
                                         grouped_only=set(models) == {"grouped"})
    rows.extend(replayed)
    if {row["signal_id"] for row in rows} != target_ids:
        raise RuntimeError("部分待回放策略在读取上下文时已变更，请重新查询")
    rows.sort(key=lambda row: (row["signal_ms"], row["signal_id"]), reverse=True)
    output.update({"rules": rule_values, "replay_status_counts": dict(Counter(row["status"] for row in rows)),
                   "market_request_failures": sorted(failures, key=lambda x: (x["symbol"], x["series"], x["start_ms"])),
                   "signals": rows})
    score_counts = {variant: score_references(bundle, rows, variant) for variant, bundle in models.items()}
    report = base["report"]
    report["signal_count"] = report.get("signal_count", 0) + len(rows) - len(retried)
    status_counts = Counter(report.get("replay_status_counts") or {})
    status_counts.update(output["replay_status_counts"])
    status_counts.subtract(result["status"] for result in retried)
    report["replay_status_counts"] = dict(+status_counts)
    reference_counts = Counter(report.get("reference_score_counts") or {})
    reference_counts.update(score_counts)
    reference_counts.subtract(variant for result in retried for variant in (result.get("reference_scores") or {}))
    report["reference_score_counts"] = dict(+reference_counts)
    report["replay"] = {key: output[key] for key in (
        "signal_count", "retried_signal_count", "replay_status_counts", "market_request_failures")}
    report["replay"]["reference_score_counts"] = score_counts
    settings = {**settings, "replay": {"base_run_id": base_id, "variants": list(models), "start_date": first.isoformat(),
                                       "end_date": last.isoformat(), "as_of_ms": as_of_ms, **rule_values}}
    output.update(reference_score_counts=score_counts, variants=list(models))
    if args.dry_run:
        return output
    saved = save_run(client, {"settings": settings, "report": report, "signals": rows,
                              "base_run_id": base_id, "require_latest": args.run_id is None})
    output.update(saved)
    return output


def score(client, args):
    run_id = str(args.run_id)
    rows = read_signals(client, args.date - timedelta(days=1), args.date)
    source = next((row for row in rows if row["id"] == args.signal_id and row["date"] == args.date.isoformat()), None)
    if source is None:
        raise RuntimeError("指定日期未找到该群单")
    signal = Signal.from_api(source)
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
    bundle = load_replay_models(client, run_id, args.variant)[args.variant]
    if not bundle.get("include_compact", False):
        signal = Signal.from_api(source, include_compact=False)
    kind = signal.strategy_type or "unknown"
    extra = {}
    if args.variant == "grouped":
        probability, extra["grouped_stats"] = group_estimate(bundle, {
            "limit": signal.entry, "stop": signal.stop, "side": signal.side, "strategy_type": kind})
    else:
        probability = score_market_model(client, signal, bundle, now, kind)
    cutoff = bundle["high_only_cutoffs"].get(kind) if "high_only_cutoffs" in bundle else bundle["high_only_cutoff"]
    return {"run_id": run_id, "signal_id": signal.id, "symbol": signal.symbol, "variant": args.variant,
            "signal_ms": signal.available_ms, "score": probability, "high_only_cutoff": cutoff,
            "passes_high_only": passes_high_score(probability, cutoff), **extra}


def score_market_model(client, signal, bundle, now, kind):
    model_features = set(bundle["features"])
    market = Market(client, signal.symbol, now)
    vector = features(signal, market)
    if not vector:
        raise RuntimeError("缺少信号发出前的完整 K 线")
    if model_features.intersection(LEGACY_BTC_FEATURES):
        benchmark = legacy_btc_features(Market(client, "BTCUSDT", now), signal.available_ms)
        if benchmark is None:
            raise RuntimeError("所选旧批次需要信号发出前的 BTC 小时行情")
        vector.update(benchmark)
    if model_features.intersection(RATIO_FEATURES):
        extra = positioning_features(market, signal.available_ms)
        if extra is None:
            raise RuntimeError("缺少信号发出前的大户指标，可指定 --variant klines")
        vector.update(extra)
    vector.update(signal.channel["features"])
    return float(predict(bundle, [[vector[name] for name in bundle["features"]]], [kind])[0])


def replay_options(command, workers):
    command.add_argument("--variant", choices=("all", "legacy", *VARIANTS), default="all",
                         help="all 使用全部可用模型，legacy 使用原三版，也可指定单个模型")
    command.add_argument("--dry-run", action="store_true", help="不保存批次或回写止损，行情仍可缓存")
    command.add_argument("--workers", type=int, default=workers, help="同时处理的标的数，默认 %(default)s")
    command.add_argument("--entry-minutes", type=int, default=60)
    command.add_argument("--hold-minutes", type=int, help="可选的模拟持仓上限，省略时持有到策略出场或行情截止")
    command.add_argument("--fee-bps", type=float, default=5)
    command.add_argument("--slippage-bps", type=float, default=2)


def market_symbol(value):
    symbol = value.strip().upper().removesuffix(".P")
    if not SYMBOL.fullmatch(symbol):
        raise argparse.ArgumentTypeError("无效的币安合约标的")
    return symbol


def parser():
    commands = argparse.ArgumentParser(description="GP 群单模型训练、回放及打分")
    commands.add_argument("--api-url", default=os.environ.get("GP_API_URL", "http://127.0.0.1:8080"))
    commands.add_argument("--kline-weight-per-second", type=float, default=24)
    commands.add_argument("--market-requests-per-second", type=float, default=2,
                          help="币安行情请求和重试共用的每秒请求数上限，默认 2")
    modes = commands.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("train", help="按时间训练、回测并写入 MySQL")
    scope = run.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all-dates", action="store_true", help="全库重跑，覆盖所有发单日期")
    scope.add_argument("--start", type=date.fromisoformat)
    run.add_argument("--end", type=date.fromisoformat)
    replay_options(run, workers=4)
    run.add_argument("--target-coverage", type=float, default=0.5, help="校准期高分筛选覆盖率上限，默认 0.5")
    run.add_argument("--size-threshold", type=float, default=0.5)
    run.add_argument("--high-notional", type=float, default=25)
    run.add_argument("--low-notional", type=float, default=12)
    run.add_argument("--no-positioning", dest="positioning", action="store_false")
    pending = modes.add_parser("replay", help="回放未纳入及行情待补的策略，用已有模型评分并保存新批次")
    pending.add_argument("--run-id", type=uuid.UUID, help="对照批次，省略时使用最新批次")
    pending.add_argument("--symbol", type=market_symbol, help="按完整合约标的筛选，例如 BTCUSDT")
    pending.add_argument("--start", type=date.fromisoformat)
    pending.add_argument("--end", type=date.fromisoformat)
    replay_options(pending, workers=2)
    pending.set_defaults(entry_minutes=None, fee_bps=None, slippage_bps=None)
    single = modes.add_parser("score", help="从 MySQL 加载模型并为一笔群单打分")
    single.add_argument("--date", type=date.fromisoformat, default=datetime.now(SHANGHAI).date())
    single.add_argument("--signal-id", type=int, required=True)
    single.add_argument("--run-id", type=uuid.UUID, required=True)
    single.add_argument("--variant", choices=VARIANTS, default="klines")
    return commands


def main():
    input_parser = parser()
    args = input_parser.parse_args()
    if not math.isfinite(args.kline_weight_per_second) or args.kline_weight_per_second <= 0:
        input_parser.error("K 线每秒权重需要是正数")
    if not math.isfinite(args.market_requests_per_second) or args.market_requests_per_second <= 0:
        input_parser.error("行情每秒请求数需要是正数")
    if args.mode in ("train", "replay"):
        if any(cost is not None and (not math.isfinite(cost) or cost < 0)
               for cost in (args.fee_bps, args.slippage_bps)):
            input_parser.error("交易成本必须是有限的非负数")
        if any(value is not None and value < 1 for value in (args.workers, args.entry_minutes, args.hold_minutes)):
            input_parser.error("并发、入场时限及显式指定的持仓时限必须为正整数")
    if args.mode == "replay":
        if (args.start is None) != (args.end is None):
            input_parser.error("指定日期范围时需要同时填写 --start 和 --end")
        if args.start is not None and args.start > args.end:
            input_parser.error("结束日期必须等于或晚于开始日期")
    if args.mode == "train":
        if (args.start is None) != (args.end is None):
            input_parser.error("请同时指定 --start 和 --end，或单独使用 --all-dates")
        if args.variant == "positioning" and not args.positioning:
            input_parser.error("--variant positioning 与 --no-positioning 不能同时使用")
        if (not math.isfinite(args.high_notional) or not math.isfinite(args.low_notional)
                or not 0 <= args.low_notional <= args.high_notional or args.high_notional <= 0):
            input_parser.error("名义仓位必须是有限的有效数值")
        if not 0 < args.target_coverage < 1 or not 0 < args.size_threshold < 1:
            input_parser.error("覆盖率和仓位阈值必须介于 0 和 1 之间")
    client = Client(args.api_url, args.kline_weight_per_second, args.market_requests_per_second)
    try:
        output = {"train": train, "replay": replay_unbacktested, "score": score}[args.mode](client, args)
    except (RuntimeError, ValueError, OSError) as error:
        print(f"训练工具：{error}", file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
