# GP 策略台项目导航

Go 服务连接 MySQL，同时提供 JSON API 和内嵌网页。Python 工具读取群单及市场数据，离线训练模型并保存回测批次。

| 任务 | 从哪里开始 |
| --- | --- |
| 启动服务和定位路由 | 根目录的 `main.go`，默认端口 `8080` |
| 查询、分页和逐单回测关联 | `list.go`，策略主键为 `gp_data.id` |
| 导入 Telegram 和更新群内结果 | `telegram.go` 和 `import.go` |
| 写策略 AI 评分 | `score.go`，对应 `gp_data.ai_score` |
| 币安行情和错误映射 | `market.go` 及 [行情接口说明](binance-market-api.md) |
| 保存训练产物和读取模型文件 | `training.go`，由本机 Go 服务提供 `/api/ml/` 接口 |
| 训练、行情回放和预测 | `training/__main__.py`、`training/market.py`、`training/strategy.py`、`training/model.py`、`training/grouped.py` |
| 群单格式与策略特征 | `training/channel.py`，历史格式和回测口径见 [训练说明](strategy-training.md#回放和训练口径) |
| 页面和回测汇总 | `web/index.html`、`web/app.js`、`web/styles.css`、`backtest_view.go` |

## 数据关联

策略记录使用数据库主键 `gp_data.id`。Telegram 消息 ID 使用 `messsage_id`，用于同频道导入去重。逐单回测通过 `ml_backtest_signals.(run_id, signal_id)` 关联到对应的批次和策略。MySQL 表由 `migrations/003_strategy_training.sql` 创建，模型文件、汇总和逐单数据随批次同事务提交。

页面的「单独录入分」读取 `gp_data.ai_score`，写入入口为 `POST /api/gp-data/ai-score`。页面的「成交后净赚概率」读取所选批次的 `detail.scores` 和 `detail.reference_scores`。其中 `klines` 是 K 线模型，`positioning` 加入大户账户数及持仓量指标，`channel` 加入可在训练期获得的群单特征，`grouped` 根据策略类型、方向及止损距离分组估计。评分是在模拟成交的前提下，估计整单扣成本后净赚的概率，值域为 0 到 1。重复信号有完整特征时可以显示参考分，回放中仍保留其重复状态。

## 回测展示接口

| 请求 | 返回 |
| --- | --- |
| `GET /api/backtests` | `items` 包含最近 20 个已入库的批次，按创建时间倒序。每项有 `id`、Unix 秒 `created_at`、展示所用的 `settings` 和 `report`。空库返回 `items: []`。 |
| `GET /api/gp-data?date=2026-11-30&backtest_run_id=<UUID>` | 原有日期范围、分页和统计照常适用。匹配该批次的策略附加 `backtest`，无匹配时省略该字段。 |

第 13 版起，`settings.implementation_version` 显示算法版本，补回放的 `settings.replay.variants` 标记本次新增行使用的模型。分组版在 `backtest.grouped_stats` 返回 `strategy_type`、`side`、`stop_distance_bin`、`wins` 和 `count`，无此分数时为 `null`。各模型 `test` 和可选的 `matched_test` 下，`above_60` 单独统计该模型分数超过 60% 的测试单。

逐单 `backtest` 包含 `status`、`stop_hit`、`net_return`、`scores`、`reference_scores`、`split`、`strategy_type`、`channel_format`、`first_signal_id`、`direction_conflict`。时间线来自 `original_signal_ms`、`available_ms`、`entry_ms`、`outcome_known_ms` 和 `exits`。时间戳单位为毫秒，页面显示北京时间。缺失值为 `null`。已结算单的 `stop_hit` 为布尔值。原始止损事件 `stop` 记为 `true`，TP1 后移到入场价的保本退出事件为 `breakeven`。旧批次从 `detail.exits` 恢复该值。收益率以小数表示，例如 `0.02` 显示为 2%。`stop_loss` 来自累计的 `gp_data.is_fail`；选中批次时，页面读取 `backtest_stop_loss`，只统计该批次的原始止损。页面优先使用模型共享的 `matched_test` 测试样本，没有共用集时使用 `test` 指标。最大回撤按已实现盈亏计算。

页面通过 `/api/backtests` 读取摘要，通过 `/api/gp-data` 读取逐单评分。训练产物写入、完整训练报告和模型文件由同一个本机 Go 服务的 `/api/ml/` 接口提供。 [训练说明](strategy-training.md)

第 10 版起，`/api/backtests` 的每版模型摘要提供 `high_only_cutoffs`，以策略类型为键。交易统计提供 `stop_rate`，按所选已结算单中触发原始止损的比例计算。没有选中交易或旧批次缺少该指标时返回 `null`。

新批次的 `all_follow`、`score_sizing` 和 `high_scores_only` 提供 `take_profit_levels`。各档的 `count` 为配置了该价位的已结算模拟成交数，`hits` 为回放触达数，`rate` 为两者之比。没有配置样本时 `rate` 为 `null`。

## 验证

在项目根目录运行以下检查。

~~~sh
go test ./...
go vet ./...
node --check web/app.js
.venv/bin/python -m unittest training.test_strategy training.test_channel training.test_evaluation
~~~

用独立端口连接现有 MySQL 的方式见 [README](../README.md)。页面检查可切换批次、进入测试期、分页，打开有分与未评分记录的详情。验证接口时分别请求有和没有 `backtest_run_id` 的策略列表，确认返回的原策略及统计一致。若本地尚未应用训练迁移，先按 [训练说明](strategy-training.md) 初始化相关表。
