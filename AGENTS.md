# GP 策略台维护说明

这是一个通过 Go 和 MySQL 查看 Telegram 策略的本地应用。`main.go` 配置数据库、HTTP 路由和内嵌静态资源。`list.go` 负责查询，`telegram.go` 解析频道导出，`import.go` 执行事务写入。`web/` 中的 HTML、CSS 和 JavaScript 由 Go 服务直接提供。

在项目根目录运行 `go run .`。HTTP 默认监听 `0.0.0.0:8080`，本机用 `http://127.0.0.1:8080`，局域网设备用服务所在电脑的局域网 IPv4 地址。前端和 API 共用这个端口，可用 `HTTP_ADDR` 覆盖。默认 MySQL 地址为 `127.0.0.1:33306`，数据库为 `gp`。环境变量与 SQL 迁移见 [README.md](README.md)。`docker-mysql/data/` 是运行中的 MySQL 数据目录。

首次接手时可从 [项目导航](docs/project-guide.md) 查找文件、表和验证方法。训练与模拟成交的口径见 [训练与回测](docs/strategy-training.md)。

## `GET /api/gp-data`

查询 `gp_data`。默认使用北京时间当天，按 `date DESC, datetime DESC, id DESC` 排序。同时省略 `page` 和 `page_size` 时返回选定日期内的全部记录。

| 参数 | 用法 |
| --- | --- |
| `date` | 单日查询，例如 `2026-12-07` |
| `start_date`、`end_date` | 范围查询，两个参数都要填写，包含开始和结束当天 |
| `page` | 可选正整数。超过最后一页时返回最后一页 |
| `page_size` | 可选正整数。只传 `page_size` 时返回第一页，只传 `page` 时默认每页 40 条 |
| `backtest_run_id` | 可选回测 UUID。通过 `gp_data.id` 关联该批次，返回存在的逐单回测摘要 |

日期格式为 `YYYY-MM-DD`。单日参数与范围参数互斥。日期无效、范围倒序、页码或每页条数无效时返回 `400`。

- `today` 是北京时间的当前日期。`start_date`、`end_date` 是实际查询边界。
- `page`、`page_size`、`total` 是分页信息。全量返回时 `page` 为 `1`，`page_size` 等于 `total`。`take_profit`、`stop_loss` 分别统计查询范围中至少有一个止盈点触达、或已触达止损的策略数。
- `stop_loss` 读取 `gp_data.is_fail`，包含 Telegram 确认的止损和已回写的币安行情回测止损。逐批回测来源可通过 `item.backtest.stop_hit` 查询。
- `items` 是本次返回的数据库记录。消息 ID 使用数据库现有拼写 `messsage_id`，取消状态使用 `is_cancle`。`messages` 是 JSON 原文，价格和评分以十进制字符串返回。无记录时 `items` 返回空数组。
- 传入有效 `backtest_run_id` 后，响应回显所选批次，有匹配的记录附加 `item.backtest`。其字段和 `GET /api/backtests` 的约定见 [项目导航](docs/project-guide.md#回测展示接口)。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?date=2026-12-07'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?start_date=2026-11-01&end_date=2026-12-07'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?start_date=2026-11-01&end_date=2026-12-07&page=2&page_size=100'
```

## `POST /api/gp-data/ai-score`

按 `GET /api/gp-data` 返回的数据库主键 `id` 更新单条策略的 `gp_data.ai_score`。请求体只接收 `id` 和 `ai_score`。`id` 为正整数，`ai_score` 接受 JSON 数值或十进制字符串。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data/ai-score' \
  -H 'Content-Type: application/json' \
  -d '{"id":123,"ai_score":"0.87654321"}'
```

成功返回 `200`，响应包含 `id` 和按数据库字段精度保存后的 `ai_score` 字符串。重复提交同一评分也返回 `200`。请求格式或评分超出字段范围时返回 `400`，记录不存在时返回 `404`，请求体超过 4 KiB 时返回 `413`。

## `POST /api/import`

请求体是 Telegram Desktop 导出的 `result.json` 文件内容，使用 `Content-Type: application/json`，上限为 64 MiB。顶层 `id` 必须等于 `telegram.go` 中的 `exportChannelID`，并带有 `messages` 数组。消息 ID 只在频道内唯一，数据库沿用单频道的记录模型。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/import' \
  -H 'Content-Type: application/json' \
  --data-binary @/path/to/result.json
```

| 响应字段 | 含义 |
| --- | --- |
| `total_messages` | 文件内的消息总数 |
| `inserted`、`updated`、`unchanged` | 新增、更新和未变的原始策略数 |
| `replies_matched`、`replies_unmatched` | 已匹配和未找到原始策略的已识别回复数 |
| `outcomes_updated` | 实际发生状态变化的数据库行数 |
| `skipped` | 公告、普通评论、服务消息等跳过的消息数 |

导入先保存原始策略，再处理 `reply_to_message_id` 对应的结果回复。原始策略以 `messsage_id` 匹配，且保留已有 `ai_score` 和所有状态。回复只会把明确触达的 `is_tp1`、`is_tp2`、`is_tp3`、`is_fail` 或明确取消的 `is_cancle` 设置为 `1`。全目标止盈只标记原始策略配置过的点位。找不到原始策略时会计入未匹配，补齐后可重传。

`gp_name` 保存去掉末尾 `.P` 的标的，例如 `CRCLUSDT.P` 保存为 `CRCLUSDT`。`messages` 保留 Telegram 导出的原始名称和文本。一次导入在同一事务中完成，并通过 MySQL 命名锁串行化。相同文件重传不会插入重复策略。

接口使用 `{"error":"…"}` 返回错误。格式或频道错误为 `400`，已有导入占用锁时为 `409`，文件超限为 `413`，数据库操作失败为 `500`。

## 币安合约行情

币安合约行情对外提供 `GET /api/market/klines`、`GET /api/market/top-long-short-account-ratio` 和 `GET /api/market/top-long-short-position-ratio`。上游对应关系、参数、字段口径与错误处理见 [币安行情接口文档](docs/binance-market-api.md)。AI 可以通过同一服务的 `GET /api/market/openapi.json`，或直接读取 [OpenAPI 文件](web/api/market/openapi.json)。行情实现位于 `market.go`，只在调用方请求时访问币安。

## 验证改动

执行 `go test ./...`、`go vet ./...` 和 `node --check web/app.js`。验证查询时检查默认日期、单日、跨日与分页。验证写入时可以在单独的库里复制 `gp_data` 表结构，通过 `MYSQL_DATABASE` 启动服务，连续导入同一文件，检查第二次新增为零。验证止损时准备一条明确的止损回复和一条只提到止损的普通评论，确认只有前者回写 `is_fail`。
