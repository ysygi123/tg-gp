const byId = (id) => document.getElementById(id);
const number = new Intl.NumberFormat("zh-CN");
const score = new Intl.NumberFormat("zh-CN", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  useGrouping: false,
});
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

async function load(page = 1) {
  controller?.abort();
  const request = new AbortController();
  controller = request;
  const params = new URLSearchParams({ ...activeQuery, page });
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
  byId("metric-stop").textContent = number.format(data.stop_loss);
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
    labeledCell("AI 评分", item.ai_score),
  );

  const result = labeledCell("结果", "", "result-cell");
  const chips = node("div", "", "chips");
  if (item.is_tp1 || item.is_tp2 || item.is_tp3) chips.append(node("span", "止盈", "chip profit"));
  if (item.is_fail === 1) chips.append(node("span", "止损", "chip loss"));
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

function showDetails(item) {
  byId("detail-name").textContent = item.gp_name || "策略详情";
  byId("detail-meta").textContent = [
    item.datetime || item.date,
    "消息 ID " + item.messsage_id,
    "记录 ID " + item.id,
  ].join("  ·  ");
  byId("detail-text").textContent = messageText(item.messages) || "暂无消息内容。";
  byId("detail-dialog").showModal();
}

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

load();
