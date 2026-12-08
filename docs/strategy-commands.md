# 训练、打分与回测命令

以下命令在 `tg-gp` 项目根目录运行。已有 MySQL 和 Python 环境时，从启动训练接口开始。

## 初次安装

~~~sh
mysql -h 127.0.0.1 -P 33306 -u root -p gp < migrations/003_strategy_training.sql
python3 -m venv .venv
.venv/bin/python -m pip install -r training/requirements.txt
~~~

## 启动训练接口

在第一个终端运行。这里用 `8082`，方便和策略台预览同时运行。

~~~sh
umask 077
test -s "$HOME/.tg-gp-training-token" || openssl rand -hex 32 > "$HOME/.tg-gp-training-token"
export TRAINING_API_TOKEN="$(cat "$HOME/.tg-gp-training-token")"
HTTP_ADDR=127.0.0.1:8082 go run .
~~~

在第二个终端设置相同的配置。

~~~sh
export TRAINING_API_TOKEN="$(cat "$HOME/.tg-gp-training-token")"
export GP_API_URL=http://127.0.0.1:8082
~~~

## 导入新群单后训练

在网页导入 Telegram 导出的 `result.json`，再按需要替换起止日期。默认入场有效期为 60 分钟。入场后持仓直到按策略出场或行情截止。到截止仍有持仓的信号标为观察未结束。

~~~sh
.venv/bin/python -m training train --start 2026-11-01 --end 2026-12-07
~~~

训练输出 `run_id` 和 `stop_loss_updated`。前者用于定位模型，后者是本批次新增的 `gp_data.is_fail = 1` 记录数。每次训练会创建独立批次。模型回测面板可以切回旧批次。

可通过 `--entry-minutes` 修改入场有效期，或额外传 `--hold-minutes` 比较指定持仓上限的情形。回放前后采用哪种时间见 [训练与回测口径](strategy-training.md#回放和训练口径)。

## 获取批次 ID 和单笔打分

取最近保存的批次 ID。随后把日期和 `--signal-id` 换成要打分的单，ID 使用策略详情里的「记录 ID」。

~~~sh
RUN_ID="$(curl -fsS "$GP_API_URL/api/backtests" | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["items"][0]["id"])')"
.venv/bin/python -m training score --run-id "$RUN_ID" --date 2026-11-30 --signal-id 2513
.venv/bin/python -m training score --run-id "$RUN_ID" --date 2026-11-30 --signal-id 2513 --variant positioning
.venv/bin/python -m training score --run-id "$RUN_ID" --date 2026-11-30 --signal-id 2513 --variant channel
~~~

`score` 输出 `0` 到 `1` 的模拟盈利概率。`channel` 使用包含群单原文特征的模型，需要选中含此模型的批次。历史列表的「独立测试」分用于评估回测表现，「参考」分由该批次训练好的模型回看其他可打分的单，可能来自训练集或校准集。

## 查询某日的历史回放

页面「详情」可查看时间线。也可以用 API 查询指定日期及批次的记录。

~~~sh
curl --fail-with-body --get "$GP_API_URL/api/gp-data" \
  --data-urlencode 'date=2026-11-01' \
  --data-urlencode "backtest_run_id=$RUN_ID"
~~~

## 给既有批次补写确认的止损

~~~sh
curl --fail-with-body --request PUT "$GP_API_URL/api/ml/runs/$RUN_ID/stops" \
  --header "Authorization: Bearer $TRAINING_API_TOKEN"
~~~

这条命令利用已保存的回放事件更新 `is_fail`，适合升级后一次性补写旧批次。重复补写同一批次时，已经标记的记录不计入新增数。
