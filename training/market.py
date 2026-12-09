import csv
import gzip
import io
import json
import math
import random
import sys
import threading
import time
import zipfile
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener, getproxies_environment


MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
BAR_MS = {"1m": MINUTE, "5m": 5 * MINUTE, "1h": HOUR}
KLINE_CHUNK_MS = {"1m": 8 * HOUR, "5m": DAY, "1h": DAY}
ARCHIVE = "https://data.binance.vision/data/futures/um/daily/metrics"
KLINE_ARCHIVE = "https://data.binance.vision/data/futures/um"
TEMPORARY_HTTP = (429, 500, 502, 503, 504)
DIRECT_HTTP = build_opener(ProxyHandler({}))
ENVIRONMENT_HTTP = build_opener(ProxyHandler(getproxies_environment()))


class ApiError(RuntimeError):
    def __init__(self, status, message, upstream_code=None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.upstream_code = upstream_code


class NetworkError(RuntimeError):
    pass


def retryable(error):
    return isinstance(error, NetworkError) or (
        isinstance(error, ApiError) and error.status in TEMPORARY_HTTP
    )


def request(url, data=None, method=None, headers=None, max_bytes=40 << 20, *, limiter=None, kline_weight=0):
    # Match Go's HTTP transport: keep loopback direct and use explicit proxy
    # environment settings for other hosts.
    local = urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1")
    opener = DIRECT_HTTP if local else ENVIRONMENT_HTTP
    for attempt in range(4):
        if limiter is not None:
            limiter.wait(kline_weight)
        try:
            req = Request(url, data=data, method=method, headers=headers or {})
            with opener.open(req, timeout=30) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise RuntimeError("接口响应超过大小限制")
                return body
        except HTTPError as error:
            with error:
                raw = error.read(4096)
                try:
                    detail = json.loads(raw)
                except (UnicodeError, ValueError):
                    detail = {}
                if not isinstance(detail, dict):
                    detail = {}
                if error.code not in TEMPORARY_HTTP or attempt == 3:
                    raise ApiError(error.code, detail.get("error", error.reason), detail.get("upstream_code")) from error
                retry = error.headers.get("Retry-After", "")
                if retry.isdigit() and int(retry) > 60:
                    raise ApiError(error.code, f"请在 {retry} 秒后重试") from error
                delay = int(retry) if retry.isdigit() else 2 ** attempt
        except (URLError, TimeoutError) as error:
            if attempt == 3:
                raise NetworkError(f"无法连接 {url.split('?')[0]}: {error}") from error
            delay = 2 ** attempt
        time.sleep(delay + random.uniform(0, .5))


class MarketRequestLimiter:
    def __init__(self, requests_per_second, kline_weight_per_second):
        self.request_interval = 1 / requests_per_second
        self.kline_weight_per_second = kline_weight_per_second
        self.lock = threading.Lock()
        self.next_request = 0.0
        self.next_kline = 0.0

    def wait(self, kline_weight):
        while True:
            with self.lock:
                now = time.monotonic()
                next_slot = max(self.next_request, self.next_kline) if kline_weight else self.next_request
                delay = next_slot - now
                if delay <= 0:
                    self.next_request = now + self.request_interval
                    if kline_weight:
                        self.next_kline = now + kline_weight / self.kline_weight_per_second
                    return
            time.sleep(delay)


class Client:
    def __init__(self, base_url, kline_weight_per_second, market_requests_per_second=2):
        self.base_url = base_url.rstrip("/")
        self.market_limiter = MarketRequestLimiter(market_requests_per_second, kline_weight_per_second)

    def json(self, path, query=None, *, kline_weight=0):
        suffix = "?" + urlencode(query) if query else ""
        limiter = self.market_limiter if path.startswith("/api/market/") else None
        return json.loads(request(self.base_url + path + suffix, limiter=limiter, kline_weight=kline_weight))

    def put(self, path, payload, content_type):
        return request(self.base_url + path, data=payload, method="PUT",
                       headers={"Content-Type": content_type})

    def get_blob(self, path):
        return request(self.base_url + path)

    def market_archive(self, url, max_bytes):
        return request(url, max_bytes=max_bytes, limiter=self.market_limiter)


def floor(timestamp, interval):
    return timestamp // interval * interval


class Market:
    def __init__(self, client, symbol, as_of_ms, use_kline_archive=False):
        self.client = client
        self.symbol = symbol
        self.as_of_ms = as_of_ms
        self.chunks = {}
        self.failures = {}
        self.kline_archives = {} if use_kline_archive else None
        self.invalid_symbol = False

    def cache_chunk(self, series, start, span, fetch):
        key = (series, start)
        if key in self.chunks:
            return self.chunks[key]
        path = f"/api/ml/cache/{series}/{quote(self.symbol, safe='')}/{start}"
        finished = start + span <= self.as_of_ms
        if finished:
            try:
                body = self.client.get_blob(path)
            except ApiError as error:
                if error.status != 404:
                    raise
            else:
                rows = {row[0]: row[1:] for row in json.loads(gzip.decompress(body))}
                self.chunks[key] = rows
                return rows
        end = min(start + span, self.as_of_ms)
        try:
            rows, cacheable = fetch(start, end)
        except (ApiError, NetworkError) as error:
            if not retryable(error):
                raise
            failure = {"symbol": self.symbol, "series": series, "start_ms": start,
                       "end_ms": end, "error": str(error)}
            self.failures[key] = failure
            if len(self.failures) <= 3:
                print(f"行情待补 {self.symbol} {series} [{start}, {end}): {error}",
                      file=sys.stderr, flush=True)
            rows, cacheable = {}, False
        if rows and finished and cacheable:
            payload = gzip.compress(json.dumps([[key, *value] for key, value in rows.items()],
                                               separators=(",", ":"), allow_nan=False).encode())
            self.client.put(path, payload, "application/octet-stream")
        self.chunks[key] = rows
        return rows

    def candle_unavailable(self, interval, timestamp):
        start = floor(timestamp, KLINE_CHUNK_MS[interval])
        return (f"kline-{interval}", start) in self.failures

    def candles(self, interval, start, end):
        span = KLINE_CHUNK_MS[interval]
        step = BAR_MS[interval]

        def fetch(begin, finish):
            count = (finish - begin) // step
            if not count:
                return {}, False
            if self.kline_archives is not None and floor(begin, DAY) + DAY <= self.as_of_ms:
                archived = self.archive_candles(interval, begin, finish)
                if archived:
                    return archived, True
            if self.invalid_symbol:
                return {}, False
            last_close = begin + count * step - 1
            try:
                data = self.client.json("/api/market/klines", {
                    "symbol": self.symbol, "interval": interval, "limit": count,
                    "start_time": begin, "end_time": last_close,
                }, kline_weight=1 if count < 100 else 2)
            except ApiError as error:
                if error.status == 400 and error.upstream_code == -1121:
                    self.invalid_symbol = True
                    return {}, False
                raise
            rows = {}
            for item in data["items"]:
                open_ms = item["open_time"]
                if not (begin <= open_ms <= last_close and open_ms % step == 0 and
                        item["close_time"] == open_ms + step - 1 and item["close_time"] <= last_close):
                    continue
                o, h, l, c, v = (float(item[field]) for field in ("open", "high", "low", "close", "quote_volume"))
                if all(math.isfinite(value) for value in (o, h, l, c, v)) and 0 < l <= min(o, c) <= max(o, c) <= h and v >= 0:
                    rows[open_ms] = (o, h, l, c, v)
            return rows, True

        result = {}
        end = min(end, floor(self.as_of_ms, step))
        for chunk in range(floor(start, span), end, span):
            rows = self.cache_chunk(f"kline-{interval}", chunk, span, fetch)
            result.update((timestamp, bar) for timestamp, bar in rows.items() if start <= timestamp < end)
        return result

    def archive_candles(self, interval, start, end):
        step = BAR_MS[interval]
        day = datetime.fromtimestamp(start / 1000, timezone.utc).date()
        current_month = datetime.fromtimestamp(self.as_of_ms / 1000, timezone.utc).date().replace(day=1)
        sources = [("daily", day.isoformat())]
        if interval == "1h" and day < current_month:
            sources.insert(0, ("monthly", day.strftime("%Y-%m")))
        expected = range(start, floor(end, step), step)
        for frequency, period in sources:
            candles = self.kline_archive(interval, frequency, period)
            if candles and all(stamp in candles for stamp in expected):
                return {stamp: candles[stamp] for stamp in expected}
        # A partial archive can omit part of an otherwise queryable range.
        return {}

    def kline_archive(self, interval, frequency, period):
        key = (interval, frequency, period)
        if key in self.kline_archives:
            return self.kline_archives[key]
        symbol = quote(self.symbol, safe="")
        step = BAR_MS[interval]
        url = f"{KLINE_ARCHIVE}/{frequency}/klines/{symbol}/{interval}/{symbol}-{interval}-{period}.zip"
        try:
            blob = self.client.market_archive(url, max_bytes=10 << 20)
            rows = {}
            with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                members = archive.infolist()
                if len(members) != 1 or members[0].file_size > 32 << 20:
                    raise ValueError("K 线归档格式异常")
                with archive.open(members[0]) as binary:
                    for fields in csv.reader(io.TextIOWrapper(binary, encoding="utf-8-sig")):
                        if not fields or not fields[0].isdigit():
                            continue
                        stamp = int(fields[0])
                        values = tuple(float(fields[index]) for index in (1, 2, 3, 4, 7))
                        if (int(fields[6]) == stamp + step - 1 and stamp % step == 0
                                and all(map(math.isfinite, values)) and values[2] > 0):
                            rows[stamp] = values
        except (ApiError, NetworkError) as error:
            if not retryable(error) and getattr(error, "status", None) not in (403, 404):
                raise
            rows = None
        except (ValueError, IndexError, zipfile.BadZipFile):
            rows = None
        self.kline_archives[key] = rows
        return rows

    def ratios(self, start, end):
        result = {}
        for chunk in range(floor(start, DAY), end, DAY):
            rows = self.cache_chunk("ratios-5m", chunk, DAY, self.fetch_ratios)
            result.update((timestamp, ratio) for timestamp, ratio in rows.items() if start <= timestamp < end)
        return result

    def fetch_ratios(self, start, end):
        if end <= start:
            return {}, False
        if start + DAY <= self.as_of_ms:
            try:
                archived = self.archived_ratios(start)
            except (ApiError, NetworkError) as error:
                if not retryable(error) or start + 29 * DAY <= self.as_of_ms:
                    raise
                archived = None
            if archived is not None and (archived or start + 29 * DAY <= self.as_of_ms):
                return archived, True
        # The REST endpoints document a rolling 30-day window.
        start = max(start, self.as_of_ms - 29 * DAY)
        if end <= start:
            return {}, False
        request_params = {"symbol": self.symbol, "period": "5m", "limit": 300,
                          "start_time": start, "end_time": end - 1}
        streams = []
        for kind in ("account", "position"):
            try:
                data = self.client.json(f"/api/market/top-long-short-{kind}-ratio", request_params)
            except ApiError as error:
                if error.status == 400 or error.upstream_code in (-1002, -2014, -2015):
                    return {}, False
                raise
            streams.append({row["timestamp"]: float(row["long_short_ratio"]) for row in data["items"]
                            if start <= row["timestamp"] < end})
        accounts, positions = streams
        return {stamp: (value, positions[stamp]) for stamp, value in accounts.items()
                if stamp in positions and valid_ratio(value, positions[stamp])}, False

    def archived_ratios(self, start):
        day = datetime.fromtimestamp(start / 1000, timezone.utc).date().isoformat()
        symbol = quote(self.symbol, safe="")
        url = f"{ARCHIVE}/{symbol}/{symbol}-metrics-{day}.zip"
        try:
            blob = self.client.market_archive(url, max_bytes=2 << 20)
        except ApiError as error:
            if error.status == 404:
                return None
            raise
        rows = {}
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            member = archive.infolist()[0]
            if len(archive.infolist()) != 1 or member.file_size > 4 << 20:
                raise RuntimeError(f"无效的币安指标归档 {self.symbol} {day}")
            with archive.open(member) as binary:
                for row in csv.DictReader(io.TextIOWrapper(binary, encoding="utf-8-sig")):
                    if row["symbol"] != self.symbol:
                        raise RuntimeError(f"币安指标归档中的币对不匹配 {self.symbol} {day}")
                    timestamp = int(datetime.fromisoformat(row["create_time"]).replace(tzinfo=timezone.utc).timestamp() * 1000)
                    if not start <= timestamp < start + DAY:
                        continue
                    try:
                        accounts = float(row["count_toptrader_long_short_ratio"])
                        positions = float(row["sum_toptrader_long_short_ratio"])
                    except ValueError:
                        continue
                    if valid_ratio(accounts, positions):
                        rows[timestamp] = (accounts, positions)
        return rows


def valid_ratio(accounts, positions):
    return accounts > 0 and positions > 0 and math.isfinite(accounts) and math.isfinite(positions)
