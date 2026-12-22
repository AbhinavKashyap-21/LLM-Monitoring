import { drawChart, sparkline, table } from "./charts.js";
import { fillDetail } from "./detail.js";
import { createField } from "./field.js";
import { $, bucketLabel, capital, count, duration, el, meter, percent, plural, statusLabel, usd, when, words } from "./format.js";
import { countTo, showErrors, showHeatmap, showHighlights, showModels, showUsers } from "./panels.js";

const PAGE_SIZE = 25;
const REFRESH_MS = 60_000;
const FILLING_MS = 3_000; // while the service reads Langfuse for the first time
const SEARCH_PAUSE_MS = 250;
const SHORTEST_ZOOM = 600;
const MONTH = 30 * 86_400;
const TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const COST_SHADES = ["var(--cost-1)", "var(--cost-2)", "var(--cost-3)"];
const PERIODS = { "1h": "hour", "24h": "24 hours", "7d": "7 days", "30d": "30 days" };
const CAUSES = {
  rate_limit: "rate limits", timeout: "timeouts", provider_error: "provider errors", bad_request: "bad requests",
  auth: "sign-in errors", invalid_output: "invalid answers", unknown: "unknown causes", incomplete: "runs that stopped without a result",
};
const CALM = matchMedia("(prefers-reduced-motion: reduce)");
const filters = $("#filters");
const dialog = $("#detail");
const view = { status: "", category: "", search: "", sort: "start", descending: true, offset: 0 };
let zoom = null; // { since, until } while looking at a part of the period
let overview = null;
let shownChoice = null; // the choice the charts were last drawn for; only a new one replays the motion
let listed = []; // ids of the runs in the table, for moving between runs in the panel
let stale = true; // whether the figures on the page belong to an earlier choice
let requestNumber = 0;
let detailNumber = 0;

/* Loading */

class SignedOut extends Error {}
class BadAnswer extends Error {}

async function get(path, parameters = {}) {
  const query = new URLSearchParams(Object.entries(parameters).filter(([, value]) => value !== ""));
  const response = await fetch(`${path}?${query}`);
  if (response.status === 401) throw new SignedOut();
  if (!response.ok) throw new BadAnswer(`HTTP ${response.status}`);
  return response.json();
}

const selection = () => ({ ...Object.fromEntries(new FormData(filters)), ...zoom });

/** Load everything, or with `onlyRuns` just the table when the rest of the page stays the same. */
async function load({ onlyRuns = false } = {}) {
  // A slow answer to an earlier choice must not overwrite the answer to a later one.
  const number = ++requestNumber;
  const chosen = selection();
  onlyRuns &&= overview !== null && !stale;
  if (!onlyRuns) stale = true;
  document.body.classList.add("loading");
  try {
    const [runs, figures, points] = await Promise.all([
      get("api/runs", { ...chosen, ...view, limit: PAGE_SIZE }),
      ...(onlyRuns ? [] : [get("api/overview", { ...chosen, tz: TIME_ZONE }), get("api/points", chosen)]),
    ]);
    if (number !== requestNumber) return;
    if (view.offset && view.offset >= runs.total) {
      view.offset = 0;
      return load({ onlyRuns });
    }
    if (!onlyRuns) {
      overview = figures;
      stale = false;
      $("main").hidden = $("#hero").hidden = false;
      const choice = JSON.stringify(chosen);
      const animate = choice !== shownChoice;
      shownChoice = choice;
      showOverview(animate);
      field.show({ ...points, since: overview.since, until: overview.until, series: overview.series, costScale: overview.summary.cost_p95, median: overview.summary.latency_p50, p95: overview.summary.latency_p95 });
    }
    showRuns(runs);
  } catch (error) {
    if (number !== requestNumber) return;
    let text = "The dashboard service did not answer. Trying again every minute.";
    if (error instanceof SignedOut) text = "You are signed out. Reload the page to sign in.";
    else if (error instanceof BadAnswer) text = `The dashboard service answered with an error (${error.message}). Its log has the reason.`;
    else if (!(error instanceof TypeError)) console.error(error);
    $("#notices").replaceChildren(el("li", { className: "alert" }, text));
  } finally {
    if (number === requestNumber) document.body.classList.remove("loading");
  }
}

/* The first screen */

let filling;
function showOverview(animate) {
  const { summary, series, sync, demo, demo_label: labelled } = overview;
  for (const name of ["environment", "workflow"]) {
    const select = filters.elements[name];
    const chosen = select.value;
    const names = new Set(overview.filters[name]);
    if (chosen) names.add(chosen);
    select.replaceChildren(el("option", { value: "" }, "All"), ...[...names].map((value) => el("option", { value }, value)));
    select.value = chosen;
  }

  const age = sync.last === null ? null : Math.max(0, overview.now - sync.last);
  $("#freshness").hidden = demo && !labelled; // invented runs have no age to report
  $("#freshness").classList.toggle("stopped", Boolean(sync.problem));
  $("#freshness span").textContent = demo ? "Demo: these runs are invented" : age === null ? "Reading data from Langfuse for the first time" : `Data from Langfuse, ${age < 60 ? "less than a minute" : duration(age)} old`;

  const notices = overview.alerts.map((alert) => el("li", { className: "alert" }, alert.text));
  if (sync.first_read) {
    const reached = sync.read_until === null ? "" : ` It has reached ${bucketLabel(sync.read_until, Infinity)}.`;
    notices.push(el("li", {}, `Reading your runs from Langfuse, oldest first.${reached} The figures are incomplete until this is done.`));
    clearTimeout(filling);
    filling = setTimeout(refresh, FILLING_MS);
  }
  if (sync.problem) notices.push(el("li", { className: "alert" }, "The last attempt to read Langfuse failed, so this page shows stored data. The service log has the reason."));
  if (summary.uncosted_calls && !overview.alerts.some((alert) => alert.name === "uncosted_calls")) {
    notices.push(el("li", {}, `${plural(summary.uncosted_calls, "model call")} in ${plural(summary.uncosted_runs, "run")} ${summary.uncosted_calls === 1 ? "has" : "have"} no cost, so the real spend is higher than shown.`));
  }
  $("#notices").replaceChildren(...notices);

  showWords($("#headline"), headline());
  $("#subline").textContent = subline();
  showFigures(animate);

  const zoomOut = $("#zoom-out");
  zoomOut.hidden = !zoom;
  if (zoom) zoomOut.textContent = `${stretch(zoom)}  ✕`;
  zoomOut.setAttribute("aria-label", "Show the whole period again");

  showHighlights($("#highlights"), overview.highlights, showDetail);
  drawCharts(animate);
  $("#cost-finding").textContent = peak(series, (b) => b.cost, usd, "Highest");
  $("#latency-finding").textContent = peak(series, (b) => b.latency_p95, duration, "Slowest");
  $("#outcome-finding").textContent = summary.failed ? peak(series, (b) => b.failed, (n) => `${count(n)} failed`, "Worst") : "No failures";

  drawHeatmap();
  drawFailures();
  drawTables(animate);
  showErrors($("#errors"), overview.errors, ({ message }) => findRuns({ status: "failed", search: message }));
  showUsers($("#users"), overview.users, ({ user_id: user }) => findRuns({ search: user }));
  for (const status of ["", "failed", "succeeded", "cancelled", "running"]) {
    const tab = document.querySelector(`#status input[value="${status}"]`);
    tab.nextElementSibling.replaceChildren(capital(status || "all"), el("small", {}, count(status ? summary[status] : summary.runs)));
  }
}

/** Set the text word by word, so that a new finding slides in. The same text stays still. */
function showWords(node, text) {
  if (node.textContent === text) return;
  node.replaceChildren(...text.split(" ").flatMap((word, index) => {
    const part = el("span", { className: "word" }, word);
    part.style.animationDelay = `${index * 45}ms`;
    return index ? [" ", part] : [part];
  }));
}

const periodName = () => (zoom ? "period" : PERIODS[selection().period]);

function headline() {
  const { summary, previous, failures } = overview;
  if (!summary.runs) return zoom ? "No runs in this period" : `No runs in the last ${periodName()}`;
  if (summary.failure_rate === null) return `${plural(summary.runs, "run")}, none finished yet`;
  if (!summary.failed) return summary.succeeded === 1 ? "The one finished run succeeded" : `All ${count(summary.succeeded)} finished runs succeeded`;
  const before = previous?.failure_rate ?? null;
  const change = before === null ? 0 : summary.failure_rate - before;
  const rate = percent(summary.failure_rate);
  const start = Math.abs(change) >= 0.005 ? `Failures ${change > 0 ? "rose" : "fell"} from ${percent(before)} to ${rate}` : `${rate} of runs failed`;
  const [first, second] = failures;
  if (second && second.runs === first.runs) return start;
  const cause = CAUSES[first.category] ?? words(first.category);
  return `${start}, ${first.runs / summary.failed > 0.5 ? "mostly" : "led by"} ${cause}`;
}

function subline() {
  const { summary, workflows } = overview;
  if (!summary.runs) return "Try a longer period or fewer filters.";
  const [first] = workflows;
  if (workflows.length < 2 || !summary.cost) return "";
  const share = Math.round((first.cost / summary.cost) * 100);
  return `${first.workflow} made up ${Math.round((first.runs / summary.runs) * 100)}% of the runs and ${share}% of the cost.`;
}

/** A forecast is not exact to the cent. */
const roughly = (value) => (value < 10 ? usd(value) : `$${count(Math.round(value))}`);

function showFigures(animate) {
  const { summary, previous, series, since, until } = overview;
  const relative = (name) => {
    if (!previous?.[name] || summary[name] === null) return null;
    const change = summary[name] / previous[name] - 1;
    return { change, text: `${Math.abs(change * 100).toFixed(0)}%`, small: Math.abs(change) < 0.005, notable: change >= 0.05 };
  };
  const points = () => {
    if (previous?.failure_rate == null || summary.failure_rate === null) return null;
    // From the rounded rates, so that the difference agrees with the two rates in the headline.
    const change = Number((summary.failure_rate * 100).toFixed(1)) - Number((previous.failure_rate * 100).toFixed(1));
    return { change, text: `${Math.abs(change).toFixed(1)} points`, small: Math.abs(change) < 0.05, notable: change >= 0.5 };
  };
  const figure = (metric, label, name, format, note, difference, moreIsWorse = true) => {
    let line = null;
    if (difference) {
      const text = difference.small ? "Same as before" : `${difference.change > 0 ? "▲" : "▼"} ${difference.text}`;
      line = el("dd", { className: `change${moreIsWorse && difference.notable ? " worse" : ""}`, title: `Compared with the ${periodName()} before` }, text);
    }
    const value = el("dd", { className: "value" });
    countTo(value, name, summary[name], format);
    return el("div", { className: metric }, el("dt", {}, label), value, line, el("dd", { className: "note" }, note),
      el("dd", { className: "trend" }, sparkline(series.map((bucket) => bucket[name]), `var(--${metric})`, animate)));
  };
  // A rate for the month needs a period the store covers and that is long enough to be typical.
  const monthly = previous && !zoom && until - since >= 86_400 && until - since < MONTH && summary.cost
    ? `about ${roughly((summary.cost / (until - since)) * MONTH)} in 30 days` : "estimated from token prices";
  $("#figures").replaceChildren(
    figure("fail", "Failure rate", "failure_rate", percent, `${count(summary.failed)} of ${count(summary.failed + summary.succeeded)} finished`, points()),
    figure("cost", "Total cost", "cost", usd, monthly, relative("cost")),
    figure("cost", "Cost per run", "cost_per_run", usd, `95% cost under ${usd(summary.cost_p95)}`, relative("cost_per_run")),
    figure("latency", "Latency, 95th percentile", "latency_p95", duration, `median ${duration(summary.latency_p50)}`, relative("latency_p95")),
    figure("runs", "Runs", "runs", (value) => count(Math.round(value)), summary.running ? `${count(summary.running)} still running` : `${count(summary.tokens)} tokens`, relative("runs"), false),
  );
}

function peak(series, value, format, word) {
  const best = series.reduce((a, b) => ((value(b) ?? 0) > (value(a) ?? 0) ? b : a));
  if (!value(best)) return "";
  const span = overview.until - overview.since;
  return `${word} ${span > 48 * 3600 ? "on" : "at"} ${bucketLabel(best.start, span)}: ${format(value(best))}`;
}

/* Charts and breakdowns */

/** The costliest workflows, each with a shade of the cost colour. The rest share grey. */
function costLines() {
  const names = overview.workflows.map((w) => w.workflow);
  const own = names.length > COST_SHADES.length + 1 ? names.slice(0, COST_SHADES.length) : names;
  const lines = own.map((name, index) => ({ name, color: COST_SHADES[index] ?? "var(--grey)", value: (b) => b.cost_by_workflow[name] ?? 0 }));
  if (own.length === names.length) return lines;
  const rest = { name: "Others", color: "var(--grey)", value: (b) => Math.max(0, b.cost - lines.reduce((sum, line) => sum + line.value(b), 0)) };
  return [...lines, rest];
}

function drawCharts(animate = false) {
  const { series, since, until } = overview;
  // A single bucket of the shortest charts has nothing more to show.
  const onPick = until - since > 2 * 3600 ? zoomTo : undefined;
  const shared = { since, until, onPick, animate };
  drawChart($("#cost-chart"), series, costLines(), { ...shared, format: usd, label: "Cost over time" });
  drawChart($("#latency-chart"), series, [
    { name: "95th percentile", color: "var(--latency)", value: (b) => b.latency_p95 },
    { name: "Median", color: "var(--latency-pale)", value: (b) => b.latency_p50 },
  ], { ...shared, format: duration, asLines: true, label: "Run latency over time" });
  drawChart($("#outcome-chart"), series, [
    { name: "Failed", color: "var(--fail)", value: (b) => b.failed },
    { name: "Succeeded", color: "var(--runs)", value: (b) => b.succeeded },
    { name: "Cancelled", color: "var(--grey)", value: (b) => b.cancelled },
  ], { ...shared, format: count, whole: true, label: "Run outcomes over time" });
}

function drawHeatmap() {
  const metric = document.querySelector("#heat-metric input:checked").value;
  $("#heat-finding").textContent = showHeatmap($("#heatmap"), overview, metric);
}

/** Point the table at some runs and go there. */
function findRuns({ status = "", category = "", search = "" }) {
  Object.assign(view, { status, category, search, offset: 0 });
  $("#search").value = search;
  document.querySelector(`#status input[value="${status}"]`).checked = true;
  load({ onlyRuns: true }).then(() => $("#runs").scrollIntoView({ behavior: CALM.matches ? "auto" : "smooth" }));
}

function drawFailures() {
  const holder = $("#failure-chart");
  if (!overview.failures.length) return holder.replaceChildren(el("p", { className: "empty" }, "No failed runs in this period"));
  const most = overview.failures[0].runs;
  holder.replaceChildren(...overview.failures.map(({ category, runs }) => {
    const row = el("button", { type: "button", className: "category", title: "Show these runs" },
      el("span", {}, capital(words(category))), el("b", {}, count(runs)), meter(runs, most, "fail"));
    row.addEventListener("click", () => {
      findRuns({ status: "failed", category });
    });
    return row;
  }));
}

function drawTables(animate) {
  const { workflows, models, series } = overview;
  const top = Math.max(0, ...workflows.map((w) => w.cost));
  const costly = (value, whole) => el("span", { className: "measured" }, meter(value, whole, "cost"), usd(value));
  $("#workflow-table").replaceChildren(table(
    ["Workflow", "Cost over time", "Cost", "Runs", "Per run", "Latency p95", "Failed"],
    workflows.map((w) => {
      const pick = el("button", { type: "button", className: "link", title: "Show only this workflow" }, w.workflow);
      pick.addEventListener("click", () => {
        filters.elements.workflow.value = w.workflow;
        filters.dispatchEvent(new Event("change"));
      });
      return [pick, sparkline(series.map((b) => b.cost_by_workflow[w.workflow] ?? 0), "var(--cost)", animate), costly(w.cost, top), count(w.runs), usd(w.cost_per_run), duration(w.latency_p95), percent(w.failure_rate)];
    }),
  ));
  showModels($("#models"), models);
}

/* Runs */

function showRuns({ total, runs }) {
  listed = runs.map((run) => run.id);
  const clear = $("#clear-category");
  clear.hidden = !view.category;
  clear.textContent = `${capital(words(view.category || "none"))}  ✕`;
  clear.setAttribute("aria-label", "Show every failure category");

  const { cost_p95: costScale, latency_p95: latencyScale } = overview.summary;
  const body = $("#run-table tbody");
  if (!runs.length) {
    body.replaceChildren(el("tr", {}, el("td", { colSpan: 7, className: "empty" }, "No runs match. Try a longer period or fewer filters.")));
  } else {
    body.replaceChildren(...runs.map((run) => {
      const open = el("button", { type: "button", className: "link" }, when(run.start));
      const cost = el("td", { className: "number" }, usd(run.cost));
      if (run.uncosted_calls) cost.append(" +", el("div", { className: "quiet" }, `${plural(run.uncosted_calls, "call")} not priced`));
      if (run.over_budget) cost.append(el("div", { className: "flag" }, "over budget"));
      cost.append(meter(run.cost, costScale, "cost"));
      const row = el("tr", {},
        el("td", {}, open),
        el("td", {}, run.workflow, run.environment === "production" ? null : el("div", { className: "quiet" }, run.environment)),
        el("td", {}, statusLabel(run), run.message ? el("div", { className: "message", title: run.message }, run.message) : null),
        el("td", { className: "number" }, duration(run.latency), meter(run.latency ?? 0, latencyScale, "latency")),
        cost,
        el("td", { className: "number" }, count(run.model_calls), run.failed_calls ? el("div", { className: "quiet" }, `${count(run.failed_calls)} failed`) : null),
        el("td", { className: "number" }, count(run.tokens)),
      );
      row.addEventListener("click", () => showDetail(run.id));
      return row;
    }));
  }
  for (const button of document.querySelectorAll("[data-sort]")) {
    const heading = button.closest("th");
    if (button.dataset.sort === view.sort) heading.setAttribute("aria-sort", view.descending ? "descending" : "ascending");
    else heading.removeAttribute("aria-sort");
  }
  const query = new URLSearchParams(Object.entries({ ...selection(), ...view, tz: TIME_ZONE }).filter(([name, value]) => value !== "" && name !== "offset"));
  $("#export").href = `api/runs.csv?${query}`; // the demo page hides this link
  $("#page-label").textContent = total ? `${count(view.offset + 1)}–${count(view.offset + runs.length)} of ${plural(total, "run")}` : "";
  $("#previous").disabled = view.offset === 0;
  $("#next").disabled = view.offset + PAGE_SIZE >= total;
}

async function showDetail(id) {
  const number = ++detailNumber;
  let run;
  try {
    run = await get(`api/runs/${encodeURIComponent(id)}`);
  } catch {
    if (number !== detailNumber) return;
    dialog.close();
    $("#notices").replaceChildren(el("li", { className: "alert" }, "That run could not be loaded. Refresh the page and try again."));
    return;
  }
  if (number !== detailNumber) return;
  const position = listed.indexOf(id);
  const go = (index) => (position >= 0 && listed[index] ? () => showDetail(listed[index]) : null);
  fillDetail(dialog, run, { before: go(position - 1), after: go(position + 1) });
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

/* Choices */

const stretch = ({ since, until }) => {
  const options = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  const sameDay = new Date(since * 1000).toDateString() === new Date(until * 1000).toDateString();
  return `${when(since, options)} to ${when(until, sameDay ? { hour: "2-digit", minute: "2-digit" } : options)}`;
};

function zoomTo(since, until) {
  if (until - since < SHORTEST_ZOOM) return;
  zoom = { since, until };
  view.offset = 0;
  load();
}

/* Filters survive a reload in the same tab. Storage can be switched off, and the page works without it. */
function remember() {
  try {
    sessionStorage.setItem("filters", JSON.stringify(Object.fromEntries(new FormData(filters))));
  } catch { /* not remembered */ }
}

function choose() {
  view.offset = 0;
  remember();
  load();
}

function recall() {
  try {
    const { period, environment, workflow } = JSON.parse(sessionStorage.getItem("filters")) ?? {};
    if (Object.hasOwn(PERIODS, period)) filters.elements.period.value = period;
    for (const [name, value] of Object.entries({ environment, workflow })) {
      if (!value) continue;
      filters.elements[name].append(el("option", { value }, value));
      filters.elements[name].value = value;
    }
  } catch { /* start with the usual choice */ }
}

$("#heat-metric").addEventListener("change", drawHeatmap);
$("#help").addEventListener("click", () => $("#shortcuts").showModal());

// Charts play their motion when they first come into view.
const seen = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) {
    if (!isIntersecting) continue;
    target.classList.add("seen");
    seen.unobserve(target);
  }
}, { rootMargin: "0px 0px -60px" });
for (const section of document.querySelectorAll("main section, #figures")) seen.observe(section);

addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.target.closest?.("input[type=search], select")) return;
  if (dialog.open) {
    const move = { ArrowLeft: ".before", ArrowRight: ".after" }[event.key];
    if (move) dialog.querySelector(move)?.click();
    return;
  }
  if ($("#shortcuts").open) return;
  const period = Object.keys(PERIODS)[Number(event.key) - 1];
  if (period && event.key.trim()) {
    filters.elements.period.value = period;
    zoom = null;
    choose();
  } else if (event.key === "/") {
    event.preventDefault();
    $("#search").focus();
  } else if (event.key.toLowerCase() === "f") {
    findRuns({ status: view.status === "failed" ? "" : "failed" });
  } else if (event.key === "Escape" && zoom) {
    $("#zoom-out").click();
  } else if (event.key === "?") {
    $("#shortcuts").showModal();
  }
});

const field = createField($("#field"), { onOpen: showDetail, onZoom: zoomTo });

filters.addEventListener("submit", (event) => event.preventDefault());
filters.addEventListener("change", (event) => {
  if (event.target.name === "period") zoom = null;
  choose();
});
$("#zoom-out").addEventListener("click", () => {
  zoom = null;
  view.offset = 0;
  load();
});
$("#status").addEventListener("change", (event) => {
  Object.assign(view, { status: event.target.value, category: "", offset: 0 });
  load({ onlyRuns: true });
});
$("#clear-category").addEventListener("click", () => {
  Object.assign(view, { category: "", offset: 0 });
  load({ onlyRuns: true });
});
let typing;
$("#search").addEventListener("input", (event) => {
  clearTimeout(typing);
  typing = setTimeout(() => {
    Object.assign(view, { search: event.target.value.trim(), offset: 0 });
    load({ onlyRuns: true });
  }, SEARCH_PAUSE_MS);
});
for (const button of document.querySelectorAll("[data-sort]")) {
  button.addEventListener("click", () => {
    const { sort } = button.dataset;
    Object.assign(view, { sort, descending: view.sort === sort ? !view.descending : true, offset: 0 });
    load({ onlyRuns: true });
  });
}
for (const [id, step] of [["#previous", -PAGE_SIZE], ["#next", PAGE_SIZE]]) {
  $(id).addEventListener("click", () => {
    view.offset = Math.max(0, view.offset + step);
    load({ onlyRuns: true });
  });
}
for (const box of [dialog, $("#shortcuts")]) {
  box.addEventListener("click", (event) => {
    if (event.target === box) box.close();
  });
}
let resizing;
addEventListener("resize", () => {
  clearTimeout(resizing);
  resizing = setTimeout(() => {
    if (!overview) return;
    drawCharts();
    field.resize();
  }, 150);
});
function refresh() {
  if (!document.hidden && !dialog.open) load();
}
setInterval(refresh, REFRESH_MS);
recall();
load();
