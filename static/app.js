"use strict";

const numberFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const decimalFormat = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const moneyFormat = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
const dateFormat = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
const svgNS = "http://www.w3.org/2000/svg";
let reportingStart = "";
let reportingEnd = "";
let activeRequest = null;
let searchTimer = null;

const elements = {
  form: document.querySelector("#filters-form"),
  service: document.querySelector("#service-filter"),
  startDate: document.querySelector("#start-date"),
  endDate: document.querySelector("#end-date"),
  search: document.querySelector("#search-filter"),
  filterError: document.querySelector("#filter-error"),
  reset: document.querySelector("#reset-filters"),
  reportingPeriod: document.querySelector("#reporting-period"),
  grid: document.querySelector("#kpi-grid"),
  status: document.querySelector("#app-status"),
  table: document.querySelector("#service-table-body"),
  qualityIssues: document.querySelector("#quality-issues"),
};

function formatInteger(value) {
  return value === null || value === undefined ? "Unavailable" : numberFormat.format(value);
}

function formatPercent(value, digits = 2) {
  if (value === null || value === undefined || !Number.isFinite(value)) return "Unavailable";
  return `${value.toFixed(digits)}%`;
}

function formatMoney(value) {
  if (value === null || value === undefined || !Number.isFinite(value)) return "Unavailable";
  return value < 0 ? `−${moneyFormat.format(Math.abs(value))}` : moneyFormat.format(value);
}

function formatMilliseconds(value) {
  return value === null || value === undefined || !Number.isFinite(value)
    ? "Unavailable"
    : `${numberFormat.format(value)} ms`;
}

function prettyDate(value) {
  if (!value) return "Unavailable";
  return dateFormat.format(new Date(`${value}T00:00:00Z`));
}

function signed(value, digits = 2) {
  if (value === null || value === undefined || !Number.isFinite(value)) return "Unavailable";
  const prefix = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${prefix}${Math.abs(value).toFixed(digits)}`;
}

async function getJson(url, signal) {
  const response = await fetch(url, { headers: { Accept: "application/json" }, signal });
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new Error(`The server returned an unreadable response (${response.status}).`);
  }
  if (!response.ok) {
    const detail = typeof payload.detail === "string" ? payload.detail : `Request failed (${response.status}).`;
    throw new Error(detail);
  }
  return payload;
}

function makeQuery() {
  const params = new URLSearchParams();
  if (elements.service.value && elements.service.value !== "all") params.set("service", elements.service.value);
  if (elements.startDate.value) params.set("start_date", elements.startDate.value);
  if (elements.endDate.value) params.set("end_date", elements.endDate.value);
  if (elements.search.value.trim()) params.set("search", elements.search.value.trim());
  return params.toString();
}

function showFilterError(message) {
  elements.filterError.textContent = message;
  elements.filterError.hidden = !message;
}

async function refreshDashboard() {
  const start = elements.startDate.value;
  const end = elements.endDate.value;
  if (start && end && start > end) {
    showFilterError("Start date must be on or before end date.");
    return;
  }
  showFilterError("");
  if (activeRequest) activeRequest.abort();
  activeRequest = new AbortController();
  elements.grid.setAttribute("aria-busy", "true");
  elements.status.textContent = "Loading dashboard data";
  elements.table.innerHTML = '<tr><td colspan="8" class="table-message">Loading service observations…</td></tr>';

  try {
    const query = makeQuery();
    const url = query ? `/api/summary?${query}` : "/api/summary";
    const summary = await getJson(url, activeRequest.signal);
    renderDashboard(summary);
    elements.status.textContent = "Dashboard updated";
  } catch (error) {
    if (error.name === "AbortError") return;
    showDashboardError(error.message);
  } finally {
    if (activeRequest && !activeRequest.signal.aborted) {
      elements.grid.setAttribute("aria-busy", "false");
    }
  }
}

function showDashboardError(message) {
  elements.grid.setAttribute("aria-busy", "false");
  elements.status.textContent = `Dashboard error: ${message}`;
  elements.table.innerHTML = `<tr><td colspan="8" class="table-message">${escapeHtml(message)} Try resetting the filters or reloading.</td></tr>`;
  document.querySelector("#attention-title").textContent = "Dashboard data could not be loaded";
  document.querySelector("#attention-detail").textContent = message;
  document.querySelector("#attention-note").textContent = "Check that the API is available, then retry your filters.";
  document.querySelector("#attention-panel").dataset.status = "insufficient_data";
  document.querySelector("#kpi-requests").textContent = "Unavailable";
  document.querySelector("#kpi-error-rate").textContent = "Unavailable";
  document.querySelector("#kpi-cost").textContent = "Unavailable";
  renderLineChart("error-chart", [], "error_rate_pct", "Error rate", "%");
  renderLineChart("latency-chart", [], "median_daily_p95_ms", "Median daily p95", "ms");
}

function renderDashboard(summary) {
  const metrics = summary.metrics;
  const unattributedCount = summary.unattributed?.observation_count || 0;
  document.querySelector("#kpi-requests").textContent = formatInteger(metrics.requests);
  document.querySelector("#kpi-requests-meta").textContent = unattributedCount
    ? `${formatInteger(metrics.observation_count)} observations · includes ${unattributedCount} unattributed`
    : `${formatInteger(metrics.observation_count)} observations in the selected window`;
  document.querySelector("#kpi-error-rate").textContent = formatPercent(metrics.error_rate_pct);
  document.querySelector("#kpi-cost").textContent = formatMoney(metrics.reported_cost_usd_signed);
  document.querySelector("#kpi-cost-meta").textContent = "Signed sum; negative values are preserved";
  renderAttention(summary.deterioration);
  renderLineChart("error-chart", summary.daily_trends, "error_rate_pct", "Request-weighted error rate", "%");
  renderLineChart("latency-chart", summary.daily_trends, "median_daily_p95_ms", "Median daily p95", "ms");
  renderServiceTable(summary);
}

function renderAttention(deterioration) {
  const panel = document.querySelector("#attention-panel");
  const title = document.querySelector("#attention-title");
  const detail = document.querySelector("#attention-detail");
  const note = document.querySelector("#attention-note");
  panel.dataset.status = deterioration.status;
  detail.replaceChildren();
  note.textContent = deterioration.threshold_note || "";

  const item = deterioration.highest_priority;
  if (item) {
    const previous = item.previous_period;
    const current = item.current_period;
    title.textContent = `${item.service} needs investigation`;
    const summary = document.createElement("p");
    summary.textContent = "Both request-weighted errors and median daily p95 rose beyond the configured comparison thresholds.";
    detail.append(summary);
    const chips = document.createElement("div");
    chips.className = "metric-chip-list";
    chips.append(
      metricChip(`Errors · ${formatPercent(previous.error_rate_pct)} → ${formatPercent(current.error_rate_pct)} (${signed(item.error_rate_change_pp)} pp; ${signed(item.error_rate_change_pct)}%)`),
      metricChip(`Median daily p95 · ${formatMilliseconds(previous.median_daily_p95_ms)} → ${formatMilliseconds(current.median_daily_p95_ms)} (${signed(item.latency_change_ms, 0)} ms; ${signed(item.latency_change_pct)}%)`),
      metricChip(`Compared ${prettyDate(previous.start_date)}–${prettyDate(previous.end_date)} with ${prettyDate(current.start_date)}–${prettyDate(current.end_date)}`),
    );
    detail.append(chips);
    note.textContent = "Suggested investigation: review recent deployments, dependency health, and workload changes. This signal does not establish a root cause. Thresholds are demonstration heuristics, not production SLOs.";
  } else if (deterioration.status === "insufficient_data") {
    title.textContent = "Comparison needs more history";
    detail.textContent = deterioration.message;
    note.textContent = "At least five observations and five valid latency samples are required in each seven-day period.";
  } else {
    title.textContent = "No simultaneous deterioration detected";
    detail.textContent = deterioration.message;
    note.textContent = "The comparison checks request-weighted error rate and median daily p95 together. Thresholds are demonstration heuristics, not production SLOs.";
  }
}

function metricChip(text) {
  const chip = document.createElement("span");
  chip.className = "metric-chip";
  chip.textContent = text;
  return chip;
}

function renderServiceTable(summary) {
  const rows = [...summary.services];
  rows.sort((a, b) => {
    const aAlert = a.week_over_week.status === "deteriorating" ? 1 : 0;
    const bAlert = b.week_over_week.status === "deteriorating" ? 1 : 0;
    return bAlert - aAlert || (b.error_rate_pct ?? -1) - (a.error_rate_pct ?? -1);
  });
  const displayRows = rows.map(renderServiceRow);
  if (summary.unattributed) displayRows.push(renderUnattributedRow(summary.unattributed));
  elements.table.replaceChildren();
  document.querySelector("#table-count").textContent = `${rows.length} named service${rows.length === 1 ? "" : "s"}${summary.unattributed ? " + unattributed" : ""}`;
  if (!displayRows.length) {
    elements.table.innerHTML = '<tr><td colspan="8" class="table-message">No observations match these filters. Try a wider date range or reset the service and search filters.</td></tr>';
    return;
  }
  for (const row of displayRows) elements.table.append(row);
}

function renderServiceRow(service) {
  const row = document.createElement("tr");
  const alert = service.week_over_week.status === "deteriorating";
  if (alert) row.classList.add("row-alert");
  const latencyCoverage = service.latency_observations
    ? `${service.valid_latency_samples}/${service.latency_observations} valid`
    : "No valid samples";
  const comparison = service.week_over_week;
  let change = "Insufficient coverage";
  let changeClass = "change-text";
  if (comparison.status !== "insufficient_data") {
    change = `${signed(comparison.error_rate_change_pp)} pp errors · ${signed(comparison.latency_change_pct)}% latency`;
    if (comparison.error_rate_change_pp > 0 && comparison.latency_change_pct > 0) changeClass += " positive";
    if (comparison.error_rate_change_pp < 0 && comparison.latency_change_pct < 0) changeClass += " negative";
  }
  const signal = alert
    ? '<span class="signal-badge alert">● Deteriorating</span>'
    : '<span class="signal-badge">● No alert</span>';
  row.innerHTML = `
    <td><button class="service-link" type="button" data-filter-service="${escapeHtml(service.service)}" aria-label="Filter dashboard to ${escapeHtml(service.service)}">${escapeHtml(service.service)}</button></td>
    <td>${escapeHtml(service.region)}</td>
    <td class="numeric">${formatInteger(service.requests)}</td>
    <td class="numeric">${formatPercent(service.error_rate_pct)}</td>
    <td class="numeric latency-cell">${formatMilliseconds(service.median_daily_p95_ms)}<span class="service-subtext">${latencyCoverage} latency days</span></td>
    <td class="numeric">${formatMoney(service.reported_cost_usd_signed)}</td>
    <td><span class="${changeClass}">${change}</span></td>
    <td>${signal}</td>`;
  return row;
}

function renderUnattributedRow(unattributed) {
  const row = document.createElement("tr");
  row.className = "row-unattributed";
  row.innerHTML = `
    <td><span class="service-name">Unattributed</span><span class="service-subtext">Original: ${unattributed.original_services.map(escapeHtml).join(", ")}</span></td>
    <td>—</td>
    <td class="numeric">${formatInteger(unattributed.requests)}</td>
    <td class="numeric">${formatPercent(unattributed.error_rate_pct)}</td>
    <td class="numeric latency-cell">${formatMilliseconds(unattributed.median_daily_p95_ms)}<span class="service-subtext">${unattributed.valid_latency_samples}/${unattributed.observation_count} valid latency days</span></td>
    <td class="numeric">${formatMoney(unattributed.reported_cost_usd_signed)}</td>
    <td><span class="change-text">Not compared</span></td>
    <td><span class="signal-badge unattributed">Unattributed</span></td>`;
  return row;
}

function renderLineChart(id, points, key, label, unit) {
  const svg = document.getElementById(id);
  svg.replaceChildren();
  if (!points || !points.length || !points.some((point) => Number.isFinite(point[key]))) {
    appendSvgText(svg, 360, 120, points?.length ? "No valid observations for this metric" : "No observations match these filters", "chart-empty", "middle");
    return;
  }
  const width = 720;
  const height = 240;
  const margin = { left: 55, right: 16, top: 15, bottom: 34 };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const values = points.map((point) => point[key]).filter(Number.isFinite);
  const rawMax = Math.max(...values);
  const yMax = niceMaximum(rawMax);
  const ticks = 4;
  for (let i = 0; i <= ticks; i += 1) {
    const y = margin.top + (plotHeight * i) / ticks;
    const tickValue = yMax * (1 - i / ticks);
    appendSvgLine(svg, margin.left, y, width - margin.right, y, "chart-grid-line");
    appendSvgText(svg, margin.left - 8, y + 3, formatTick(tickValue, unit), "chart-axis-label", "end");
  }
  appendSvgLine(svg, margin.left, margin.top, margin.left, margin.top + plotHeight, "chart-axis");
  appendSvgLine(svg, margin.left, margin.top + plotHeight, width - margin.right, margin.top + plotHeight, "chart-axis");
  const xFor = (index) => margin.left + (points.length <= 1 ? plotWidth / 2 : (plotWidth * index) / (points.length - 1));
  const yFor = (value) => margin.top + plotHeight - (value / yMax) * plotHeight;
  const labelIndices = [...new Set([0, Math.round((points.length - 1) / 3), Math.round(((points.length - 1) * 2) / 3), points.length - 1])];
  for (const index of labelIndices) {
    const point = points[index];
    appendSvgText(svg, xFor(index), height - 10, point.date.slice(5).replace("-", "/"), "chart-axis-label", "middle");
  }

  let path = "";
  let penDown = false;
  points.forEach((point, index) => {
    const value = point[key];
    if (!Number.isFinite(value)) {
      penDown = false;
      return;
    }
    const x = xFor(index);
    const y = yFor(value);
    path += `${penDown ? "L" : "M"}${x.toFixed(2)},${y.toFixed(2)} `;
    penDown = true;
  });
  const line = document.createElementNS(svgNS, "path");
  line.setAttribute("d", path.trim());
  line.setAttribute("class", "chart-line");
  line.setAttribute("aria-label", label);
  svg.append(line);
  points.forEach((point, index) => {
    const value = point[key];
    if (!Number.isFinite(value)) return;
    const circle = document.createElementNS(svgNS, "circle");
    circle.setAttribute("cx", xFor(index));
    circle.setAttribute("cy", yFor(value));
    circle.setAttribute("r", "3.2");
    circle.setAttribute("class", "chart-dot");
    const title = document.createElementNS(svgNS, "title");
    title.textContent = `${prettyDate(point.date)} · ${formatTick(value, unit)}`;
    circle.append(title);
    svg.append(circle);
  });
}

function niceMaximum(value) {
  if (value <= 0) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(value));
  const normalized = value / magnitude;
  const step = normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 5 ? 5 : 10;
  return step * magnitude;
}

function formatTick(value, unit) {
  if (unit === "%") return `${value.toFixed(value < 1 ? 2 : 1)}%`;
  return value >= 100 ? `${Math.round(value)}` : `${value.toFixed(0)}`;
}

function appendSvgLine(svg, x1, y1, x2, y2, className) {
  const line = document.createElementNS(svgNS, "line");
  line.setAttribute("x1", x1); line.setAttribute("y1", y1);
  line.setAttribute("x2", x2); line.setAttribute("y2", y2);
  line.setAttribute("class", className);
  svg.append(line);
}

function appendSvgText(svg, x, y, text, className, anchor) {
  const node = document.createElementNS(svgNS, "text");
  node.setAttribute("x", x); node.setAttribute("y", y);
  node.setAttribute("text-anchor", anchor);
  node.setAttribute("class", className);
  node.textContent = text;
  svg.append(node);
}

async function initialize() {
  try {
    const [services, quality] = await Promise.all([getJson("/api/services"), getJson("/api/data-quality")]);
    reportingStart = services.start_date || "";
    reportingEnd = services.end_date || "";
    elements.startDate.min = reportingStart;
    elements.startDate.max = reportingEnd;
    elements.endDate.min = reportingStart;
    elements.endDate.max = reportingEnd;
    elements.startDate.value = reportingStart;
    elements.endDate.value = reportingEnd;
    elements.reportingPeriod.textContent = reportingStart && reportingEnd
      ? `${prettyDate(reportingStart)} – ${prettyDate(reportingEnd)} · not live`
      : "No observations available · not live";
    for (const service of services.services) {
      const option = document.createElement("option");
      option.value = service;
      option.textContent = service;
      elements.service.append(option);
    }
    renderQuality(quality);
    await refreshDashboard();
  } catch (error) {
    showDashboardError(error.message);
    document.querySelector("#quality-count").textContent = "Unavailable";
    document.querySelector("#quality-intro").textContent = "Data quality information could not be loaded.";
  }
}

function renderQuality(quality) {
  const issues = quality.issues || [];
  document.querySelector("#quality-count").textContent = `${issues.length} issue type${issues.length === 1 ? "" : "s"}`;
  document.querySelector("#quality-intro").textContent =
    `${quality.raw_record_count} source rows became ${quality.deduplicated_record_count} unique observations. ` +
    `${quality.excluded_from_service_attribution} record is retained as Unattributed; ${quality.excluded_entirely} records were excluded entirely. ` +
    "Named-service totals plus the Unattributed row reconcile to the all-service totals.";
  elements.qualityIssues.replaceChildren();
  const titles = {
    exact_duplicates: "Exact duplicate removed",
    missing_latency: "Missing latency preserved",
    negative_cost: "Negative reported cost",
    unattributed_service: "Service attribution quarantined",
    missing_service_observation: "Missing service-day observation",
    input_order: "Input order corrected for analysis",
  };
  for (const issue of issues) {
    const card = document.createElement("article");
    card.className = "quality-issue";
    const heading = document.createElement("h3");
    heading.textContent = titles[issue.kind] || issue.kind;
    const count = document.createElement("span");
    count.className = "issue-count";
    count.textContent = `${issue.count}`;
    heading.append(count);
    const summary = document.createElement("p");
    summary.textContent = issue.summary;
    const handling = document.createElement("small");
    handling.textContent = issue.handling;
    card.append(heading, summary);
    const records = issue.records.map((record) => describeQualityRecord(issue.kind, record)).filter(Boolean);
    if (records.length) {
      const recordDetails = document.createElement("small");
      recordDetails.className = "quality-records";
      recordDetails.textContent = records.join(" · ");
      card.append(recordDetails);
    }
    card.append(handling);
    elements.qualityIssues.append(card);
  }
}

function describeQualityRecord(kind, record) {
  if (kind === "negative_cost") return `${prettyDate(record.date)} · ${record.service}: ${formatMoney(record.cost_usd)}`;
  if (kind === "unattributed_service") return `${prettyDate(record.date)} · original name “${record.original_service}”`;
  if (kind === "missing_service_observation") return `${prettyDate(record.date)} · ${record.service} missing`;
  if (kind === "missing_latency") return `${prettyDate(record.date)} · ${record.service}`;
  if (kind === "exact_duplicates") return `${prettyDate(record.date)} · ${record.service}`;
  if (kind === "input_order") return `${prettyDate(record.previous_date)} → ${prettyDate(record.date)} · ${record.service}`;
  return "";
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

elements.form.addEventListener("submit", (event) => {
  event.preventDefault();
  refreshDashboard();
});
elements.table.addEventListener("click", (event) => {
  const serviceButton = event.target.closest("[data-filter-service]");
  if (!serviceButton) return;
  elements.service.value = serviceButton.dataset.filterService;
  refreshDashboard();
});
elements.service.addEventListener("change", refreshDashboard);
elements.startDate.addEventListener("change", refreshDashboard);
elements.endDate.addEventListener("change", refreshDashboard);
elements.search.addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(refreshDashboard, 250);
});
elements.reset.addEventListener("click", () => {
  elements.service.value = "all";
  elements.startDate.value = reportingStart;
  elements.endDate.value = reportingEnd;
  elements.search.value = "";
  showFilterError("");
  refreshDashboard();
});

initialize();
