# GP 策略台

本地查看 `gp.gp_data`，并导入 Premium 策略频道的 Telegram JSON 导出。

## 启动

需要 Go 1.23 或以上版本，以及运行中的 MySQL 和 `gp_data` 表。在项目根目录运行以下命令。

```sh
go run .
```

默认监听 `0.0.0.0:8080`，前端和 API 共用 `8080` 端口。本机打开 [http://127.0.0.1:8080](http://127.0.0.1:8080)。同一局域网内的其他设备使用运行服务的电脑的局域网 IPv4 地址，例如 `http://192.168.1.100:8080`。查询和导入接口使用同样的主机地址和端口。

在运行服务的 Mac 上，以下命令会显示默认网络接口的 IPv4 地址。

```sh
ipconfig getifaddr "$(route -n get default | awk '/interface:/{print $2}')"
```

默认连接本地 MySQL `127.0.0.1:33306` 的 `gp` 库，账号为 `root`，密码使用本地 Docker Compose 的开发配置。可以用 `MYSQL_ADDR`、`MYSQL_DATABASE`、`MYSQL_USER` 和 `MYSQL_PASSWORD` 覆盖。若要改用其他 HTTP 端口，例如 `8081`，运行 `HTTP_ADDR=0.0.0.0:8081 go run .`。

### 旧表迁移

部署到旧库时，先执行 [价格精度迁移](migrations/001_price_precision.sql)，把价格的小数位从两位扩到八位。若历史 `gp_name` 仍带 `.P` 后缀，再执行 [标的名称迁移](migrations/002_normalize_gp_name.sql)。

```sh
mysql -h 127.0.0.1 -P 33306 -u root -p gp < migrations/001_price_precision.sql
mysql -h 127.0.0.1 -P 33306 -u root -p gp < migrations/002_normalize_gp_name.sql
```

## 查询

页面默认查询北京时间的当天，按 `date DESC, datetime DESC, id DESC` 分页显示。在「每页条数」中输入数量，再点击「查询」。日期范围包含开始和结束当天。点击「详情」可以查看 Telegram 原文。

- `GET /api/gp-data` 返回今天的全部记录。
- `GET /api/gp-data?date=2026-12-07` 返回指定单日的全部记录。
- `GET /api/gp-data?start_date=2026-12-01&end_date=2026-12-07` 返回指定范围的全部记录。
- `GET /api/gp-data?start_date=2026-12-01&end_date=2026-12-07&page=2&page_size=100` 查询日期范围的第 2 页，每页 100 条。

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

启动训练接口、训练、单笔打分和补写止损的命令集中在 [命令速查](docs/strategy-commands.md)。

首页的「模型回测」可切换近期批次，并比较同一批测试单上的成交数、胜率、模拟净收益和最大回撤。点击「查看测试期策略」后，列表和详情会展示该批次保存的逐单评分。接口和维护入口见 [项目导航](docs/project-guide.md)。

Python 工具通过 Go API 读取群单和币安合约行情，按时间训练 Gradient Boosting 并回测。模型、逐单结果、回测报告和行情缓存保存在同一个 MySQL 库。初始化迁移、运行命令和结果口径见 [训练与回测说明](docs/strategy-training.md)。

接口参数、响应字段和维护检查见 [AGENTS.md](AGENTS.md)。
