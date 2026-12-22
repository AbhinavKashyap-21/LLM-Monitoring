/* The charts over time. They share one cursor: pointing at one shows the same moment in all of them. */
import { bucketLabel, el, plural, svg } from "./format.js";

const HEIGHT = 200;
const drawn = new Map();

export function niceTicks(highest, whole) {
  if (!highest) return [0, 1];
  const rough = highest / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  let step = [1, 2, 2.5, 5, 10].map((factor) => factor * power).find((candidate) => candidate >= rough * 0.999);
  if (whole) step = Math.max(1, Math.ceil(step));
  return Array.from({ length: Math.ceil(highest / step - 1e-9) + 1 }, (_, index) => index * step);
}

const pointAll = (index) => drawn.forEach((chart) => chart.point(index));
const leaveAll = () => drawn.forEach((chart) => chart.leave());

function swatch(color) {
  const mark = el("i");
  mark.style.background = color;
  return mark;
}

export function table(headings, rows) {
  if (!rows.length) return el("p", { className: "empty" }, "No data in this period");
  const cell = (tag) => (content, index) => el(tag, { className: index ? "number" : "" }, content);
  return el("table", {},
    el("thead", {}, el("tr", {}, ...headings.map(cell("th")))),
    el("tbody", {}, ...rows.map((row) => el("tr", {}, ...row.map(cell("td"))))));
}

/**
 * Draw stacked bars, or lines with `asLines`, for the buckets of the overview.
 * With `onPick`, clicking a bucket calls it with the bucket's start and end.
 */
export function drawChart(holder, buckets, lines, { format, asLines = false, whole = false, label, since, until, onPick, animate = false }) {
  const opened = holder.querySelector("details")?.open;
  const totals = buckets.map((bucket) => lines.map((line) => line.value(bucket) ?? 0));
  const highest = Math.max(...totals.map((values) => (asLines ? Math.max(...values) : values.reduce((a, b) => a + b, 0))));
  if (!highest) {
    drawn.delete(holder);
    holder.replaceChildren(el("p", { className: "empty" }, "No data in this period"));
    return;
  }

  const width = Math.max(240, holder.clientWidth);
  const ticks = niceTicks(highest, whole);
  const tickLabel = (tick) => (tick ? format(tick).replace(/(\.\d*?)0+(?=\D|$)/, "$1").replace(/\.(?=\D|$)/, "").replace(" min 0 s", " min") : "0");
  const plot = { left: 14 + 7 * Math.max(...ticks.map((tick) => tickLabel(tick).length)), right: width - 4, top: 10, bottom: HEIGHT - 26 };
  const slot = (plot.right - plot.left) / buckets.length;
  const x = (index) => plot.left + slot * (index + 0.5);
  const y = (value) => plot.bottom - (value / ticks.at(-1)) * (plot.bottom - plot.top);
  const drawing = svg("svg", { viewBox: `0 0 ${width} ${HEIGHT}`, height: HEIGHT, role: "img", "aria-label": `${label}. Use the arrow keys to read values.`, tabindex: 0 });
  if (onPick) drawing.classList.add("pickable");
  if (animate) drawing.classList.add("animate");

  for (const tick of ticks) {
    drawing.append(svg("line", { x1: plot.left, x2: plot.right, y1: y(tick), y2: y(tick), stroke: "var(--line)" }));
    drawing.append(svg("text", { x: plot.left - 8, y: y(tick) + 4, "text-anchor": "end" }, tickLabel(tick)));
  }
  const every = Math.ceil(buckets.length / Math.max(2, Math.floor((plot.right - plot.left) / 72)));
  for (let index = 0; index < buckets.length; index += every) {
    drawing.append(svg("text", { x: x(index), y: HEIGHT - 6, "text-anchor": "middle" }, bucketLabel(buckets[index].start, until - since)));
  }

  if (asLines) drawLines(drawing, buckets, lines, x, y);
  else drawBars(drawing, buckets, lines, x, y, Math.min(28, Math.max(1, slot - 2)));

  const cursor = svg("line", { y1: plot.top, y2: plot.bottom, stroke: "var(--ink)", visibility: "hidden" });
  drawing.append(cursor);
  const tooltip = el("div", { className: "tooltip", hidden: true });
  const frame = el("div", { className: "plot" }, drawing, tooltip);
  let current = null;

  const point = (index) => {
    current = Math.min(buckets.length - 1, Math.max(0, index));
    const bucket = buckets[current];
    cursor.setAttribute("x1", x(current));
    cursor.setAttribute("x2", x(current));
    cursor.setAttribute("visibility", "visible");
    tooltip.replaceChildren(
      el("b", {}, bucketLabel(bucket.start, until - since, true)),
      ...lines.map((line) => el("div", {}, swatch(line.color), `${line.name} ${format(line.value(bucket))}`)),
      el("div", { className: "quiet" }, plural(bucket.runs, "run")),
    );
    tooltip.hidden = false;
    const position = x(current) * (frame.clientWidth / width);
    const toLeft = position + tooltip.offsetWidth + 14 > frame.clientWidth;
    tooltip.style.left = `${Math.max(0, toLeft ? position - tooltip.offsetWidth - 10 : position + 10)}px`;
  };
  const leave = () => {
    current = null;
    tooltip.hidden = true;
    cursor.setAttribute("visibility", "hidden");
  };
  const pick = (index) => onPick?.(Math.max(since, buckets[index].start), Math.min(until, buckets[index + 1]?.start ?? until));
  const under = (event) => {
    const box = drawing.getBoundingClientRect();
    const index = Math.floor(((event.clientX - box.left) * (width / box.width) - plot.left) / slot);
    return Math.min(buckets.length - 1, Math.max(0, index));
  };
  drawing.addEventListener("pointermove", (event) => pointAll(under(event)));
  drawing.addEventListener("pointerleave", leaveAll);
  drawing.addEventListener("blur", leaveAll);
  drawing.addEventListener("click", (event) => pick(under(event)));
  drawing.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && current !== null) return pick(current);
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!move) return;
    event.preventDefault();
    pointAll(current === null ? (move > 0 ? 0 : buckets.length - 1) : current + move);
  });

  const legend = el("div", { className: "legend" }, ...(lines.length > 1 ? lines.map((line) => el("span", {}, swatch(line.color), line.name)) : []));
  const values = table(["Start", ...lines.map((line) => line.name)],
    buckets.map((bucket) => [bucketLabel(bucket.start, until - since, true), ...lines.map((line) => format(line.value(bucket)))]));
  holder.replaceChildren(legend, frame, el("details", { open: Boolean(opened) }, el("summary", {}, "Show as a table"), el("div", { className: "scroll" }, values)));
  drawn.set(holder, { point, leave });
}

function drawLines(drawing, buckets, lines, x, y) {
  // The space between the first and the last line is the spread, drawn one stretch without gaps at a time.
  const [upper, lower] = [lines[0], lines.at(-1)];
  let stretch = [];
  const closeStretch = () => {
    if (stretch.length > 1) {
      const top = stretch.map((index) => `${x(index)} ${y(upper.value(buckets[index]))}`);
      const bottom = stretch.map((index) => `${x(index)} ${y(lower.value(buckets[index]))}`).reverse();
      drawing.append(svg("path", { d: `M${[...top, ...bottom].join("L")}z`, class: "appear", fill: upper.color, opacity: 0.16 }));
    }
    stretch = [];
  };
  buckets.forEach((bucket, index) => (upper.value(bucket) === null ? closeStretch() : stretch.push(index)));
  closeStretch();

  for (const line of lines) {
    let path = "";
    let inside = false;
    buckets.forEach((bucket, index) => {
      const value = line.value(bucket);
      if (value === null) return void (inside = false);
      const alone = !inside && (index + 1 === buckets.length || line.value(buckets[index + 1]) === null);
      if (alone) drawing.append(svg("circle", { cx: x(index), cy: y(value), r: 3, fill: line.color }));
      path += `${inside ? "L" : "M"}${x(index)} ${y(value)}`;
      inside = true;
    });
    drawing.append(svg("path", { d: path, class: "trace", pathLength: 1, fill: "none", stroke: line.color, "stroke-width": 2, "stroke-linejoin": "round" }));
  }
}

function drawBars(drawing, buckets, lines, x, y, barWidth) {
  buckets.forEach((bucket, index) => {
    const bar = svg("g", { class: "grow" });
    bar.style.animationDelay = `${(index / buckets.length) * 350}ms`;
    drawing.append(bar);
    let base = 0;
    const parts = lines.map((line) => ({ line, value: line.value(bucket) })).filter((part) => part.value > 0);
    parts.forEach(({ line, value }, position) => {
      const gap = position ? 2 : 0;
      const height = Math.max(1, y(base) - y(base + value) - gap);
      const left = x(index) - barWidth / 2;
      const top = y(base) - gap - height;
      const radius = position === parts.length - 1 ? Math.min(4, barWidth / 2, height) : 0;
      bar.append(svg("path", {
        fill: line.color,
        d: `M${left} ${top + height}V${top + radius}q0 ${-radius} ${radius} ${-radius}h${barWidth - 2 * radius}q${radius} 0 ${radius} ${radius}V${top + height}z`,
      }));
      base += value;
    });
  });
}

/** A small line without axes, for showing the direction next to a figure. */
export function sparkline(values, color, animate) {
  const known = values.map((value, index) => [index, value]).filter(([, value]) => value !== null);
  const highest = Math.max(...known.map(([, value]) => value), 0);
  const drawing = svg("svg", { class: `spark${animate ? " animate" : ""}`, viewBox: "0 0 100 28", preserveAspectRatio: "none", "aria-hidden": "true" });
  if (known.length < 2 || !highest) return drawing;
  const points = known.map(([index, value]) => `${((index / (values.length - 1)) * 100).toFixed(2)} ${(26 - (value / highest) * 23).toFixed(2)}`);
  drawing.append(
    svg("path", { d: `M${points[0].split(" ")[0]} 28L${points.join("L")}L${points.at(-1).split(" ")[0]} 28z`, fill: color, opacity: 0.18 }),
    svg("path", { d: `M${points.join("L")}`, fill: "none", stroke: color, "stroke-width": 1.75, "vector-effect": "non-scaling-stroke", "stroke-linejoin": "round" }),
  );
  return drawing;
}
