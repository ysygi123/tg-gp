import math
import re


TIMEFRAMES = ("1H", "4H", "1D", "1W", "1M")
COMPACT_SEQUENCE_FIELD = re.compile(r"\s*[▲▼•]\s*[:：]\s*\S")
CHANNEL_FEATURES = (
    "trend_strategy", "strategy_primary", "sequence_with_side", "technical_with_side", "sequence_rule", "technical_rule",
    "arrow_total", "arrow_large", "arrow_4h", "arrow_1w",
    "environment_overall", "environment_large", "environment_small",
    "market_flow_with_side", "whale_positions_with_side", "channel_market_account_ratio",
    "channel_whale_account_ratio", "channel_volatility_level", "channel_atr_ratio", "channel_volume_ratio",
    "channel_whale_per_account", "channel_crowding_z_with_side",
)
RATIO = re.compile(r"全市场\s*([\d.]+)\s*[｜|]\s*大户\s*([\d.]+)")
VOLATILITY = re.compile(r"(静止|低波动|活跃|高波动|极端波动)\s*([\d.]+)\s*[xX×]\s*[｜|]\s*成交量\s*([\d.]+)\s*[xX×]")
VOLATILITY_LEVELS = {"静止": 0, "低波动": 1, "活跃": 2, "高波动": 3, "极端波动": 4}


def message_text(message):
    content = message.get("text", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part if isinstance(part, str) else part.get("text", "")
                       for part in content if isinstance(part, (str, dict)))
    return ""


def direction(text):
    return int("多" in text or "强" in text) - int("空" in text or "弱" in text)


def arrows(text):
    return text.count("↑") - text.count("↓")


def decimal(text):
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def aligned_log(value, side):
    number = decimal(value)
    return side * math.log(number) if number is not None and number > 0 else None


def pass_count(text, name):
    match = re.search(name + r"\s*[（(]\s*(\d+)\s*/\s*(\d+)\s*[）)]", text)
    if match is None:
        return None
    hits, total = map(int, match.groups())
    return {"passed": hits, "total": total} if 0 <= hits <= total and total > 0 else None


def parse_channel(message, side, sequence, technical, target_count, *, include_compact=True):
    text = message_text(message)
    type_match = re.search(r"^\s*(趋势|震荡)策略\s*$", text, re.MULTILINE)
    kind = {"趋势": "trend", "震荡": "range"}.get(type_match[1]) if type_match else {3: "trend", 2: "range"}.get(target_count)
    vector = dict.fromkeys(CHANNEL_FEATURES)
    vector.update({
        "trend_strategy": int(kind == "trend") if kind else None,
        "strategy_primary": (side * technical / .13 if kind == "trend" else side * sequence / 3) if kind else None,
        "sequence_with_side": side * sequence,
        "technical_with_side": side * technical,
        "sequence_rule": int(side * sequence >= 3),
        "technical_rule": int(.13 <= side * technical <= .34),
    })
    periods = {}
    for line in text.splitlines():
        parts = re.split(r"[｜|]", line.strip())
        period = parts[0].strip().upper()
        if period in TIMEFRAMES and len(parts) >= 3:
            named = "准备" in parts[1] and "引导" in parts[2]
            compact = include_compact and len(parts) == 3 and all(
                COMPACT_SEQUENCE_FIELD.match(field) for field in parts[1:]
            )
            if named or compact:
                # ▲, ▼ and • label the fields. Only ↑ and ↓ contribute to the score.
                periods[period] = side * arrows(line)
        if len(parts) >= 4 and "评分" in parts[-1]:
            for name, value in zip(("environment_overall", "environment_large", "environment_small"), parts):
                vector[name] = side * direction(value)
        if re.search(r"(新增|平仓).*(↑|↓)", line):
            vector["market_flow_with_side"] = side * arrows(line)
        if re.search(r"大户.*(?:重仓|均衡)", line):
            vector["whale_positions_with_side"] = side * arrows(line)
        if line.strip().startswith("大户"):
            per_account = re.search(r"人均\s*([\d.]+)", line)
            if per_account:
                vector["channel_whale_per_account"] = decimal(per_account[1])
        crowding = re.search(r"拥挤\s*[ZzＺ]\s*([+＋−-]?[\d.]+)", line)
        if crowding:
            value = decimal(crowding[1].replace("＋", "+").replace("−", "-"))
            vector["channel_crowding_z_with_side"] = side * value if value is not None else None
        ratio = RATIO.search(line)
        if ratio:
            vector["channel_market_account_ratio"] = aligned_log(ratio[1], side)
            vector["channel_whale_account_ratio"] = aligned_log(ratio[2], side)
        volatility = VOLATILITY.search(line)
        if volatility:
            vector["channel_volatility_level"] = VOLATILITY_LEVELS[volatility[1]]
            vector["channel_atr_ratio"] = decimal(volatility[2])
            vector["channel_volume_ratio"] = decimal(volatility[3])
        elif "短期波动" in line:
            level = next((level for label, level in VOLATILITY_LEVELS.items() if line.strip().startswith(label)), None)
            vector["channel_volatility_level"] = level

    if periods:
        vector["arrow_total"] = sum(periods.values())
        large = [periods[period] for period in ("1D", "1W", "1M") if period in periods]
        vector["arrow_large"] = sum(large) if large else None
        vector["arrow_4h"] = periods.get("4H")
        vector["arrow_1w"] = periods.get("1W")
    message_format = ("december_position" if vector["channel_whale_per_account"] is not None else
                      "atr_volume" if vector["channel_atr_ratio"] is not None else
                      "legacy_volatility" if vector["channel_volatility_level"] is not None else "basic")
    return {
        "kind": kind,
        "kind_source": "message" if type_match else "target_count" if kind else None,
        "format": message_format,
        "reported_rule": pass_count(text, "规则通过"),
        "reported_model": pass_count(text, "模型通过"),
        "features": vector,
    }
