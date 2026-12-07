# 群单训练与回测

训练命令读取 Go 的群单接口、币安 USDⓈ-M 成交价 K 线和两种大户多空比。Python 在本机完成行情匹配、打标签、训练和回测，通过 Go 保存结果。运行只需要现有 MySQL、Go 服务和 Python 3.9 或以上。

## 安装与运行

在项目根目录执行一次迁移和依赖安装。

~~~sh
mysql -h 127.0.0.1 -P 33306 -u root -p gp < migrations/003_strategy_training.sql
python3 -m venv .venv
.venv/bin/python -m pip install -r training/requirements.txt
~~~

在一个终端生成训练接口的 token，再以同一环境启动本机 Go 服务。示例用 `8081`，可以与现有策略台同时运行。令牌保存在用户目录下的本机文件中。

~~~sh
umask 077
test -s "$HOME/.tg-gp-training-token" || openssl rand -hex 32 > "$HOME/.tg-gp-training-token"
export TRAINING_API_TOKEN="$(cat "$HOME/.tg-gp-training-token")"
HTTP_ADDR=127.0.0.1:8081 go run .
~~~

在另一个终端使用同一 token 执行训练。命令会输出批次 ID 和汇总，逐单明细与模型由 MySQL 保存。

~~~sh
export TRAINING_API_TOKEN="$(cat "$HOME/.tg-gp-training-token")"
export GP_API_URL=http://127.0.0.1:8081
.venv/bin/python -m training train --start 2026-11-01 --end 2026-12-07
~~~

如需复用模型，为一笔已经进入 `gp_data` 的群单打分。从训练输出复制批次 ID，按群单原始日期查单。

~~~sh
.venv/bin/python -m training score --run-id "$RUN_ID" --date 2026-12-07 --signal-id "$SIGNAL_ID"
~~~

其中 `RUN_ID` 和 `SIGNAL_ID` 是批次 ID 与群单 ID。模型变体默认 `klines`。若该批次有大户指标版，可以传 `--variant positioning`。查看报告用 `GET /api/ml/runs/{id}`，请求头包含 `Authorization: Bearer <token>`。命令只读取可信训练批次中的序列化模型。

## 回放和训练口径

- **时间**。原发单时间取 Telegram Unix 时间，以北京时间的日期查询。库里保存的是最后一次编辑后的文本和点位，编辑过的单从编辑时刻开始使用该快照。每笔单的明细保留原发单时间及实际采用的时间。
- **模型输入**。5 分钟 K 线计算 15、30、60 分钟行情，1 小时 K 线补充币对及 BTC 的 4 小时与 24 小时变化。K 线须在信号当时已收盘。大户指标取发单前至少滞后一根的 5 分钟记录，并计算 15 分钟和 1 小时变化。已归档的指标通过币安日归档补齐，近期未归档时走项目已有的两种大户比值接口。归档提供统计时刻，历史发布延迟用一根 5 分钟周期近似。
- **历史成交**。从信号后的第一根完整 1 分钟 K 线开始，按做多或做空的限价触及规则模拟。默认 60 分钟入场有效期，入场后观察 360 分钟。按实际配置的止盈档数均分仓位，止损或到期成交用于结清剩余仓位。若同根 K 线无法确定入场与止盈或止盈与止损的先后，标记为 `ambiguous_bar`。未成交、行情缺口和未结束的单各有状态，保留在逐单明细中。
- **成本及分仓**。默认单边手续费 5 bps、滑点 2 bps，可通过 `--fee-bps` 和 `--slippage-bps` 设置。回测里的 25U/12U 是名义仓位，分数门槛默认 0.5。收益模型包含价差和上述成本。资金费、杠杆、保证金占用及实际委托队列需要真实执行规则和额外数据。最大回撤按已结算交易的净盈亏计算。
- **群内状态**。`is_tp1`、`is_tp2`、`is_tp3`、`is_fail`、`is_cancle` 用于对照。当前库只保存标记，缺少回复生效时间，因此这些字段不作为训练特征，也不用于按事后状态删单。模拟结果保存在训练表。
- **独立测试**。按日期将数据分为训练、概率校准和测试三个阶段。结果跨进下一阶段的样本从前一段剔除。模型目标是成交后整单扣掉模拟成本是否盈利。当大户数据覆盖足够时，两套模型使用相同的训练与校准样本并在相同的测试样本上比较。报告列出全跟、按分数分仓和只做高分单三套结果。高分门槛在校准段设置，测试段按原门槛执行。报告中的覆盖率分母是对应测试集合中可判定盈亏的成交单。

## MySQL

| 表 | 内容 |
| --- | --- |
| `ml_market_cache` | 以序列、币对和区间起点作为键，缓存已结束区间的币安 K 线和大户多空比。数据以 gzip JSON 保存。 |
| `ml_backtest_runs` | 每次训练和回测的批次、参数、日期边界与汇总。 |
| `ml_models` | 每批模型变体及序列化模型。 |
| `ml_backtest_signals` | 每笔历史单的输入、行情回放、结算、群内原状态和适用的测试分数。 |

批次、模型和逐单明细同事务提交。命令可以在失败后复用已经缓存的行情。已有的 `gp_data` 字段继续供群单查询与导入使用。
