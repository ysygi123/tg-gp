# GP 策略台

本地查看 `gp.gp_data`，并导入 Premium 策略频道的 Telegram JSON 导出。

## 启动

需要 Go 1.23 或以上版本，以及运行中的 MySQL 和 `gp_data` 表。在项目根目录运行以下命令。

```sh
go run .
```

默认监听本机的 `127.0.0.1:8080`，前端和 API 共用该地址和端口。 [打开本机策略台](http://127.0.0.1:8080)

在运行服务的 Mac 上，以下命令会显示默认网络接口的 IPv4 地址。

```sh
ipconfig getifaddr "$(route -n get default | awk '/interface:/{print $2}')"
```

默认连接本地 MySQL `127.0.0.1:33306` 的 `gp` 库，账号为 `root`，密码使用本地 Docker Compose 的开发配置。可以用 `MYSQL_ADDR`、`MYSQL_DATABASE`、`MYSQL_USER` 和 `MYSQL_PASSWORD` 覆盖。若要改用其他 HTTP 端口，例如 `8081`，运行 `HTTP_ADDR=127.0.0.1:8081 go run .`。

### 旧表迁移

部署到旧库时，先执行 [价格精度迁移](migrations/001_price_precision.sql)，把价格的小数位从两位扩到八位。若历史 `gp_name` 仍带 `.P` 后缀，再执行 [标的名称迁移](migrations/002_normalize_gp_name.sql)。

```sh
mysql -h 127.0.0.1 -P 33306 -u root -p gp < migrations/001_price_precision.sql
mysql -h 127.0.0.1 -P 33306 -u root -p gp < migrations/002_normalize_gp_name.sql
```

## 查询

页面默认查询北京时间的当天，按 `date DESC, datetime DESC, id DESC` 分页显示。在「每页条数」中输入数量，再点击「查询」。日期范围包含开始和结束当天。点击「详情」可以查看 Telegram 原文。

列表每行的 `symbol_history_stats` 来自该标的全部历史记录，采用统计看板的口径。页面显示 TP1、TP2、TP3 胜率和止损率，按每 20 个百分点分为白、绿、蓝、紫、红五档，100% 属于红档。没有样本的指标显示 `—`。

「标的名称」支持忽略大小写的片段搜索，可搭配「全部日期」「单日」或「日期范围」。搜索结果按标的统计 TP1、TP2、TP3 胜率和止损率，统计范围包含各页。各档胜率以设置了对应止盈价的未取消策略为分母。止损率使用 `is_fail`，以全部未取消策略为分母。

「模型回测」标题栏可收起或展开回测内容。下方的「统计看板」默认显示北京时间当天，并随列表查询范围更新，覆盖所有匹配页。看板按全部、多空、震荡／趋势及策略类型与方向的组合显示总单数、各档止盈率、止损率和取消率。总单数和取消率的分母包含已取消的策略。缺少策略类型时按两档止盈判为震荡、三档判为趋势。

左侧「统计看板」默认展示全部日期的各标的统计，可独立按标的名称或日期筛选。切回「列表看板」时保留策略列表的筛选和页码。

左侧「胜率统计」默认查询北京时间当天，也可查询全部日期或日期范围。策略按标的全部历史的 TP1 胜率分为五档，每档宽 20 个百分点，包含下限，最后一档包含 100%。触达 TP1 即为命中。页面同时显示每档全部策略及三版模型分均大于 60% 的策略的 TP1、TP2、TP3、止损和取消比例。分数使用列表所选回测批次，优先取测试分，其余取参考分。没有历史 TP1 样本的策略单列。

点击统计表的 TP1、TP2、TP3 胜率或止损率表头可切换排序。首次点击按比例从高到低排列，再点同一列切为从低到高。相同比例按标的名称排列，没有样本的标的始终排在末尾。

点击统计表中的标的名称可分页查看该标的的全部历史策略，并按多单和空单查看同口径的止盈与止损统计。方向取自 Telegram 原始信号的首行。

- `GET /api/gp-data` 返回今天的全部记录。
- `GET /api/gp-data?date=2026-12-07` 返回指定单日的全部记录。
- `GET /api/gp-data?start_date=2026-12-01&end_date=2026-12-07` 返回指定范围的全部记录。
- `GET /api/gp-data?start_date=2026-12-01&end_date=2026-12-07&page=2&page_size=100` 查询日期范围的第 2 页，每页 100 条。
- `GET /api/gp-data?summary=1&page_size=40` 额外返回当前筛选范围的 `summary`，包括 `overall`、`by_direction`、`by_strategy` 和 `by_strategy_direction`。每组返回 `total`、`cancel_count` 及止盈、止损计数。方向键为 `long`、`short`，策略类型键为 `range`、`trend`。
- `GET /api/gp-data/win-rate-stats?all_dates=1` 返回胜率看板的计数。`bands` 按历史 TP1 胜率从低到高排列，`overall` 为合计，`no_history` 为无历史 TP1 样本。各组的 `all` 和 `qualified` 分别为全部策略和三版模型分均大于 60% 的策略。可指定 `backtest_run_id`，省略时使用最新批次。`missing_scores` 是当前范围内三版模型分不齐的策略数。
- `GET /api/gp-data?all_dates=1&symbol=btc&page_size=40` 搜索全部日期的匹配标的并返回第一页。`all_dates=1` 与日期参数互斥。`symbol` 也可搭配单日或日期范围。搜索有结果时，`symbol_stats` 按 `gp_name` 返回各档的 `tp1_count`、`tp1_hits` 等分母和触达数量，以及 `signal_count` 和 `stop_loss_hits`。
- `GET /api/gp-data/symbol-stats?all_dates=1` 在 `items` 中返回所有标的统计。该接口使用相同的统计口径，也接受日期和 `symbol` 参数。
- 两个查询接口都接受 `sort_by=tp1|tp2|tp3|stop_loss` 和 `sort_order=asc|desc`，仅对标的统计排序。指定 `sort_by` 时默认降序。省略排序参数时按标的名称排列。
- `GET /api/gp-data?all_dates=1&symbol=BTCUSDT&symbol_exact=1&page_size=40` 查询该标的的历史策略。精确匹配包含相同标的的旧 `.P` 记录，`direction_stats` 返回当前查询范围内的 `long`、`short` 和方向未识别的未取消策略数 `unknown_count`。方向统计覆盖全部匹配页。

`POST /api/gp-data/ai-score` 接收 `{"id":123,"ai_score":"0.87654321"}`，只更新该记录的 `ai_score`。`id` 可从列表接口获取。返回和错误约定见 [AGENTS.md](AGENTS.md#post-apigp-dataai-score)。

## 导入

点击页面右上角「导入 JSON」，选择 Telegram Desktop 导出的 `result.json`，或直接提交文件。

```sh
curl --fail-with-body http://127.0.0.1:8080/api/import \
  -H 'Content-Type: application/json' \
  --data-binary @/Users/huiqi09/work/ChatExport_2026-12-07/result.json
```

- 使用现有字段 `messsage_id` 匹配同一频道的原始策略。重复导入会同步策略字段，保留已有 `ai_score` 和状态。新策略的评分和状态使用表默认值。
- 回复通过 `reply_to_message_id` 找到原始策略，写入明确触达的止盈点或止损。全目标止盈只标记有配置的目标，明确取消写入 `is_cancle`。
- 一次导入在同一事务中完成。未找到原始策略的回复计入未匹配，补齐原始策略后可重传。

## 币安合约行情

Go 服务提供 K 线、大户账户数多空比和大户持仓量多空比。启动后可通过同一地址直接调用，参数和示例见 [币安行情接口文档](docs/binance-market-api.md)。AI 可从 `GET /api/market/openapi.json` 读取 [OpenAPI 契约](web/api/market/openapi.json)。若上游要求鉴权，在服务端设置 `BINANCE_API_KEY`。

## 群单训练与回测


首页的「模型回测」可切换近期批次，并比较同一批测试单上的成交数、胜率、模拟净收益和最大回撤。点击「查看测试期策略」后，列表和详情会展示该批次保存的逐单评分。接口和维护入口见 [项目导航](docs/project-guide.md)。

第 13 版增加按策略类型、多空和止损距离估分的 `grouped` 模型。更新后先重启 Go 服务。全库重训与补回放都支持 `--variant all`（默认全部可用模型）、`legacy`（原三版）或单个模型名。加 `--dry-run` 可先查看结果。每次实际保存都生成新批次，保留来源批次。

```sh
# 全库重跑，首次使用分组版建议先跑这条
.venv/bin/python -m training train --all-dates --variant all

# 导入新单后，只补最新批次中没有明细的策略
.venv/bin/python -m training replay --variant all
```

Python 工具通过 Go API 读取群单和币安合约行情，按时间训练、校准和回测。样本充足时，在校准期内比较梯度提升树、逻辑回归以及加入方向特征后的概率误差。训练时加 `--dry-run` 可先看对照报告，不保存批次或回写止损。模型、逐单结果、回测报告和行情缓存保存在同一个 MySQL 库。初始化、训练、单笔打分、缺分排查和止损补写集中在 [训练、打分与回测](docs/strategy-training.md)。

接口参数、响应字段和维护检查见 [AGENTS.md](AGENTS.md)。
