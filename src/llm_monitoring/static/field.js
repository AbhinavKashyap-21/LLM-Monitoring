/* The field: every run as a dot. Across is time, up is latency on a log scale, size is cost.
   On the right, sharing the latency scale, is how many runs took how long. */
import { $, bucketLabel, count, duration, el, statusLabel, usd, when } from "./format.js";

const LATENCY_TICKS = [0.01, 0.1, 1, 10, 60, 600, 3600, 36_000];
const SHORTEST_ZOOM = 600;
const MOVE_MS = 650;
const STAGGER_MS = 550;
const BINS = 32;
const SPREAD_WIDTH = 150;
const COLORS = ["--page", "--line", "--quiet", "--runs", "--fail", "--latency-ink"];

export function createField(holder, { onOpen, onZoom }) {
  const canvas = el("canvas", { role: "img" });
  const ring = el("div", { className: "ring", hidden: true });
  const range = el("div", { className: "range", hidden: true });
  const pulse = el("div", { className: "pulse", hidden: true });
  const tooltip = el("div", { className: "tooltip", hidden: true });
  holder.replaceChildren(canvas, range, pulse, ring, tooltip);

  let data = null;
  let dots = [];
  let plot = null;
  let dragFrom = null;
  let bins = [];
  let leaving = []; // dots of the last choice that are not in this one
  let moving = 0; // the animation frame under way
  const calm = matchMedia("(prefers-reduced-motion: reduce)");

  function arrange() {
    const { points, since, until, costScale } = data;
    const width = holder.clientWidth;
    const height = holder.clientHeight;
    const spread = width > 760 ? SPREAD_WIDTH : 0;
    plot = { left: 58, right: width - 10 - (spread && spread + 24), spread, top: 14, bottom: height - 30, width, height };
    const latencies = points.map((point) => Math.max(point.latency, 0.001));
    const low = Math.log(latencies.reduce((a, b) => Math.min(a, b), 1) * 0.8);
    const high = Math.log(latencies.reduce((a, b) => Math.max(a, b), 10) * 1.25);
    plot.x = (time) => plot.left + ((time - since) / (until - since)) * (plot.right - plot.left);
    plot.y = (latency) => plot.bottom - ((Math.log(latency) - low) / (high - low)) * (plot.bottom - plot.top);
    plot.time = (x) => since + ((Math.min(plot.right, Math.max(plot.left, x)) - plot.left) / (plot.right - plot.left)) * (until - since);
    plot.ticks = LATENCY_TICKS.filter((tick) => Math.log(tick) > low && Math.log(tick) < high);
    // Busy periods and small screens get smaller dots, so that they stay apart.
    const largest = Math.max(4, Math.min(15, Math.sqrt(((plot.right - plot.left) * (plot.bottom - plot.top)) / Math.max(points.length, 1)) * 0.55));
    dots = points.map((point, index) => ({
      point,
      x: plot.x(point.start),
      y: plot.y(latencies[index]),
      r: Math.max(point.status === "failed" ? 3 : 1.8, Math.min(largest * 1.5, largest * Math.sqrt(point.cost / (costScale || 1)))),
    }));
    bins = Array.from({ length: BINS }, () => ({ failed: 0, others: 0 }));
    points.forEach((point, index) => {
      const place = (Math.log(latencies[index]) - low) / (high - low);
      bins[Math.min(BINS - 1, Math.max(0, Math.floor(place * BINS)))][point.status === "failed" ? "failed" : "others"] += 1;
    });
    // Failures go on top.
    dots.sort((a, b) => (a.point.status === "failed") - (b.point.status === "failed"));
  }

  /** Draw everything as it is `elapsed` milliseconds into the motion. */
  function paint(elapsed = Infinity) {
    const ratio = devicePixelRatio || 1;
    if (canvas.width !== Math.round(plot.width * ratio) || canvas.height !== Math.round(plot.height * ratio)) {
      canvas.width = Math.round(plot.width * ratio);
      canvas.height = Math.round(plot.height * ratio);
    }
    const pen = canvas.getContext("2d");
    const style = getComputedStyle(holder);
    const colors = Object.fromEntries(COLORS.map((name) => [name, style.getPropertyValue(name).trim()]));
    const color = (name) => colors[name];
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, plot.width, plot.height);
    pen.font = `13px ${style.fontFamily}`;
    pen.textBaseline = "middle";
    paintAxes(pen, color);
    paintSpread(pen, color, calmShare(elapsed, 0));

    for (const dot of leaving) {
      const left = 1 - calmShare(elapsed, 0, MOVE_MS / 2);
      if (left > 0) paintDot(pen, color, dot, dot.x, dot.y, dot.r * left);
    }
    for (const dot of dots) {
      const share = calmShare(elapsed, dot.delay ?? 0);
      if (!share) continue;
      const from = dot.from ?? { x: dot.x, y: dot.y, r: 0 };
      paintDot(pen, color, dot, from.x + (dot.x - from.x) * share, from.y + (dot.y - from.y) * share, from.r + (dot.r - from.r) * share);
    }
  }

  const calmShare = (elapsed, delay, length = MOVE_MS) => 1 - (1 - Math.min(1, Math.max(0, (elapsed - delay) / length))) ** 3;

  function paintAxes(pen, color) {
    pen.strokeStyle = color("--line");
    pen.fillStyle = color("--quiet");
    pen.textAlign = "right";
    for (const tick of plot.ticks) {
      const y = Math.round(plot.y(tick)) + 0.5;
      pen.beginPath();
      pen.moveTo(plot.left, y);
      pen.lineTo(plot.right, y);
      pen.stroke();
      pen.fillText(duration(tick).replace(".0", "").replace(" 0 s", "").replace(" 0 min", ""), plot.left - 10, y);
    }
    pen.textAlign = "center";
    const { series, since, until } = data;
    const every = Math.ceil(series.length / Math.max(2, Math.floor((plot.right - plot.left) / 90)));
    for (let index = 0; index < series.length; index += every) {
      const x = plot.x(series[index].start);
      if (x < plot.left - 1 || x > plot.right - 24) continue;
      pen.fillText(bucketLabel(series[index].start, until - since), Math.max(x, plot.left + 20), plot.height - 12);
    }
  }

  function paintSpread(pen, color, share) {
    if (!plot.spread) return;
    const left = plot.right + 24;
    const most = Math.max(...bins.map((bin) => bin.failed + bin.others), 1);
    const height = (plot.bottom - plot.top) / BINS;
    bins.forEach((bin, index) => {
      const y = plot.bottom - (index + 1) * height + 1;
      const failed = (bin.failed / most) * plot.spread * share;
      const others = (bin.others / most) * plot.spread * share;
      pen.fillStyle = color("--fail");
      pen.fillRect(left, y, failed, height - 2);
      pen.fillStyle = color("--runs");
      pen.fillRect(left + failed + (failed && others ? 1 : 0), y, others, height - 2);
    });
    // Where half and 95% of the runs lie, across both parts.
    pen.textAlign = "right";
    pen.setLineDash([3, 4]);
    pen.strokeStyle = color("--latency-ink");
    for (const [value, label] of [[data.median, "half"], [data.p95, "95%"]]) {
      if (!value) continue;
      const y = Math.round(plot.y(Math.max(value, 0.001))) + 0.5;
      pen.beginPath();
      pen.moveTo(plot.left, y);
      pen.lineTo(left + plot.spread, y);
      pen.stroke();
      const text = `${label} under ${duration(value)}`;
      const width = pen.measureText(text).width;
      pen.fillStyle = color("--page");
      pen.fillRect(left + plot.spread - width - 8, y - 19, width + 8, 17);
      pen.fillStyle = color("--latency-ink");
      pen.fillText(text, left + plot.spread - 4, y - 10);
    }
    pen.setLineDash([]);
  }

  function paintDot(pen, color, { point }, x, y, r) {
    if (r <= 0) return;
    pen.beginPath();
    pen.arc(x, y, r, 0, 2 * Math.PI);
    if (point.status === "cancelled") {
      pen.strokeStyle = color("--quiet");
      pen.stroke();
      return;
    }
    const failed = point.status === "failed";
    // Overlapping runs add up to a brighter spot.
    pen.globalCompositeOperation = failed ? "source-over" : "lighter";
    pen.globalAlpha = failed ? 1 : 0.52;
    pen.fillStyle = color(failed ? "--fail" : "--runs");
    pen.fill();
    if (failed) {
      pen.globalAlpha = 0.22;
      pen.beginPath();
      pen.arc(x, y, r + 5, 0, 2 * Math.PI);
      pen.fill();
    }
    pen.globalAlpha = 1;
    pen.globalCompositeOperation = "source-over";
  }

  /** Move every dot from where it was. New ones grow in, from left to right the first time. */
  function move(before) {
    cancelAnimationFrame(moving);
    if (calm.matches) return paint();
    const first = !before.size;
    const now = new Set(dots.map((dot) => dot.point.id));
    leaving = [...before.values()].filter((dot) => !now.has(dot.point.id));
    for (const dot of dots) {
      dot.from = before.get(dot.point.id);
      dot.delay = first ? ((dot.x - plot.left) / (plot.right - plot.left)) * STAGGER_MS : dot.from ? 0 : MOVE_MS / 3;
    }
    const begin = performance.now();
    const length = MOVE_MS + (first ? STAGGER_MS : MOVE_MS / 3);
    const frame = (time) => {
      const elapsed = Math.max(0, time - begin);
      paint(elapsed);
      if (elapsed < length) moving = requestAnimationFrame(frame);
      else leaving = [];
    };
    moving = requestAnimationFrame(frame);
  }

  /** A slow pulse marks the latest failure. */
  function markLatest() {
    const latest = dots.filter((dot) => dot.point.status === "failed").reduce((a, b) => (!a || b.point.start > a.point.start ? b : a), null);
    pulse.hidden = !latest;
    if (latest) Object.assign(pulse.style, { left: `${latest.x}px`, top: `${latest.y}px` });
  }

  function nearest(x, y) {
    let best = null;
    let least = Infinity;
    for (const dot of dots) {
      const distance = Math.hypot(dot.x - x, dot.y - y) - dot.r;
      if (distance <= 12 && distance <= least) [best, least] = [dot, distance];
    }
    return best;
  }

  const place = (event) => {
    const box = canvas.getBoundingClientRect();
    return [event.clientX - box.left, event.clientY - box.top];
  };
  function unmark() {
    ring.hidden = tooltip.hidden = true;
    canvas.style.cursor = "crosshair";
  }
  function mark({ point, x, y, r }) {
    const size = 2 * r + 10;
    Object.assign(ring.style, { left: `${x - size / 2}px`, top: `${y - size / 2}px`, width: `${size}px`, height: `${size}px` });
    tooltip.replaceChildren(
      el("b", {}, point.workflow), el("div", {}, statusLabel(point)),
      el("div", {}, `${duration(point.latency)}, ${usd(point.cost)}`), el("div", { className: "quiet" }, when(point.start)));
    ring.hidden = tooltip.hidden = false;
    canvas.style.cursor = "pointer";
    const left = x + r + 14 + tooltip.offsetWidth > plot.width ? x - r - 14 - tooltip.offsetWidth : x + r + 14;
    const top = Math.min(plot.height - tooltip.offsetHeight, Math.max(0, y - tooltip.offsetHeight / 2));
    Object.assign(tooltip.style, { left: `${Math.max(0, left)}px`, top: `${top}px` });
  }

  canvas.addEventListener("pointerdown", (event) => {
    if (event.button) return;
    dragFrom = place(event)[0];
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!data) return;
    const [x, y] = place(event);
    if (dragFrom !== null && Math.abs(x - dragFrom) > 6) {
      unmark();
      const [from, to] = [dragFrom, x].sort((a, b) => a - b).map((edge) => plot.x(plot.time(edge)));
      Object.assign(range.style, { left: `${from}px`, width: `${to - from}px` });
      range.hidden = false;
      return;
    }
    const dot = nearest(x, y);
    if (dot) mark(dot);
    else unmark();
  });
  canvas.addEventListener("pointerup", (event) => {
    if (dragFrom === null || !data) return;
    const [x, y] = place(event);
    const start = dragFrom;
    dragFrom = null;
    range.hidden = true;
    if (Math.abs(x - start) <= 6) {
      const dot = nearest(x, y);
      if (dot) onOpen(dot.point.id);
      return;
    }
    let [since, until] = [plot.time(start), plot.time(x)].sort((a, b) => a - b);
    if (until - since < SHORTEST_ZOOM) {
      since = Math.max(data.since, (since + until - SHORTEST_ZOOM) / 2);
      until = Math.min(data.until, since + SHORTEST_ZOOM);
    }
    onZoom(since, until);
  });
  canvas.addEventListener("pointercancel", () => {
    dragFrom = null;
    range.hidden = true;
    unmark();
  });
  canvas.addEventListener("pointerleave", () => dragFrom === null && unmark());

  function show(next) {
    const before = new Map(dots.map((dot) => [dot.point.id, dot]));
    data = next;
    unmark();
    arrange();
    markLatest();
    const { points, timed, total } = data;
    canvas.setAttribute("aria-label", `${count(points.length)} runs plotted by start time and latency. The table of runs below lists the same runs.`);
    const notes = [];
    if (points.length < timed) notes.push(`${count(points.length)} of ${count(timed)} drawn, failures first`);
    if (timed < total) notes.push(`${count(total - timed)} without an end not drawn`);
    $("#field-note").textContent = ["Larger dots cost more", ...notes].join(". ");
    move(before);
  }

  const redraw = () => {
    if (!data) return;
    cancelAnimationFrame(moving);
    unmark();
    arrange();
    markLatest();
    paint();
  };
  // The canvas draws its labels again once the web font is there.
  document.fonts?.ready.then(() => data && !moving && paint());
  return { show, resize: redraw };
}
