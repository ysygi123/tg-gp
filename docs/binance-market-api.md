# 币安合约行情接口

行情服务接入币安 USDⓈ-M Futures REST API。项目对外提供三个只读接口，适合页面、脚本和 AI 调用。服务实时向币安查询，使用现有的 Go 服务端口。启动方式见 [README.md](../README.md)。

机器可读的契约见 [OpenAPI 3.1](../web/api/market/openapi.json)。运行后，调用方可以从同一个服务的 `GET /api/market/openapi.json` 获取契约。示例使用默认的本机地址 `127.0.0.1:8080`，如已通过 `HTTP_ADDR` 设置其他端口，请同步修改示例中的端口。

## 上游对接

上游主机是 `https://fapi.binance.com`。三种查询都使用 `GET`。以下对应关系、参数范围和历史窗口来自[币安合约行情文档](https://developers.binance.com/zh-CN/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data#long-short-ratio)。

| 对外路径 | 币安路径 | 统计口径 | `limit` 默认值／最大值 |
| --- | --- | --- | --- |
| `/api/market/klines` | `/fapi/v1/klines` | 合约成交价、成交量和成交笔数 | 500／1500 |
| `/api/market/top-long-short-account-ratio` | `/futures/data/topLongShortAccountRatio` | 保证金余额排名前 20% 的持仓账户中，净多与净空的账户数量占比，每个账户计一次 | 30／500 |
| `/api/market/top-long-short-position-ratio` | `/futures/data/topLongShortPositionRatio` | 同类大户按多仓和空仓的持仓量统计占比 | 30／500 |

两种大户指标的上游历史窗口都是最近 30 天。`longShortRatio` 表示对应口径下多头与空头的比值。持仓量接口也使用 `longAccount` 和 `shortAccount` 字段名，但这两个值表示持仓量占比。币安对两种大户指标注明每 IP 5 分钟 1,000 次请求，K 线按 `limit` 计入请求权重。[币安限速说明](https://developers.binance.com/zh-CN/docs/products/derivatives-trading-usds-futures/general-info)

币安文档标注两种大户接口使用 `X-MBX-APIKEY`。在当前环境已实测三项匿名请求成功。若环境要求鉴权，在运行 Go 服务的终端设置 `BINANCE_API_KEY`。Go 服务只在请求两种大户指标时向币安附上该 Header。对外调用方无需传币安 Key。

## 对外参数

| 参数 | 适用接口 | 格式与规则 |
| --- | --- | --- |
| `symbol` | 全部 | 必填，例如 `BTCUSDT`。服务会转为大写并去掉末尾 `.P` |
| `interval` | K 线 | 必填，区分大小写。支持 `1m`、`3m`、`5m`、`15m`、`30m`、`1h`、`2h`、`4h`、`6h`、`8h`、`12h`、`1d`、`3d`、`1w`、`1M` |
| `period` | 两种大户多空比 | 必填。支持 `5m`、`15m`、`30m`、`1h`、`2h`、`4h`、`6h`、`12h`、`1d` |
| `limit` | 全部 | 可选正整数，默认值和上限见对接表 |
| `start_time` | 全部 | 可选，非负 Unix 毫秒整数。转发为 `startTime` |
| `end_time` | 全部 | 可选，非负 Unix 毫秒整数。转发为 `endTime` |

省略两个时间参数时返回最近的数据。两个都传入时，`start_time <= end_time`。每个参数只能传一次。超过上游限制时可以使用更窄的时间段分次查询，服务按单次请求返回。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/market/klines?symbol=BTCUSDT&interval=1h&limit=24'
curl --fail-with-body 'http://127.0.0.1:8080/api/market/top-long-short-account-ratio?symbol=BTCUSDT&period=1h&limit=24'
curl --fail-with-body 'http://127.0.0.1:8080/api/market/top-long-short-position-ratio?symbol=BTCUSDT&period=1h&limit=24'
```

## 响应字段

成功响应为 JSON 对象。`symbol` 是规范化后的合约标的，`interval` 或 `period` 是查询周期，`items` 是记录数组。没有数据时 `items` 为 `[]`。记录沿用币安的顺序。价格、数量和比例以字符串返回，计算时可使用十进制数值类型。时间戳均为 Unix 毫秒整数。

### K 线的 `items`

| 字段 | 类型 | 币安数组索引与含义 |
| --- | --- | --- |
| `open_time` | 整数 | 0，开盘时刻。一组 `symbol` 与 `interval` 内可按它去重 |
| `open`、`high`、`low`、`close` | 字符串 | 1 至 4，开盘、最高、最低、收盘价 |
| `volume` | 字符串 | 5，基础资产成交量 |
| `close_time` | 整数 | 6，收盘时刻 |
| `quote_volume` | 字符串 | 7，计价资产成交额 |
| `trade_count` | 整数 | 8，成交笔数 |
| `taker_buy_volume`、`taker_buy_quote_volume` | 字符串 | 9、10，主动买入的成交量和成交额 |

币安数组索引 11 是保留字段。最近一根 K 线可能还在形成，做已收盘分析时可按 `close_time` 筛选。

### 两种多空比的 `items`

| 字段 | 类型 | 币安字段 | 账户数接口／持仓量接口 |
| --- | --- | --- | --- |
| `timestamp` | 整数 | `timestamp` | 币安该周期的统计时间 |
| `long_short_ratio` | 字符串 | `longShortRatio` | 多仓账户数与空仓账户数之比／多仓持仓量与空仓持仓量之比 |
| `long_share` | 字符串 | `longAccount` | 多仓账户占比／多仓持仓量占比 |
| `short_share` | 字符串 | `shortAccount` | 空仓账户占比／空仓持仓量占比 |

占比按小数返回，例如 `"0.65"` 表示 65%。接口保留币安返回值，调用方可按 `symbol`、`period` 和 `timestamp` 对齐两种指标。对齐 K 线时分别使用 K 线的开收盘时刻与多空比的统计时刻。

## 错误处理

错误响应包含 `code` 和 `error`。币安返回 HTTP 错误时附带 `upstream_status`，能读取到 Binance 数字错误码时附带 `upstream_code`。

| HTTP | `code` | 含义 |
| --- | --- | --- |
| 400 | `INVALID_QUERY` | 本地参数校验失败 |
| 400 | `UPSTREAM_BAD_QUERY` | 币安拒绝参数，例如标的无效 |
| 429 | `UPSTREAM_RATE_LIMIT` | 币安限流，若上游提供则转发 `Retry-After` |
| 451 | `UPSTREAM_RESTRICTED` | 上游拒绝提供该请求的数据 |
| 502 | `UPSTREAM_AUTH` | 币安鉴权失败，检查服务端的 `BINANCE_API_KEY` |
| 502 | `UPSTREAM_ERROR`、`UPSTREAM_UNAVAILABLE`、`UPSTREAM_INVALID_RESPONSE` | 上游 HTTP 错误、连接错误或数据格式异常 |
| 504 | `UPSTREAM_TIMEOUT` | 上游超时，Go HTTP 客户端的单次请求超时为 10 秒 |

实现位于 [market.go](../market.go)，路由注册位于 [main.go](../main.go)。修改接口时同步更新此文档和 OpenAPI。
