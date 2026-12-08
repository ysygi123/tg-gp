const byId = (id) => document.getElementById(id);
const number = new Intl.NumberFormat("zh-CN");
const score = new Intl.NumberFormat("zh-CN", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  useGrouping: false,
});
const probability = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 2 });
const signedAmount = new Intl.NumberFormat("zh-CN", { signDisplay: "exceptZero", maximumFractionDigits: 2 });
const runTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short", hour12: false,
});
const signalTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hour12: false,
});
const modelNames = { klines: "K 线版", positioning: "K 线＋大户版", channel: "群单特征版" };
const replayStates = {
  settled: "已结算", no_fill: "未成交", repeat_within_hour: "60 分钟内重复信号",
  ambiguous_bar: "触价顺序不明", invalid_market: "无可用合约",
  market_gap: "行情缺失", market_unavailable: "行情待补", pending: "观察未结束",
  invalid_signal: "信号无效", contract_adjustment: "合约调整待核对", opposing_signal: "反向策略出现，未开仓",
};
const splitNames = { train: "训练集", validation: "校准集", test: "独立测试集", purged: "跨阶段剔除" };
const exitNames = { tp1: "第一档止盈", tp2: "第二档止盈", tp3: "第三档止盈", stop: "止损",
  breakeven: "剩余仓位保本退出", expiry: "持仓到期" };
const strategyNames = { trend: "趋势", range: "震荡" };
const messageFormatNames = { legacy_volatility: "波动等级与文字描述", atr_volume: "ATR 与成交量比",
  december_position: "含大户人均仓位", basic: "基础字段" };
const filter = byId("filter");
const singleDay = byId("date");
const startDate = byId("start-date");
const endDate = byId("end-date");
const pageSize = byId("page-size");
const table = byId("signals-table");
const pagination = byId("pagination");
const tableStatus = byId("table-status");
const importDialog = byId("import-dialog");
const importForm = byId("import-form");
const exportFile = byId("export-file");
const submitImport = byId("submit-import");
const closeImport = byId("close-import");
const importMessage = byId("import-message");
const importResult = byId("import-result");

let activeQuery = { page_size: pageSize.valueAsNumber };
let activePage = 1;
let controller;
let backtests = [];
let selectedBacktest;

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function syncDateMode() {
  const range = filter.elements.mode.value === "range";
  byId("day-fields").hidden = range;
  byId("range-fields").hidden = !range;
  singleDay.disabled = range;
  startDate.disabled = !range;
  endDate.disabled = !range;
}

async function fetchJSON(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "请求失败，请稍后重试。");
  return data;
}

function percent(value) {
  return Number.isFinite(value) ? probability.format(value) : "—";
}

function setBacktestStatus(text, isError = false) {
  const status = byId("backtest-status");
  status.textContent = text;
  status.hidden = !text;
  status.classList.toggle("error", isError);
}

async function loadBacktests() {
  try {
    ({ items: backtests } = await fetchJSON("/api/backtests"));
    if (!backtests.length) {
      setBacktestStatus("暂无回测批次。训练完成后，结果会显示在这里。");
      return;
    }
    byId("backtest-run").replaceChildren(...backtests.map((run) => {
      const option = node("option", runTime.format(run.created_at * 1000) + " · " + run.id.slice(0, 8));
      option.value = run.id;
      return option;
    }));
    selectBacktest(backtests[0]);
    byId("backtest-actions").hidden = false;
    setBacktestStatus("");
  } catch (error) {
    setBacktestStatus("回测结果读取失败。刷新页面可重试。", true);
  }
}

function selectBacktest(run) {
  selectedBacktest = run;
  const { settings, report } = run;
  const modelEntries = Object.entries(modelNames).filter(([key]) => report.variants?.[key]);
  const paired = modelEntries.length > 1 && modelEntries.every(([key]) => report.variants[key].matched_test);
  const rows = [];
  let samples = 0;
  for (const [key, name] of modelEntries) {
    const metrics = report.variants[key][paired ? "matched_test" : "test"];
    if (!samples) {
      samples = metrics.samples;
      rows.push(backtestMetricRow("全部跟单", metrics.all_follow));
    }
    rows.push(
      backtestMetricRow(name + " · 只做高分单", metrics.high_scores_only),
      backtestMetricRow(name + " · 按分数调仓", metrics.score_sizing),
    );
  }
  const byStrategy = report.variants?.channel?.by_strategy;
  for (const [key, name] of Object.entries(strategyNames)) {
    const stats = byStrategy?.[key];
    if (stats) rows.push(backtestMetricRow(name + " · 全部跟单", stats.all_follow),
      backtestMetricRow(name + " · 只做群单特征高分单", stats.high_scores_only));
  }
  byId("backtest-rows").replaceChildren(...rows);
  const testStart = (report.test_start || "").slice(0, 10);
  byId("backtest-period").textContent = [
    testStart ? "测试期 " + testStart + " 至 " + settings.end_date : "",
    (paired ? "共同测试样本 " : "测试样本 ") + number.format(samples) + " 笔",
    "本批次回放 " + number.format(report.signal_count) + " 笔",
  ].filter(Boolean).join(" · ");
  byId("backtest-coverage").textContent = [
    "胜率按已结算单的扣成本后净收益为正计算",
    modelEntries.map(([key, name]) => {
      const reference = report.reference_score_counts?.[key];
      return name + "测试评分 " + number.format(report.variants[key].test.samples) + " 笔"
        + (reference ? "、历史参考分 " + number.format(reference) + " 笔" : "");
    }).join(" / "),
    settings.entry_minutes ? "入场有效期 " + settings.entry_minutes + " 分钟，"
      + (settings.hold_minutes ? "持仓上限 " + settings.hold_minutes + " 分钟" : "持仓按止盈或止损结束") : "",
    "名义仓位 " + number.format(settings.high_notional_u) + " / " + number.format(settings.low_notional_u) + " U",
    "单边手续费 " + settings.fee_bps + " bps，滑点 " + settings.slippage_bps + " bps",
    "60 分钟内重复信号 " + number.format(report.replay_status_counts?.repeat_within_hour || 0) + " 笔",
  ].filter(Boolean).join(" · ");
  byId("view-test-signals").disabled = !testStart || !settings.end_date;
  byId("backtest-score-header").hidden = false;
  byId("backtest-report").hidden = false;
}

function backtestMetricRow(label, stats) {
  const row = node("tr");
  const name = node("th", label);
  name.scope = "row";
  const pnlClass = stats.net_pnl_u > 0 ? "numeric long" : stats.net_pnl_u < 0 ? "numeric short" : "numeric";
  row.append(name, node("td", number.format(stats.trades), "numeric"),
    node("td", percent(stats.win_rate), "numeric"),
    node("td", signedAmount.format(stats.net_pnl_u) + " U", pnlClass),
    node("td", score.format(stats.realized_max_drawdown_u) + " U", "numeric"));
  return row;
}

async function load(page = 1) {
  controller?.abort();
  const request = new AbortController();
  controller = request;
  const params = new URLSearchParams({ ...activeQuery, page });
  if (selectedBacktest) params.set("backtest_run_id", selectedBacktest.id);
  table.setAttribute("aria-busy", "true");
  byId("previous").disabled = true;
  byId("next").disabled = true;
  if (table.hidden) setTableStatus("正在读取策略记录…");

  try {
    const data = await fetchJSON("/api/gp-data?" + params, { signal: request.signal });
    if (request.signal.aborted) return;
    singleDay.value ||= data.today;
    startDate.value ||= data.today;
    endDate.value ||= data.today;
    activePage = data.page;
    renderPage(data);
  } catch (error) {
    if (request.signal.aborted) return;
    table.hidden = true;
    pagination.hidden = true;
    for (const id of ["metric-total", "metric-profit", "metric-stop"]) byId(id).textContent = "—";
    byId("active-period").textContent = "";
    setTableStatus(error.message, true);
  } finally {
    if (!request.signal.aborted) table.setAttribute("aria-busy", "false");
  }
}

function setTableStatus(message, error = false) {
  tableStatus.hidden = !message;
  tableStatus.textContent = message;
  tableStatus.classList.toggle("error", error);
}

function renderPage(data) {
  byId("metric-total").textContent = number.format(data.total);
  byId("metric-profit").textContent = number.format(data.take_profit);
  byId("metric-stop-label").textContent = data.backtest_stop_loss == null ? "已记录止损" : "本批次回测止损";
  byId("metric-stop").textContent = number.format(data.backtest_stop_loss ?? data.stop_loss);
  byId("active-period").textContent = data.start_date === data.end_date
    ? data.start_date
    : data.start_date + " 至 " + data.end_date;

  const rows = document.createDocumentFragment();
  for (const item of data.items) rows.append(renderRow(item));
  byId("rows").replaceChildren(rows);
  table.hidden = data.total === 0;
  setTableStatus(data.total ? "" : "此日期内暂无策略记录。");
  pagination.hidden = data.total === 0;
  if (!data.total) return;

  const lastPage = Math.ceil(data.total / data.page_size);
  const first = (data.page - 1) * data.page_size + 1;
  const last = first + data.items.length - 1;
  byId("page-count").textContent = number.format(first) + "–" + number.format(last) + " / " + number.format(data.total) + " 条";
  byId("page-number").textContent = data.page + " / " + lastPage;
  byId("previous").disabled = data.page === 1;
  byId("next").disabled = data.page === lastPage;
}

function messageText(raw) {
  const text = raw?.text ?? raw;
  if (typeof text === "string") return text;
  if (Array.isArray(text)) return text.map((part) => typeof part === "string" ? part : part?.text || "").join("");
  if (raw == null) return "";
  return JSON.stringify(raw, null, 2);
}

function price(value) {
  if (value == null) return "—";
  return String(value).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
}

function labeledCell(label, value, className = "numeric") {
  const cell = node("td", "", className);
  const caption = node("span", label, "cell-label");
  caption.setAttribute("aria-hidden", "true");
  cell.append(caption, document.createTextNode(value));
  return cell;
}

function renderRow(item) {
  const row = node("tr");
  row.setAttribute("role", "row");
  const time = (item.datetime || "").split(/[T ]/)[1];
  const timestamp = node("td", item.date, "timestamp");
  if (time) timestamp.append(node("span", time, "clock"));
  const symbol = node("td", item.gp_name || "—", "symbol");
  const [firstLine] = messageText(item.messages).split("\n", 1);
  if (firstLine.includes("做多")) symbol.append(node("div", "做多", "direction long"));
  if (firstLine.includes("做空")) symbol.append(node("div", "做空", "direction short"));
  row.append(timestamp, symbol, labeledCell("入场", price(item.rc)), labeledCell("止损", price(item.zs)));

  for (let index = 1; index <= 3; index++) {
    const value = price(item["tp" + index]);
    const hit = item["is_tp" + index] === 1;
    const cell = labeledCell("TP" + index, value === "0" && !hit ? "—" : value);
    if (hit) {
      cell.classList.add("hit");
      const icon = node("span", "✓", "hit-icon");
      icon.setAttribute("aria-hidden", "true");
      cell.append(icon, node("span", " 已触达", "sr-only"));
    }
    row.append(cell);
  }

  row.append(
    labeledCell("序列评分", score.format(item.xuliezhuangtai_score)),
    labeledCell("技术评分", score.format(item.jishupingji_score)),
    labeledCell("录入 AI 分", item.ai_score),
  );
  if (selectedBacktest) row.append(backtestScoreCell(item.backtest));

  const result = labeledCell("结果", "", "result-cell");
  const chips = node("div", "", "chips");
  if (item.is_tp1 || item.is_tp2 || item.is_tp3) chips.append(node("span", "群报止盈", "chip profit"));
  const hitTarget = item.backtest?.exits?.some((exit) => exit.event?.startsWith("tp"));
  const hitBreakeven = item.backtest?.exits?.some((exit) => exit.event === "breakeven");
  if (item.backtest?.stop_hit === true) {
    chips.append(node("span", hitTarget ? "回测止盈后止损" : "回测止损", "chip loss"));
  } else if (hitBreakeven) {
    chips.append(node("span", "止盈后保本退出", "chip profit"));
  } else if (item.is_fail === 1 && !item.backtest) chips.append(node("span", "已记录止损", "chip loss"));
  if (item.backtest?.status === "settled" && hitTarget && !item.backtest.stop_hit && !hitBreakeven) {
    chips.append(node("span", "回测触达止盈", "chip profit"));
  }
  if (item.backtest && item.backtest.status !== "settled") {
    chips.append(node("span", replayStates[item.backtest.status] || item.backtest.status, "chip"));
  }
  if (item.is_cancle === 1) chips.append(node("span", "已取消", "chip cancel"));
  if (!chips.hasChildNodes()) chips.append(node("span", "—", "chip"));
  result.append(chips);

  const detail = node("td", "", "detail-cell");
  const button = node("button", "详情", "detail-link");
  button.type = "button";
  button.setAttribute("aria-label", "查看 " + item.gp_name + " 策略详情");
  button.addEventListener("click", () => showDetails(item));
  detail.append(button);
  row.append(result, detail);
  for (const cell of row.cells) cell.setAttribute("role", "cell");
  return row;
}

function backtestScoreCell(backtest) {
  const cell = labeledCell("模型净赚概率", "", "numeric backtest-score-cell");
  for (const [key, name] of Object.entries(modelNames)) {
    const test = backtest?.scores?.[key];
    const reference = backtest?.reference_scores?.[key];
    if (Number.isFinite(test)) cell.append(node("span", name + " " + percent(test), "model-score"));
    else if (Number.isFinite(reference)) {
      cell.append(node("span", name + " " + percent(reference) + "（参考）", "model-score muted-score"));
    }
  }
  if (!cell.querySelector(".model-score")) {
    const reason = !backtest ? "未纳入批次" : backtest.status === "invalid_market" ? "无可用合约" : "缺少评分特征";
    cell.append(node("span", reason, "muted-score"));
  }
  return cell;
}

function formatTime(timestamp) {
  return Number.isFinite(timestamp) && timestamp > 0 ? signalTime.format(timestamp) : "—";
}

function showDetails(item) {
  byId("detail-name").textContent = item.gp_name || "策略详情";
  byId("detail-meta").textContent = [
    item.datetime || item.date,
    "消息 ID " + item.messsage_id,
    "记录 ID " + item.id,
  ].join("  ·  ");
  const backtest = byId("detail-backtest");
  backtest.replaceChildren();
  backtest.hidden = !item.backtest;
  if (item.backtest) {
    const result = item.backtest;
    const stats = node("dl", "", "backtest-detail-grid");
    const entries = [
      ["回放状态", replayStates[result.status] || result.status],
      ["回测止损", result.stop_hit === true ? "已触发" : result.stop_hit === false ? "未触发" : "—"],
      ["样本阶段", splitNames[result.split] || "—"],
      ["模拟净收益率", percent(result.net_return)],
    ];
    if (messageFormatNames[result.channel_format]) entries.unshift(["消息格式", messageFormatNames[result.channel_format]]);
    if (strategyNames[result.strategy_type]) entries.unshift(["策略类型", strategyNames[result.strategy_type]]);
    for (const [key, name] of Object.entries(modelNames)) {
      const test = result.scores?.[key];
      const reference = result.reference_scores?.[key];
      if (Number.isFinite(test)) entries.push([name + "测试净赚概率", percent(test)]);
      else if (Number.isFinite(reference)) entries.push([name + "历史参考分", percent(reference)]);
    }
    if (result.original_signal_ms) entries.push(["原发单时间", formatTime(result.original_signal_ms)]);
    if (result.available_ms > result.original_signal_ms) {
      entries.push(["策略版本可用时间", formatTime(result.available_ms)]);
    }
    if (Array.isArray(result.exits) && result.available_ms > 0) {
      const replayStart = Math.ceil(result.available_ms / 60000) * 60000;
      entries.push(["1 分钟回放起点", formatTime(replayStart)]);
      const entryMinutes = selectedBacktest?.settings.entry_minutes;
      if (entryMinutes) entries.push(["入场有效期截止", formatTime(replayStart + entryMinutes * 60000)]);
      if (result.entry_ms != null) entries.push(["模拟入场", formatTime(result.entry_ms)]);
      if (result.status === "contract_adjustment") entries.push(["合约调整时间", formatTime(result.outcome_known_ms)]);
      for (const exit of result.exits) {
        entries.push([exitNames[exit.event] || exit.event,
          formatTime(exit.known_ms) + " · " + price(exit.price)]);
      }
    }
    if (result.first_signal_id != null) {
      entries.push(["同窗口首单 ID", result.first_signal_id]);
      if (result.direction_conflict) entries.push(["方向", "与首单相反"]);
    }
    for (const [label, value] of entries) stats.append(node("dt", label), node("dd", value));
    backtest.append(node("h3", "回测详情"), stats);
  }
  byId("detail-text").textContent = messageText(item.messages) || "暂无消息内容。";
  byId("detail-dialog").showModal();
}

byId("backtest-run").addEventListener("change", (event) => {
  const run = backtests.find((item) => item.id === event.target.value);
  if (run) {
    selectBacktest(run);
    load(activePage);
  }
});
byId("view-test-signals").addEventListener("click", () => {
  if (!pageSize.reportValidity() || !selectedBacktest) return;
  filter.elements.mode.value = "range";
  syncDateMode();
  startDate.value = selectedBacktest.report.test_start.slice(0, 10);
  endDate.value = selectedBacktest.settings.end_date;
  activeQuery = { start_date: startDate.value, end_date: endDate.value, page_size: pageSize.valueAsNumber };
  load();
  filter.scrollIntoView({ block: "start" });
});

filter.addEventListener("change", (event) => {
  if (event.target.name === "mode") syncDateMode();
});
filter.addEventListener("submit", (event) => {
  event.preventDefault();
  const dates = filter.elements.mode.value === "range"
    ? { start_date: startDate.value, end_date: endDate.value }
    : { date: singleDay.value };
  activeQuery = { ...dates, page_size: pageSize.valueAsNumber };
  load();
});
byId("today").addEventListener("click", () => {
  if (!pageSize.reportValidity()) return;
  filter.elements.mode.value = "day";
  syncDateMode();
  singleDay.value = "";
  activeQuery = { page_size: pageSize.valueAsNumber };
  load();
});
function changePage(step) {
  load(activePage + step);
  if (table.getBoundingClientRect().top < 0) filter.scrollIntoView({ block: "start" });
}
byId("previous").addEventListener("click", () => changePage(-1));
byId("next").addEventListener("click", () => changePage(1));

byId("open-import").addEventListener("click", () => {
  importForm.reset();
  importMessage.hidden = true;
  importResult.hidden = true;
  importDialog.showModal();
});
closeImport.addEventListener("click", () => importDialog.close());
importDialog.addEventListener("cancel", (event) => {
  if (submitImport.disabled) event.preventDefault();
});

function showImportMessage(message, error = false) {
  importMessage.textContent = message;
  importMessage.classList.toggle("error", error);
  importMessage.hidden = false;
}

importForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = exportFile.files[0];
  if (!file) return;
  if (file.size > 64 * 1024 * 1024) {
    importResult.hidden = true;
    showImportMessage("JSON 文件不能超过 64 MiB。", true);
    return;
  }
  submitImport.disabled = closeImport.disabled = exportFile.disabled = true;
  importResult.hidden = true;
  showImportMessage("正在导入 " + file.name + "…");
  try {
    const data = await fetchJSON("/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: file,
    });
    showImportMessage(data.replies_unmatched
      ? "导入完成。有些回复的原始策略尚未入库，补齐原始策略后可重新导入。"
      : "导入完成。");
    const stats = [
      ["新增策略", data.inserted], ["更新策略", data.updated],
      ["策略未变", data.unchanged], ["更新结果", data.outcomes_updated],
      ["已匹配回复", data.replies_matched], ["未匹配回复", data.replies_unmatched],
      ["跳过消息", data.skipped],
    ];
    importResult.replaceChildren(...stats.map(([label, value]) => {
      const tile = node("div");
      tile.append(node("dt", label), node("dd", number.format(value)));
      return tile;
    }));
    importResult.hidden = false;
    load();
  } catch (error) {
    showImportMessage(error.message, true);
  } finally {
    submitImport.disabled = closeImport.disabled = exportFile.disabled = false;
  }
});

loadBacktests().then(() => load());
