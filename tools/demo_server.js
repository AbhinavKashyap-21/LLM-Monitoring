/* Stands in for the service in the published demo page, which has no server.
   It answers the same addresses from runs.json and steps.json, with the calculations of metrics.py. */
const HOUR = 3600;
const DAY = 24 * HOUR;
const LENGTHS = { "1h": HOUR, "24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY };
const loadFile = window.fetch.bind(window);

async function file(name) {
  const response = await loadFile(name);
  if (!response.ok) throw new Error(`${name} did not load (${response.status})`);
  return response.json();
}
const runsFile = file("runs.json");
const factsFile = file("facts.json");
let stepsFile = null; // large, so it is loaded when the first run is opened

const total = (rows, value) => rows.reduce((sum, row) => sum + value(row), 0);

function percentile(values, fraction) {
  if (!values.length) return null;
  const ordered = [...values].sort((a, b) => a - b);
  const position = (ordered.length - 1) * fraction;
  const low = Math.floor(position);
  const high = Math.min(low + 1, ordered.length - 1);
  return ordered[low] + (ordered[high] - ordered[low]) * (position - low);
}

function summarise(rows) {
  const number = (status) => rows.filter((run) => run.status === status).length;
  const [succeeded, failed, cancelled, running] = ["succeeded", "failed", "cancelled", "running"].map(number);
  const cost = total(rows, (run) => run.cost);
  const latencies = rows.filter((run) => ["succeeded", "failed"].includes(run.status) && run.latency !== null).map((run) => run.latency);
  return {
    runs: rows.length, succeeded, failed, cancelled, running,
    failure_rate: succeeded + failed ? failed / (succeeded + failed) : null,
    cost,
    cost_per_run: rows.length ? cost / rows.length : null,
    cost_p95: percentile(rows.map((run) => run.cost), 0.95),
    latency_p50: percentile(latencies, 0.5),
    latency_p95: percentile(latencies, 0.95),
    tokens: total(rows, (run) => run.tokens),
    uncosted_calls: total(rows, (run) => run.uncosted_calls),
    uncosted_runs: rows.filter((run) => run.uncosted_calls).length,
  };
}

function bucketStarts(since, until) {
  const starts = [];
  if (until - since > 48 * HOUR) {
    const day = new Date(since * 1000);
    day.setHours(0, 0, 0, 0);
    for (; day / 1000 < until; day.setDate(day.getDate() + 1)) starts.push(day / 1000);
    return starts;
  }
  const step = until - since > 2 * HOUR ? HOUR : 300;
  const local = new Date(Math.floor(since) * 1000);
  for (let start = Math.floor(since) - ((local.getMinutes() * 60 + local.getSeconds()) % step); start < until; start += step) starts.push(start);
  return starts;
}

function groups(rows, name) {
  const found = new Map();
  for (const row of rows) found.set(row[name], [...(found.get(row[name]) ?? []), row]);
  return [...found];
}

function models(rows) {
  const found = new Map();
  for (const [model, calls, failed, tokens, cost] of rows.flatMap((run) => run.models)) {
    const line = found.get(model) ?? { model, calls: 0, failed_calls: 0, tokens: 0, cost: 0 };
    line.calls += calls;
    line.failed_calls += failed;
    line.tokens += tokens;
    line.cost += cost;
    found.set(model, line);
  }
  return [...found.values()].sort((a, b) => b.cost - a.cost);
}

const highest = (rows, name) => rows.reduce((best, run) => (best && best[name] >= run[name] ? best : run), null);
const bucket = (rows) => ({
  ...summarise(rows),
  cost_by_workflow: Object.fromEntries(groups(rows, "workflow").map(([name, found]) => [name, total(found, (run) => run.cost)])),
});

function byUser(rows) {
  return groups(rows.filter((run) => run.user_id), "user_id").map(([user, found]) => ({
    user_id: user,
    runs: found.length,
    failed: found.filter((run) => run.status === "failed").length,
    cost: total(found, (run) => run.cost),
  })).sort((a, b) => b.cost - a.cost).slice(0, 5);
}

function byHour(rows) {
  const cells = new Map();
  for (const run of rows) {
    const local = new Date(run.start * 1000);
    const [day, hour] = [(local.getDay() + 6) % 7, local.getHours()];
    const cell = cells.get(day * 24 + hour) ?? { day, hour, runs: 0, failed: 0, cost: 0 };
    cell.runs += 1;
    cell.failed += run.status === "failed" ? 1 : 0;
    cell.cost += run.cost;
    cells.set(day * 24 + hour, cell);
  }
  return [...cells].sort(([a], [b]) => a - b).map(([, cell]) => cell);
}

function commonErrors(failed) {
  const found = new Map();
  for (const { category, message, start } of failed) {
    if (!message) continue;
    const line = found.get(`${category} ${message}`) ?? { category, message, runs: 0, last: start };
    line.runs += 1;
    line.last = Math.max(line.last, start);
    found.set(`${category} ${message}`, line);
  }
  return [...found.values()].sort((a, b) => b.runs - a.runs || b.last - a.last).slice(0, 5);
}

async function answer(path, query) {
  const [runs, facts] = await Promise.all([runsFile, factsFile]);
  if (path.startsWith("runs/")) {
    const id = path.slice(5);
    stepsFile ??= file("steps.json");
    const line = (await stepsFile).find((entry) => entry.run === id);
    return { ...runs.find((run) => run.id === id), langfuse_url: null, steps: line?.steps ?? [] };
  }
  const now = facts.now;
  const until = query.until ? Number(query.until) : now;
  const since = query.since ? Number(query.since) : until - LENGTHS[query.period];
  const between = (from, to) => runs.filter((run) => run.start >= from && run.start < to
    && ["environment", "workflow"].every((name) => !query[name] || run[name] === query[name]));
  let rows = between(since, until);

  if (path === "overview") {
    const starts = bucketStarts(since, until);
    const failed = rows.filter((run) => run.status === "failed");
    return {
      now, since, until,
      summary: summarise(rows),
      previous: since - (until - since) < facts.complete_from ? null : summarise(between(since - (until - since), since)),
      series: starts.map((start, index) => ({ start, ...bucket(rows.filter((run) => run.start >= start && run.start < (starts[index + 1] ?? Infinity))) })),
      hours: byHour(rows),
      errors: commonErrors(failed),
      users: byUser(rows),
      highlights: {
        costliest: highest(rows.filter((run) => run.cost > 0), "cost"),
        slowest: highest(rows.filter((run) => ["succeeded", "failed"].includes(run.status) && run.latency !== null), "latency"),
        latest_failure: highest(failed, "start"),
      },
      failures: groups(failed, "category").map(([category, found]) => ({ category, runs: found.length })).sort((a, b) => b.runs - a.runs || (a.category < b.category ? -1 : 1)),
      workflows: groups(rows, "workflow").map(([workflow, found]) => ({ workflow, ...summarise(found) })).sort((a, b) => b.cost - a.cost),
      models: models(rows),
      filters: facts.filters,
      alerts: [], sync: { last: now, problem: null, first_read: false, read_until: null }, run_budget_usd: facts.run_budget_usd, demo: true, demo_label: true,
    };
  }
  if (path === "points") {
    const timed = rows.filter((run) => run.latency !== null);
    return { total: rows.length, timed: timed.length, points: timed };
  }
  const text = (query.search ?? "").trim().toLowerCase();
  rows = rows.filter((run) => (!query.status || run.status === query.status) && (!query.category || run.category === query.category)
    && (!text || [run.id, run.workflow, run.user_id, run.session_id, run.message].some((place) => place?.toLowerCase().includes(text))));
  const direction = query.descending === "true" ? -1 : 1;
  const { sort } = query;
  rows.sort((a, b) => (a[sort] === null) - (b[sort] === null) || direction * (a[sort] - b[sort] || (a.id < b.id ? -1 : 1)));
  return { total: rows.length, runs: rows.slice(Number(query.offset), Number(query.offset) + Number(query.limit)) };
}

// A page without a server has no file to offer.
addEventListener("DOMContentLoaded", () => (document.querySelector("#export").hidden = true));

window.fetch = async (address) => {
  const url = new URL(address, "https://demo.invalid/");
  const path = decodeURIComponent(url.pathname).replace("/api/", "");
  return new Response(JSON.stringify(await answer(path, Object.fromEntries(url.searchParams))));
};
