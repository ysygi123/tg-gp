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
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hour12: false,
});
const signalTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hour12: false,
});
const modelNames = { klines: "K 线版", positioning: "K 线＋大户版", channel: "群单特征版", grouped: "分组版" };
const winRateModels = ["klines", "positioning", "channel"];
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
mountSignalResults(byId("list-results"));
mountSignalResults(byId("history-results"), "history-");
const filter = byId("filter");
const statsFilter = byId("stats-filter");
const statsBoard = byId("stats-board");
const winRateFilter = byId("win-rate-filter");
const winRateBoard = byId("win-rate-board");
const winRateContent = byId("win-rate-content");
const winRateStatus = byId("win-rate-status");
const listStats = byId("symbol-stats");
const signalSummary = byId("signal-summary");
const summaryContent = byId("signal-summary-content");
const summaryStatus = byId("signal-summary-status");
const boardStats = byId("board-symbol-stats");
const statsStatus = byId("stats-status");
const pageSize = byId("page-size");
const table = byId("signals-table");
const pagination = byId("pagination");
const tableStatus = byId("table-status");
const historyDialog = byId("history-dialog");
const historyBody = byId("history-body");
const historyDirectionStats = byId("history-direction-stats");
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
let activeStatsQuery = { all_dates: "1" };
let statsController;
let activeWinRateQuery = {};
let winRateController;
let listStatsSort = {};
let boardStatsSort = {};
let historySymbol;
let historyPage;
let historyController;
let backtests = [];
let selectedBacktest;

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function mountSignalResults(container, prefix = "") {
  const content = byId("signal-results").content.cloneNode(true);
  for (const element of content.querySelectorAll("[id]")) element.id = prefix + element.id;
  container.append(content);
}

function mountScopeFields(form, mode, { prefix = "", includeSymbol = true } = {}) {
  const fields = byId("scope-fields").content.cloneNode(true);
  if (!includeSymbol) fields.querySelector(".symbol-field").remove();
  for (const field of fields.querySelectorAll("[id]")) field.id = prefix + field.id;
  for (const label of fields.querySelectorAll("label[for]")) label.htmlFor = prefix + label.htmlFor;
  form.prepend(fields);
  form.elements.mode.value = mode;
  syncDateMode(form);
  form.addEventListener("change", (event) => {
    if (event.target.name === "mode") syncDateMode(form);
  });
}

function syncDateMode(form) {
  const { mode, date, start_date, end_date } = form.elements;
  const day = mode.value === "day";
  const range = mode.value === "range";
  form.querySelector(".day-fields").hidden = !day;
  form.querySelector(".range-fields").hidden = !range;
  date.disabled = !day;
  start_date.disabled = !range;
  end_date.disabled = !range;
}

function scopeQuery(form) {
  const { mode, symbol, date, start_date, end_date } = form.elements;
  const query = {};
  if (mode.value === "all") query.all_dates = "1";
  else if (mode.value === "range") {
    query.start_date = start_date.value;
    query.end_date = end_date.value;
  } else if (date.value) query.date = date.value;
  if (symbol?.value.trim()) query.symbol = symbol.value.trim();
  return query;
}

function fillFilterDates(form, today) {
  for (const field of ["date", "start_date", "end_date"]) form.elements[field].value ||= today;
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
      const replay = run.settings?.replay;
      const version = run.settings?.implementation_version;
      const variants = replay?.variants ?? Object.keys(modelNames).filter((key) => run.report.variants?.[key]);
      const option = node("option", [
        runTime.format(run.created_at * 1000), replay ? "补回放" : "训练", run.id.slice(0, 8),
        version ? "v" + version : "", variants.map((key) => modelNames[key]).filter(Boolean).join("、"),
      ].filter(Boolean).join(" · "));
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
    const variant = report.variants[key];
    const metrics = variant[paired ? "matched_test" : "test"];
    if (!rows.length) {
      samples = metrics.samples;
      rows.push(backtestMetricRow("全部跟单", metrics.all_follow));
    }
    if (metrics.above_60) rows.push(backtestMetricRow(name + " · 超过 60%", metrics.above_60));
    const filter = variant.high_only_cutoffs && !Object.keys(variant.high_only_cutoffs).length
      ? " · 校准未通过" : " · 只做高分单";
    rows.push(
      backtestMetricRow(name + filter, metrics.high_scores_only),
      backtestMetricRow(name + " · 按分数调仓", metrics.score_sizing),
    );
  }
  const strategyModels = modelEntries.filter(([key]) => key === "channel" || key === "grouped");
  for (const [key, name] of Object.entries(strategyNames)) {
    let baselineShown = false;
    for (const [model, label] of strategyModels.length ? strategyModels : modelEntries) {
      const variant = report.variants[model];
      const stats = variant.by_strategy?.[key];
      if (!stats) continue;
      if (!baselineShown) rows.push(backtestMetricRow(name + " · 全部跟单", stats.all_follow));
      baselineShown = true;
      rows.push(backtestMetricRow(name + " · " + label + " · " + strategyFilterLabel(variant, key), stats.high_scores_only));
    }
  }
  byId("backtest-rows").replaceChildren(...rows);
  const testStart = (report.test_start || "").slice(0, 10);
  const replay = settings.replay;
  byId("backtest-period").textContent = [
    "创建于 " + runTime.format(run.created_at * 1000) + "（北京时间）",
    testStart ? (replay ? "沿用训练测试期 " : "测试期 ") + testStart + " 至 " + settings.end_date : "",
    (paired ? "共同测试样本 " : "测试样本 ") + number.format(samples) + " 笔",
    "批次共 " + number.format(report.signal_count) + " 笔",
    replay && report.replay ? "新增回放 " + number.format(report.replay.signal_count) + " 笔"
      + " · 来源 " + replay.base_run_id.slice(0, 8) + " · " + formatScope(replay) : "",
  ].filter(Boolean).join(" · ");
  byId("backtest-coverage").textContent = [
    "胜率按已结算单的扣成本后净收益为正计算",
    modelEntries.some(([key]) => report.variants[key].test.above_60)
      ? "“超过 60%”使用固定门槛，“只做高分单”使用各策略的校准门槛" : "",
    modelEntries.map(([key, name]) => {
      const reference = report.reference_score_counts?.[key];
      return name + "测试评分 " + number.format(report.variants[key].test.samples) + " 笔"
        + (reference ? "、参考分 " + number.format(reference) + " 笔" : "")
        + (replay?.variants && !replay.variants.includes(key) ? "（本次未选）"
          : replay ? "（本次新增 " + number.format(report.replay?.reference_score_counts?.[key] ?? 0) + " 笔）" : "");
    }).join(" / "),
    settings.entry_minutes ? "入场有效期 " + settings.entry_minutes + " 分钟，"
      + (settings.hold_minutes ? "持仓上限 " + settings.hold_minutes + " 分钟" : "持仓按止盈或止损结束") : "",
    "名义仓位 " + number.format(settings.high_notional_u) + " / " + number.format(settings.low_notional_u) + " U",
    "单边手续费 " + settings.fee_bps + " bps，滑点 " + settings.slippage_bps + " bps",
    "60 分钟内重复信号 " + number.format(report.replay_status_counts?.repeat_within_hour || 0) + " 笔",
  ].filter(Boolean).join(" · ");
  byId("view-test-signals").disabled = !testStart || !settings.end_date;
  byId("backtest-report").hidden = false;
}

function strategyFilterLabel(variant, kind) {
  const cutoffs = variant.high_only_cutoffs;
  if (!cutoffs || Number.isFinite(cutoffs[kind])) return "只做高分单";
  const validation = variant.high_only_validation?.[kind];
  if (!validation) return "未启用高分筛选";
  if (!validation.enough_samples_cutoffs) return "校准样本或覆盖率不足";
  if (!validation.profitable_cutoffs) return "高分单未在两段校准期都盈利";
  if (!validation.qualified_cutoffs) return "高分单止损率未达标";
  return "未进入高分组合";
}

function backtestMetricRow(label, stats) {
  const row = node("tr");
  const name = node("th", label);
  name.scope = "row";
  const pnlClass = stats.net_pnl_u > 0 ? "numeric long" : stats.net_pnl_u < 0 ? "numeric short" : "numeric";
  row.append(name, node("td", number.format(stats.trades), "numeric"),
    node("td", percent(stats.win_rate), "numeric"),
    node("td", percent(stats.stop_rate), "numeric"),
    node("td", signedAmount.format(stats.net_pnl_u) + " U", pnlClass),
    node("td", score.format(stats.realized_max_drawdown_u) + " U", "numeric"));
  return row;
}

async function load(page = 1) {
  controller?.abort();
  const request = new AbortController();
  controller = request;
  const params = new URLSearchParams({ ...activeQuery, ...listStatsSort, page, summary: "1" });
  if (selectedBacktest) params.set("backtest_run_id", selectedBacktest.id);
  table.setAttribute("aria-busy", "true");
  listStats.setAttribute("aria-busy", "true");
  signalSummary.setAttribute("aria-busy", "true");
  byId("previous").disabled = true;
  byId("next").disabled = true;
  if (table.hidden) setTableStatus(tableStatus, "正在读取策略记录…");
  if (summaryContent.hidden) setTableStatus(summaryStatus, "正在读取策略统计…");

  try {
    const data = await fetchJSON("/api/gp-data?" + params, { signal: request.signal });
    if (request.signal.aborted) return;
    fillFilterDates(filter, data.today);
    activePage = data.page;
    renderPage(data);
  } catch (error) {
    if (request.signal.aborted) return;
    table.hidden = true;
    pagination.hidden = true;
    listStats.hidden = true;
    summaryContent.hidden = true;
    byId("signal-summary-period").textContent = "";
    setTableStatus(summaryStatus, error.message, true);
    for (const id of ["metric-total", "metric-profit", "metric-stop"]) byId(id).textContent = "—";
    byId("active-period").textContent = "";
    setTableStatus(tableStatus, error.message, true);
  } finally {
    if (!request.signal.aborted) {
      table.setAttribute("aria-busy", "false");
      listStats.setAttribute("aria-busy", "false");
      signalSummary.setAttribute("aria-busy", "false");
    }
  }
}

function setTableStatus(status, message, error = false) {
  status.hidden = !message;
  status.textContent = message;
  status.classList.toggle("error", error);
}

function formatScope(data) {
  const period = data.all_dates ? "全部日期" : data.start_date === data.end_date
    ? data.start_date
    : data.start_date + " 至 " + data.end_date;
  return data.symbol ? data.symbol + " · " + period : period;
}

async function loadStatistics() {
  statsController?.abort();
  const request = new AbortController();
  statsController = request;
  const period = byId("stats-period");
  boardStats.setAttribute("aria-busy", "true");
  if (boardStats.hidden) setTableStatus(statsStatus, "正在读取标的统计…");

  try {
    const params = new URLSearchParams({ ...activeStatsQuery, ...boardStatsSort });
    const data = await fetchJSON("/api/gp-data/symbol-stats?" + params, { signal: request.signal });
    if (request.signal.aborted) return;
    fillFilterDates(statsFilter, data.today);
    period.textContent = formatScope(data) + " · " + number.format(data.items.length) + " 个标的";
    renderSymbolStats(boardStats, data.items, boardStatsSort);
    setTableStatus(statsStatus, data.items.length ? "" : "当前查询暂无标的统计。");
  } catch (error) {
    if (request.signal.aborted) return;
    boardStats.hidden = true;
    period.textContent = "";
    setTableStatus(statsStatus, error.message, true);
  } finally {
    if (!request.signal.aborted) boardStats.setAttribute("aria-busy", "false");
  }
}

async function loadWinRateStats() {
  winRateController?.abort();
  const request = new AbortController();
  winRateController = request;
  const period = byId("win-rate-period");
  const params = new URLSearchParams(activeWinRateQuery);
  if (selectedBacktest) params.set("backtest_run_id", selectedBacktest.id);
  winRateContent.hidden = true;
  period.textContent = "";
  setTableStatus(winRateStatus, "正在读取胜率统计…");

  try {
    const data = await fetchJSON("/api/gp-data/win-rate-stats?" + params, { signal: request.signal });
    if (request.signal.aborted) return;
    fillFilterDates(winRateFilter, data.today);
    const total = data.overall.all.total;
    period.textContent = formatScope(data) + " · " + number.format(total) + " 笔策略";
    setTableStatus(winRateStatus, total ? "" : "当前查询暂无策略记录。");
    if (total) renderWinRateStats(data);
  } catch (error) {
    if (!request.signal.aborted) setTableStatus(winRateStatus, error.message, true);
  }
}

function renderWinRateStats(data) {
  byId("win-rate-note").textContent = "按标的全部日期的历史 TP1 胜率分档，触达 TP1 即为命中。各档区间包含下限，最后一档也包含 100%。"
    + " 各档止盈率按设置该档的未取消策略计算，止损率按未取消策略计算，取消率按全部策略计算。";
  const run = backtests.find((item) => item.id === data.backtest_run_id);
  const batch = run ? runTime.format(run.created_at * 1000) + " · " + run.id.slice(0, 8) : data.backtest_run_id?.slice(0, 8);
  const missing = run?.report?.variants ? winRateModels.filter((key) => !run.report.variants[key]) : [];
  const eligible = "采用 K 线版、K 线＋大户版和群单特征版，优先取测试分，其余取参考分。分组版不参与筛选。";
  const hint = missing.length
    ? " 本批次缺少" + missing.map((key) => modelNames[key]).join("、") + "，请在列表看板选择包含这三版的批次。"
    : data.missing_scores ? " 缺少三版完整分数 " + number.format(data.missing_scores) + " 笔。" : "";
  byId("win-rate-model-note").textContent = batch
    ? "回测批次 " + batch + "。" + eligible + hint
    : "暂无回测批次可提供模型分。";
  byId("win-rate-qualified").querySelector(".report-table-wrap").hidden = missing.length > 0;

  for (const kind of ["all", "qualified"]) {
    const section = byId("win-rate-" + kind);
    const rows = data.bands.map((band, index) => {
      const label = node("span", index * 20 + "–" + (index + 1) * 20 + "%", "rate-badge");
      label.dataset.band = index;
      return signalGroupRow(label, band[kind]);
    });
    if (data.no_history[kind].total) rows.push(signalGroupRow("无历史 TP1 样本", data.no_history[kind]));
    section.querySelector("tbody").replaceChildren(...rows);
    section.querySelector("tfoot").replaceChildren(signalGroupRow("合计", data.overall[kind]));
  }
  winRateContent.hidden = false;
}

function renderPage(data) {
  byId("metric-total").textContent = number.format(data.total);
  byId("metric-profit").textContent = number.format(data.take_profit);
  const showReplayStops = !data.unbacktested && data.backtest_stop_loss != null;
  byId("metric-stop-label").textContent = showReplayStops ? "本批次回测止损" : "已记录止损";
  byId("metric-stop").textContent = number.format(showReplayStops ? data.backtest_stop_loss : data.stop_loss);
  const scope = formatScope(data) + (data.unbacktested ? " · 仅未回测" : "");
  byId("active-period").textContent = scope;
  byId("signal-summary-period").textContent = scope;
  renderSignalSummary(data.summary);
  renderSymbolStats(listStats, data.symbol_stats ?? [], listStatsSort);
  renderSignalResults(data);
}

function signalGroupRow(label, item) {
  const row = node("tr");
  const name = node("th");
  name.scope = "row";
  name.append(label);
  row.append(name, node("td", number.format(item.total), "numeric"),
    ...outcomeRateCells(item), rateCell(item.cancel_count, item.total));
  return row;
}

function renderSignalSummary(summary) {
  const { overall, by_direction: sides, by_strategy: kinds, by_strategy_direction: combined } = summary;
  const groups = {
    overall: [["全部", overall]],
    direction: [["多单", sides.long], ["空单", sides.short]],
    strategy: [["震荡策略", kinds.range], ["趋势策略", kinds.trend]],
    combined: [
      ["震荡多单", combined.range.long], ["震荡空单", combined.range.short],
      ["趋势多单", combined.trend.long], ["趋势空单", combined.trend.short],
    ],
  };
  for (const [group, entries] of Object.entries(groups)) {
    const rows = entries.map(([label, item]) => signalGroupRow(label, item));
    byId("signal-summary-" + group).replaceChildren(...rows);
  }
  const unknownDirection = overall.total - sides.long.total - sides.short.total;
  const unknownStrategy = overall.total - kinds.range.total - kinds.trend.total;
  const notes = [];
  if (unknownDirection) notes.push("方向未识别 " + number.format(unknownDirection) + " 笔");
  if (unknownStrategy) notes.push("策略类型未识别 " + number.format(unknownStrategy) + " 笔");
  const unknown = byId("signal-summary-unknown");
  unknown.hidden = notes.length === 0;
  unknown.textContent = notes.join(" · ");
  setTableStatus(summaryStatus, "");
  summaryContent.hidden = false;
}

function renderSignalResults(data, prefix = "") {
  const showBacktest = Boolean(data.backtest_run_id) && !data.unbacktested;
  const showSymbolHistoryLink = prefix === "";
  byId(prefix + "backtest-score-header").hidden = !showBacktest;
  const rows = document.createDocumentFragment();
  for (const item of data.items) rows.append(renderRow(item, showBacktest, showSymbolHistoryLink));
  byId(prefix + "rows").replaceChildren(rows);
  byId(prefix + "signals-table").hidden = data.total === 0;
  const emptyMessage = data.unbacktested ? "当前查询范围内没有未回测的策略。" : "当前查询暂无策略记录。";
  setTableStatus(byId(prefix + "table-status"), data.total ? "" : emptyMessage);
  byId(prefix + "pagination").hidden = data.total === 0;
  if (!data.total) return;

  const lastPage = Math.ceil(data.total / data.page_size);
  const first = (data.page - 1) * data.page_size + 1;
  const last = first + data.items.length - 1;
  byId(prefix + "page-count").textContent = number.format(first) + "–" + number.format(last) + " / " + number.format(data.total) + " 条";
  byId(prefix + "page-number").textContent = data.page + " / " + lastPage;
  byId(prefix + "previous").disabled = data.page === 1;
  byId(prefix + "next").disabled = data.page === lastPage;
}

function mountSymbolStats(container, onSort) {
  const content = byId("symbol-stats-table").content.cloneNode(true);
  const note = content.querySelector(".symbol-stats-note");
  note.id = container.id + "-note";
  content.querySelector("table").setAttribute("aria-describedby", note.id);
  const scrollRegion = content.querySelector(".symbol-stats-table");
  if (!onSort) {
    content.querySelector("th").textContent = "方向";
    scrollRegion.setAttribute("aria-label", "多空止盈与止损");
  }
  for (const button of content.querySelectorAll("[data-sort]")) {
    if (!onSort) {
      button.replaceWith(button.textContent);
      continue;
    }
    button.addEventListener("click", () => {
      scrollRegion.scrollTop = 0;
      onSort(button.dataset.sort);
    });
  }
  container.append(content);
}

function nextStatsSort(current, field) {
  return {
    sort_by: field,
    sort_order: current.sort_by === field && current.sort_order === "desc" ? "asc" : "desc",
  };
}

function renderSymbolStats(container, stats, sort) {
  for (const button of container.querySelectorAll("[data-sort]")) {
    const header = button.closest("th");
    if (button.dataset.sort === sort.sort_by) {
      header.setAttribute("aria-sort", sort.sort_order === "asc" ? "ascending" : "descending");
    } else {
      header.removeAttribute("aria-sort");
    }
  }
  renderRateRows(container, stats, (item) => symbolHistoryButton(item.gp_name));
}

function symbolHistoryButton(symbol, label = symbol) {
  const button = node("button", label, "detail-link symbol-history-link");
  button.type = "button";
  button.setAttribute("aria-label", "查看 " + symbol + " 历史策略");
  button.addEventListener("click", () => showSymbolHistory(symbol));
  return button;
}

function renderRateRows(container, stats, label) {
  container.hidden = stats.length === 0;
  container.querySelector("tbody").replaceChildren(...stats.map((item) => {
    const row = node("tr");
    const name = node("th");
    name.scope = "row";
    name.append(label(item));
    row.append(name, ...outcomeRateCells(item));
    return row;
  }));
}

function outcomeRateCells(item) {
  return [
    rateCell(item.tp1_hits, item.tp1_count),
    rateCell(item.tp2_hits, item.tp2_count),
    rateCell(item.tp3_hits, item.tp3_count),
    rateCell(item.stop_loss_hits, item.signal_count),
  ];
}

function rateCell(hits, total) {
  const cell = node("td", total ? percent(hits / total) : "—", "numeric");
  if (total) cell.append(node("span", number.format(hits) + " / " + number.format(total), "rate-count"));
  return cell;
}

function historicalRatesCell(stats) {
  const cell = labeledCell("标的历史胜率 / 止损率", "", "historical-rates-cell");
  const rates = node("div", "", "historical-rates");
  for (const [label, hits, count] of [
    ["TP1", stats?.tp1_hits, stats?.tp1_count],
    ["TP2", stats?.tp2_hits, stats?.tp2_count],
    ["TP3", stats?.tp3_hits, stats?.tp3_count],
    ["止损", stats?.stop_loss_hits, stats?.signal_count],
  ]) {
    const rate = count ? hits / count : null;
    const badge = node("span", label + " " + percent(rate), "rate-badge");
    if (rate != null) {
      badge.dataset.band = String(Math.min(4, Math.floor(hits * 5 / count)));
      badge.title = label + " · " + number.format(hits) + " / " + number.format(count) + " 笔";
    } else {
      badge.title = label + "暂无统计样本";
    }
    rates.append(badge);
  }
  cell.append(rates);
  return cell;
}

function showSymbolHistory(symbol) {
  historySymbol = symbol;
  byId("history-title").textContent = symbol + " 历史策略";
  byId("history-signals-table").hidden = true;
  byId("history-pagination").hidden = true;
  historyDirectionStats.hidden = true;
  historyDialog.showModal();
  historyBody.scrollTop = 0;
  loadSymbolHistory();
}

async function loadSymbolHistory(page = 1) {
  historyController?.abort();
  const request = new AbortController();
  historyController = request;
  const params = new URLSearchParams({
    symbol: historySymbol, symbol_exact: "1", all_dates: "1", page, page_size: activeQuery.page_size,
  });
  if (selectedBacktest) params.set("backtest_run_id", selectedBacktest.id);
  const historyTable = byId("history-signals-table");
  const status = byId("history-table-status");
  historyTable.setAttribute("aria-busy", "true");
  byId("history-previous").disabled = true;
  byId("history-next").disabled = true;
  if (historyTable.hidden) setTableStatus(status, "正在读取历史策略…");

  try {
    const data = await fetchJSON("/api/gp-data?" + params, { signal: request.signal });
    if (request.signal.aborted) return;
    historyPage = data.page;
    renderSignalResults(data, "history-");
    const { long, short, unknown_count } = data.direction_stats;
    renderRateRows(historyDirectionStats, [
      { ...long, label: "多单", side: "long" },
      { ...short, label: "空单", side: "short" },
    ], (item) => node("span", item.label, item.side));
    const unknown = byId("history-unknown-direction");
    unknown.hidden = unknown_count === 0;
    unknown.textContent = "另有 " + number.format(unknown_count) + " 笔未取消策略的方向无法识别。";
  } catch (error) {
    if (request.signal.aborted) return;
    historyTable.hidden = true;
    byId("history-pagination").hidden = true;
    historyDirectionStats.hidden = true;
    setTableStatus(status, error.message, true);
  } finally {
    if (!request.signal.aborted) historyTable.setAttribute("aria-busy", "false");
  }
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

function formatPassCount(count) {
  return count ? count.passed + "/" + count.total : "—";
}

function renderRow(item, showBacktest, showSymbolHistoryLink) {
  const row = node("tr");
  row.setAttribute("role", "row");
  const time = (item.datetime || "").split(/[T ]/)[1];
  const timestamp = node("td", item.date, "timestamp");
  if (time) timestamp.append(node("span", time, "clock"));
  const symbol = node("td", item.gp_name || "—", "symbol");
  const strategy = strategyNames[item.strategy_type];
  const strategyLabel = node("span", strategy ? " · " + strategy + "策略" : " · —", "strategy-type");
  strategyLabel.title = strategy ? "策略类型" : "策略类型未识别";
  symbol.append(strategyLabel);
  const [firstLine] = messageText(item.messages).split("\n", 1);
  if (firstLine.includes("做多")) symbol.append(node("div", "做多", "direction long"));
  if (firstLine.includes("做空")) symbol.append(node("div", "做空", "direction short"));
  if (showSymbolHistoryLink && item.gp_name) symbol.append(symbolHistoryButton(item.gp_name, "历史策略"));
  row.append(timestamp, symbol, labeledCell("入场", price(item.rc)), labeledCell("止损", price(item.zs)));

  for (let index = 1; index <= 3; index++) {
    const value = price(item["tp" + index]);
    const hit = item["is_tp" + index] === 1;
    const cell = labeledCell("TP" + index, value === "0" && !hit ? "—" : value);
    if (hit) {
      cell.classList.add("hit");
      const icon = node("span", "✓", "hit-icon");
      icon.setAttribute("aria-hidden", "true");
      cell.title = "群报触达 TP" + index;
      cell.append(icon, node("span", " 群报已触达", "sr-only"));
    }
    row.append(cell);
  }

  row.append(
    labeledCell("序列评分", score.format(item.xuliezhuangtai_score)),
    labeledCell("技术评分", score.format(item.jishupingji_score)),
    labeledCell("规则通过", formatPassCount(item.channel_rule_pass)),
    labeledCell("模型通过", formatPassCount(item.channel_model_pass)),
  );
  if (showBacktest) row.append(backtestScoreCell(item.backtest));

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
  if (hitTarget && !item.backtest.stop_hit && !hitBreakeven) {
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
  row.append(result, historicalRatesCell(item.symbol_history_stats), detail);
  for (const cell of row.cells) cell.setAttribute("role", "cell");
  return row;
}

function backtestScoreCell(backtest) {
  const cell = labeledCell("成交后净赚概率", "", "numeric backtest-score-cell");
  for (const [key, name] of Object.entries(modelNames)) {
    const test = backtest?.scores?.[key];
    const reference = backtest?.reference_scores?.[key];
    if (Number.isFinite(test)) cell.append(node("span", name + " " + percent(test), "model-score"));
    else if (Number.isFinite(reference)) {
      const label = node("span", name + " " + percent(reference) + "（参考）", "model-score muted-score");
      label.title = "按该单模拟成交后估计净赚概率。此分数不计入独立测试。";
      cell.append(label);
    }
  }
  if (!cell.querySelector(".model-score")) {
    const reason = !backtest ? "未纳入所选批次" : backtest.status === "invalid_market" ? "币安无可用合约"
      : backtest.status === "invalid_signal" ? "策略数据无效" : "缺少行情特征";
    const label = node("span", reason, "muted-score");
    if (!backtest) label.title = "检查批次的日期范围。可通过补回放或训练把新导入的策略纳入新批次。";
    cell.append(label);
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
  byId("detail-pass-counts").replaceChildren(
    node("dt", "规则通过"), node("dd", formatPassCount(item.channel_rule_pass)),
    node("dt", "模型通过"), node("dd", formatPassCount(item.channel_model_pass)),
  );
  const backtest = byId("detail-backtest");
  backtest.replaceChildren();
  backtest.hidden = !item.backtest;
  if (item.backtest) {
    const result = item.backtest;
    const stats = node("dl", "", "detail-grid");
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
      if (Number.isFinite(test)) {
        const cutoffs = selectedBacktest?.report?.variants?.[key]?.high_only_cutoffs;
        const cutoff = cutoffs?.[result.strategy_type || "unknown"];
        const filter = Number.isFinite(cutoff) ? " · 高分门槛 " + percent(cutoff)
          : cutoffs ? " · 该策略未启用筛选" : "";
        entries.push([name + "测试净赚概率", percent(test) + filter]);
      } else if (Number.isFinite(reference)) entries.push([name + "成交后净赚概率（参考）", percent(reference)]);
    }
    const group = result.grouped_stats;
    if (group) {
      const bin = group.stop_distance_bin;
      const distance = bin >= 6 ? "至少 6%" : bin + "% 至不足 " + (bin + 1) + "%";
      entries.push(["分组依据", [strategyNames[group.strategy_type] || "未知类型", group.side === 1 ? "做多" : "做空",
        "止损距离 " + distance].join(" · ")]);
      entries.push(["同组估分样本", group.count
        ? number.format(group.count) + " 笔中 " + number.format(group.wins) + " 笔净赚，估分向 50% 平滑"
        : "暂无同组样本，按 50% 估计"]);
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
  byId("detail-body").scrollTop = 0;
}

function applyFilter() {
  activeQuery = { ...scopeQuery(filter), page_size: pageSize.valueAsNumber };
  if (filter.elements.unbacktested.checked) activeQuery.unbacktested = "1";
  load();
}

const backtestToggle = byId("toggle-backtest");
const backtestContent = byId("backtest-content");
backtestToggle.addEventListener("click", () => {
  const expanded = backtestContent.hidden;
  backtestContent.hidden = !expanded;
  backtestToggle.setAttribute("aria-expanded", String(expanded));
  backtestToggle.textContent = expanded ? "收起" : "展开";
});

byId("backtest-run").addEventListener("change", (event) => {
  const run = backtests.find((item) => item.id === event.target.value);
  if (run) {
    selectBacktest(run);
    load(activeQuery.unbacktested ? 1 : activePage);
  }
});
byId("view-test-signals").addEventListener("click", () => {
  if (!pageSize.reportValidity() || !selectedBacktest) return;
  filter.elements.mode.value = "range";
  filter.elements.unbacktested.checked = false;
  syncDateMode(filter);
  filter.elements.start_date.value = selectedBacktest.report.test_start.slice(0, 10);
  filter.elements.end_date.value = selectedBacktest.settings.end_date;
  applyFilter();
  filter.scrollIntoView({ block: "start" });
});

filter.addEventListener("submit", (event) => {
  event.preventDefault();
  applyFilter();
});
statsFilter.addEventListener("submit", (event) => {
  event.preventDefault();
  activeStatsQuery = scopeQuery(statsFilter);
  loadStatistics();
});
winRateFilter.addEventListener("submit", (event) => {
  event.preventDefault();
  activeWinRateQuery = scopeQuery(winRateFilter);
  loadWinRateStats();
});
byId("today").addEventListener("click", () => {
  if (!pageSize.reportValidity()) return;
  filter.elements.mode.value = "day";
  syncDateMode(filter);
  filter.elements.date.value = "";
  applyFilter();
});
function changePage(step) {
  load(activePage + step);
  if (table.getBoundingClientRect().top < 0) filter.scrollIntoView({ block: "start" });
}
byId("previous").addEventListener("click", () => changePage(-1));
byId("next").addEventListener("click", () => changePage(1));
for (const [id, step] of [["history-previous", -1], ["history-next", 1]]) {
  byId(id).addEventListener("click", () => {
    historyBody.scrollTop = 0;
    loadSymbolHistory(historyPage + step);
  });
}
historyDialog.addEventListener("close", () => {
  if (!historyDialog.open) historyController?.abort();
});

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
    if (!statsBoard.hidden) loadStatistics();
    if (!winRateBoard.hidden) loadWinRateStats();
  } catch (error) {
    showImportMessage(error.message, true);
  } finally {
    submitImport.disabled = closeImport.disabled = exportFile.disabled = false;
  }
});

const boardTabs = byId("board-tabs");
const tabs = [...boardTabs.querySelectorAll('[role="tab"]')];
const mobileTabs = matchMedia("(max-width: 760px)");

function updateTabOrientation() {
  boardTabs.setAttribute("aria-orientation", mobileTabs.matches ? "horizontal" : "vertical");
}

for (const tab of tabs) {
  tab.addEventListener("click", () => {
    if (tab.getAttribute("aria-selected") === "true") return;
    for (const item of tabs) {
      const selected = item === tab;
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
      byId(item.getAttribute("aria-controls")).hidden = !selected;
    }
    if (!statsBoard.hidden) loadStatistics();
    if (!winRateBoard.hidden) loadWinRateStats();
  });
}

boardTabs.addEventListener("keydown", (event) => {
  const index = tabs.indexOf(event.target);
  if (index < 0) return;
  const previous = mobileTabs.matches ? "ArrowLeft" : "ArrowUp";
  const next = mobileTabs.matches ? "ArrowRight" : "ArrowDown";
  let target;
  switch (event.key) {
    case previous: target = tabs[(index + tabs.length - 1) % tabs.length]; break;
    case next: target = tabs[(index + 1) % tabs.length]; break;
    case "Home": target = tabs[0]; break;
    case "End": target = tabs.at(-1); break;
    default: return;
  }
  event.preventDefault();
  target.focus();
  target.click();
});

mobileTabs.addEventListener("change", updateTabOrientation);
updateTabOrientation();
mountScopeFields(filter, "day");
mountScopeFields(statsFilter, "all", { prefix: "stats-" });
mountScopeFields(winRateFilter, "day", { prefix: "win-rate-", includeSymbol: false });
for (const kind of ["all", "qualified"]) {
  const section = byId("win-rate-" + kind);
  const content = byId("win-rate-table").content.cloneNode(true);
  content.firstElementChild.setAttribute("aria-labelledby", section.getAttribute("aria-labelledby"));
  content.querySelector("table").setAttribute("aria-describedby", section.querySelector(".report-message").id);
  section.append(content);
}
mountSymbolStats(listStats, (field) => {
  listStatsSort = nextStatsSort(listStatsSort, field);
  load(activePage);
});
mountSymbolStats(boardStats, (field) => {
  boardStatsSort = nextStatsSort(boardStatsSort, field);
  loadStatistics();
});
mountSymbolStats(historyDirectionStats);
loadBacktests().then(() => load());
