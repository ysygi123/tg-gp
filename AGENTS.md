# GP 策略台维护说明

这是一个通过 Go 和 MySQL 查看 Telegram 策略的本地应用。`main.go` 配置数据库、HTTP 路由和内嵌静态资源。`list.go` 负责查询，`telegram.go` 解析频道导出，`import.go` 执行事务写入。`web/` 中的 HTML、CSS 和 JavaScript 由 Go 服务直接提供。

在项目根目录运行 `go run .`。HTTP 默认监听 `127.0.0.1:8080`，前端、查询 API 和训练 API 共用这个端口，可用 `HTTP_ADDR` 覆盖。默认 MySQL 地址为 `127.0.0.1:33306`，数据库为 `gp`。环境变量与 SQL 迁移见 [README.md](README.md)。`docker-mysql/data/` 是运行中的 MySQL 数据目录。

首次接手时可从 [项目导航](docs/project-guide.md) 查找文件、表和验证方法。训练与模拟成交的口径见 [训练与回测](docs/strategy-training.md)。

## `GET /api/gp-data`

查询 `gp_data`。默认使用北京时间当天，策略按 `date DESC, datetime DESC, id DESC` 排序。同时省略 `page` 和 `page_size` 时返回全部匹配记录。

| 参数 | 用法 |
| --- | --- |
| `date` | 单日查询，例如 `2026-12-07` |
| `start_date`、`end_date` | 范围查询，两个参数都要填写，包含开始和结束当天 |
| `all_dates` | `all_dates=1` 查询全部日期，与三项日期参数互斥 |
| `symbol` | 按标的名称做片段搜索。忽略大小写及首尾空白，并去掉输入末尾的 `.P` |
| `symbol_exact` | `symbol_exact=1` 要求填写 `symbol`，按完整标的名称匹配，同时兼容库中旧的 `.P` 名称 |
| `page` | 可选正整数。超过最后一页时返回最后一页 |
| `page_size` | 可选正整数。只传 `page_size` 时返回第一页，只传 `page` 时默认每页 40 条 |
| `sort_by`、`sort_order` | 对响应中的 `symbol_stats` 排序，取值和规则见「标的统计」。策略行仍按时间排序 |
| `backtest_run_id` | 可选回测 UUID。通过 `gp_data.id` 关联所选批次的逐单回测摘要 |
| `unbacktested` | `unbacktested=1` 只返回所选批次中没有逐单明细或标记为「行情待补」的策略。省略批次 ID 时使用最新批次，可与标的和日期参数组合 |

日期格式为 `YYYY-MM-DD`。单日、日期范围和全部日期三种模式互斥。无效参数返回 `400`，数据库错误返回 `500`。错误体为 `{"error":"…"}`。

- `today` 是北京时间的当前日期。`start_date`、`end_date` 是实际查询边界。查询全部日期时两个边界为空字符串，并返回 `all_dates: true`。标的搜索回显规范化后的 `symbol`，精确匹配时还返回 `symbol_exact: true`。
- `page`、`page_size`、`total` 是分页信息。全量返回时 `page` 为 `1`，`page_size` 等于 `total`。`take_profit`、`stop_loss` 分别统计所有匹配策略中至少有一个 `is_tp1`、`is_tp2` 或 `is_tp3` 为 `1` 的条数，以及 `is_fail` 为 `1` 的条数。两项汇总都包含符合条件的取消记录。
- `items` 是本页的策略记录，无记录时为 `[]`。消息 ID 使用数据库现有拼写 `messsage_id`，取消状态使用 `is_cancle`。`messages` 是 JSON 原文，价格和评分以十进制字符串返回。`is_fail` 可为 `null`。
- `items[].strategy_type` 表示策略类型，`range` 为震荡策略，`trend` 为趋势策略。优先使用 Telegram 原文标注，未标注时按配置的止盈点数量识别，两档为震荡，三档为趋势，其余返回 `null`。列表看板和标的历史列表在标的名称后显示该类型。
- `items[].channel_rule_pass` 和 `items[].channel_model_pass` 分别是 Telegram 原文中的规则通过和模型通过数量，格式为 `{"passed":1,"total":2}`。原文未注明有效计数时返回 `null`。列表看板、标的历史列表和单条详情显示为 `1/2`，缺失时显示 `—`。字段与回测批次无关。
- `items[].symbol_history_stats` 是当前行标的在全部日期内的统计。服务批量查询本页出现的标的，使用与统计看板相同的计数字段。列表的日期、分页和回测批次筛选只决定展示哪些策略行。页面按 `[0%, 20%)`、`[20%, 40%)`、`[40%, 60%)`、`[60%, 80%)`、`[80%, 100%]` 分别显示白、绿、蓝、紫、红色，分母为零时显示 `—`。
- 顶层 `symbol_stats` 在使用 `symbol` 搜索且有匹配时返回，按标的汇总当前查询范围内所有页。每项包含 `gp_name` 和下文的计数字段。
- `symbol_exact=1` 时返回 `direction_stats`。`long`、`short` 分别统计 Telegram 原文首行明确标有「做多」「做空」的记录，范围覆盖全部匹配页。`unknown_count` 是方向未识别的未取消策略数。点击统计表里的标的名称会打开全部日期的精确查询，并沿用列表的分页和单条详情。
- 传入格式有效的 `backtest_run_id` 后，响应回显批次 ID，匹配的策略附加 `items[].backtest`。`backtest_stop_loss` 统计查询范围内该批次已结算的原始止损，缺少批次匹配时为 `0`。逐单字段见 [回测展示接口](docs/project-guide.md#回测展示接口)。
- 使用 `unbacktested=1` 时返回 `unbacktested: true`，分页、计数与标的查询统计按筛选后的策略计算。「行情待补」返回原有的 `items[].backtest`，状态为 `market_unavailable`。待结算和模拟未成交等其他有明细的记录会跳过。没有任何批次时返回范围内的全部策略。此筛选下显式指定不存在的批次返回 `404`。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?date=2026-12-07'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?start_date=2026-11-01&end_date=2026-12-07'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?start_date=2026-11-01&end_date=2026-12-07&page=2&page_size=100'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?all_dates=1&symbol=BTCUSDT&symbol_exact=1&page_size=40'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data?all_dates=1&unbacktested=1'
```

## 标的统计

`GET /api/gp-data/symbol-stats` 接受上文的日期和标的参数，返回查询范围及 `items`。每项是一个 `gp_name` 的统计，空结果为 `items: []`。接口返回全部匹配标的，页面的「统计看板」默认传 `all_dates=1`。直接省略日期参数时，API 使用北京时间当天。

两个查询接口均支持 `sort_by=tp1|tp2|tp3|stop_loss`。`sort_order` 可取 `asc` 或 `desc`，须搭配 `sort_by` 使用，默认 `desc`。排序按实际比例计算，同率及无样本的标的按名称排列，无样本始终排在末尾。省略排序参数时按标的名称排列。无效排序参数返回 `400`。

统计只使用未取消策略。各档 TP 命中数取自群报状态，响应返回计数，页面用分子除以分母得到百分比。指定回测批次的模拟止盈率见 [回测批次接口](#get-apibacktests)。

| 字段 | 含义 |
| --- | --- |
| `signal_count` | 未取消策略数，用作止损率分母 |
| `tp1_count`、`tp2_count`、`tp3_count` | 配置了对应非零止盈价的策略数，用作各档胜率分母 |
| `tp1_hits`、`tp2_hits`、`tp3_hits` | 配置了对应止盈价且对应 `is_tp1`、`is_tp2`、`is_tp3` 为 `1` 的策略数 |
| `stop_loss_hits` | `is_fail=1` 的策略数，包含 Telegram 确认和历史回测回写的止损 |

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data/symbol-stats?all_dates=1&sort_by=tp3&sort_order=desc'
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data/symbol-stats?start_date=2026-12-01&end_date=2026-12-07&symbol=btc'
```

## `POST /api/gp-data/ai-score`

按 `GET /api/gp-data` 返回的数据库主键 `id` 更新单条策略的 `gp_data.ai_score`。请求体只接收 `id` 和 `ai_score`。`id` 为正整数，`ai_score` 接受 JSON 数值或十进制字符串。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/gp-data/ai-score' \
  -H 'Content-Type: application/json' \
  -d '{"id":123,"ai_score":"0.87654321"}'
```

成功返回 `200`，响应包含 `id` 和按数据库字段精度保存后的 `ai_score` 字符串。重复提交同一评分也返回 `200`。请求格式或评分超出字段范围时返回 `400`，记录不存在时返回 `404`，请求体超过 4 KiB 时返回 `413`。

`ai_score` 仍在策略列表 API 中返回。网页的「成交后净赚概率」来自所选回测批次的逐单模型分。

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

## `GET /api/backtests`

返回最近 20 个回测批次，按 `created_at DESC, id DESC` 排序。`items` 中的每项包含批次 `id`、Unix 秒 `created_at`、页面使用的 `settings` 和 `report` 摘要。还没有回测或尚未创建回测表时返回 `items: []`。完整报告由 `GET /api/ml/runs/{run}` 返回。

`report.variants` 按模型版本列出独立测试 `test`，并在有数据时提供共用样本的 `matched_test`、分策略指标 `by_strategy` 和高分筛选门槛 `high_only_cutoffs`。回测交易统计中的 `win_rate` 是扣成本后整单净盈利的比例，`stop_rate` 是已结算交易中触发原始止损的比例。两种比例均用 `0` 到 `1` 的小数表示，缺少样本或旧报告缺少字段时可为 `null`。页面用批次 `id` 查询 `/api/gp-data` 的逐单模型分和模拟出场。 [回测展示接口](docs/project-guide.md#回测展示接口)

新批次在 `all_follow`、`score_sizing` 和 `high_scores_only` 等交易统计下返回 `take_profit_levels`，键为 `tp1`、`tp2` 和 `tp3`。每档的 `count` 是该组合选中、已模拟成交并结算且配置了该档的策略数，`hits` 是其中回放出场事件触达该档的策略数。`rate` 为 `hits / count`，使用 `0` 到 `1` 的小数表示。`count` 为零时 `rate` 返回 `null`。旧批次缺少整个字段时省略 `take_profit_levels`。完整报告也包含同一统计。

第 13 版的 `train`、`replay` 可用 `--variant` 选择全部可用模型、原三版或单一模型。分组版 `grouped` 按策略类型、多空及原始止损距离估分。逐单依据见 `backtest.grouped_stats`。各模型的 `test.above_60` 和 `matched_test.above_60` 统计该模型分数严格超过 60% 的已结算交易。补回放按所选模型为本次处理的策略打参考分，新批次继承来源的所有模型及未重跑的明细。

新批次的模型摘要提供 `high_only_validation`，按策略类型记录候选门槛通过各项校准条件的数量。`tested_cutoffs` 是参与检查的门槛数，`enough_samples_cutoffs` 是两段样本都足够的门槛数，`profitable_cutoffs` 是其中两段都净盈利的门槛数，`qualified_cutoffs` 是再通过原始止损率检查的门槛数。最终采用的门槛见 `high_only_cutoffs`。旧批次缺少该统计时省略它。

```sh
curl --fail-with-body 'http://127.0.0.1:8080/api/backtests'
```

## 训练数据与回测产物

以下接口由 `training.go` 注册，供 Python 训练和打分命令使用。启用前执行训练表迁移。 [SQL 迁移](migrations/003_strategy_training.sql) [训练说明](docs/strategy-training.md)

| 接口 | 用法与响应 |
| --- | --- |
| `GET /api/ml/cache/{series}/{symbol}/{start}` | 读取已缓存的 gzip 行情块。成功返回 `200` 和 `application/octet-stream`，缓存缺失返回 `404` |
| `PUT /api/ml/cache/{series}/{symbol}/{start}` | 写入 gzip 行情块，重复键覆盖。请求体上限 1 MiB，成功返回 `204` |
| `PUT /api/ml/runs/{run}` | 保存回测设置、报告、模型和逐单明细，并在同一个事务内回写满足条件的止损。成功返回 `201` 与 `id`、Unix 秒 `created_at`、`stop_loss_updated` |
| `GET /api/ml/runs/{run}` | 返回 `id`、`created_at`、完整的 `settings` 和 `report`。批次不存在返回 `404` |
| `GET /api/ml/runs/{run}/models/{variant}` | 下载指定模型的二进制产物，成功返回 `200` 和 `application/octet-stream`。找不到模型返回 `404` |
| `PUT /api/ml/runs/{run}/stops` | 按已保存批次补写止损，无需请求体。成功返回 `200` 与 `id`、`stop_loss_updated`。批次不存在返回 `404` |

- 行情缓存键由 `series`、`symbol`、`start` 组成。`series` 支持 `kline-1m`、`kline-5m`、`kline-1h`、`ratios-5m`。`symbol` 使用合约标的，最多 64 个字符，支持字母、数字和下划线，首字符为字母或数字。`start` 是非负的 Unix 毫秒块起点。
- 写入回测批次及补写止损要求 `{run}` 使用小写 UUID 格式。保存批次的 JSON 请求体包含 `settings`、`report`、`models` 和 `signals`，上限 32 MiB。`models` 的键为 `klines`、`positioning`、`channel` 或 `grouped`，值为 Base64 编码的模型文件，每个文件解码后上限 8 MiB。`signals` 每项包含 `signal_id`、`signal_ms`、`symbol`、`status`、`net_return` 和 `detail`。其中 `signal_id` 对应该策略的 `gp_data.id`，在同一批次内唯一，`signal_ms` 以 Unix 毫秒表示，`net_return` 可为 `null`。
- 同一批次 ID 重传字节完全相同的请求体返回 `200`，`stop_loss_updated` 为 `0`。同一 ID 提交不同内容返回 `409`。回写仅为已结算的原始止损策略设置 `is_fail=1`，要求标的和入场、止损、止盈点位与回放记录匹配。保本退出另有状态，重复补写只返回新增的止损标记数。 [回放与止损口径](docs/strategy-training.md#回放和训练口径)
- 补回放提交 `base_run_id` 和本次回放的 `signals`。服务端在同一事务中创建新批次、复制模型及未重跑明细。来源明细为 `market_unavailable` 时可在新批次替换，其他已存在的策略返回 `409`。默认以最新批次补回放时，提交 `require_latest: true`，若写入前出现更新批次则返回 `409`。补回放版本保留原训练测试指标，重跑笔数和本次参考分数量见 `report.replay`，回放日期见 `settings.replay`。
- 训练接口的格式、路径参数或单个模型校验失败返回 `400`，请求体超过接口上限返回 `413`，数据库操作失败返回 `500`。

## 币安合约行情

币安合约行情对外提供 `GET /api/market/klines`、`GET /api/market/top-long-short-account-ratio` 和 `GET /api/market/top-long-short-position-ratio`。上游对应关系、参数、字段口径与错误处理见 [币安行情接口文档](docs/binance-market-api.md)。AI 可以通过同一服务的 `GET /api/market/openapi.json`，或直接读取 [OpenAPI 文件](web/api/market/openapi.json)。行情实现位于 `market.go`，只在调用方请求时访问币安。

## 验证改动

1. 执行 `go test ./...`、`go vet ./...` 和 `node --check web/app.js`。修改训练逻辑时执行 `.venv/bin/python -m unittest training.test_strategy training.test_channel training.test_evaluation`。
2. 查询策略时分别检查默认日期、单日、跨日、全部日期、标的片段与精确匹配。检查分页后顶层统计和多空统计的样本范围，以及列表中同一标的的历史比率。用 `all_dates=1` 的标的统计核对列表行的 `symbol_history_stats`。
3. 在启用 `ONLY_FULL_GROUP_BY` 的 MySQL 上，分别按 TP1、TP2、TP3 和止损率查询升序及降序。检查同率顺序、无样本排在末尾，以及策略行依旧按时间分页。
4. 使用和省略 `backtest_run_id` 各查一次策略列表，核对逐单 `backtest`、`backtest_stop_loss` 与累计 `stop_loss` 的来源。使用已知批次验证摘要、完整报告和模型下载。核对新批次的 `take_profit_levels` 分母是否只包含配置了对应档位的成交单，以及旧批次是否省略该字段。
5. 验证写入时，可通过 `MYSQL_DATABASE` 在独立库里启动服务并复制所需表结构。连续导入同一文件，检查第二次新增为零。用明确的止损回复和只提到止损的普通评论，检查仅明确回复会回写 `is_fail`。
