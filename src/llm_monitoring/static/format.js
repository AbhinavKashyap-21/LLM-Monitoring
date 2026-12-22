/* Building elements. Names and messages come from traces, so they are only ever set as text. */

export const $ = (selector) => document.querySelector(selector);

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

export function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

/** A thin bar showing `part` of `whole`; anything above the whole fills it. */
export function meter(part, whole, className = "") {
  const fill = el("i");
  fill.style.width = `${whole ? Math.min(100, (part / whole) * 100) : 0}%`;
  return el("span", { className: `meter ${className}`, ariaHidden: "true" }, fill);
}

/* Formatting */

export function usd(value) {
  if (value === null) return "–";
  if (value === 0) return "$0";
  if (value < 0.0001) return "<$0.0001";
  const digits = value < 0.01 ? 4 : value < 1 ? 3 : 2;
  return value.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function duration(seconds) {
  if (seconds === null) return "–";
  if (seconds < 0.9995) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 59.95) return `${seconds.toFixed(1)} s`;
  const whole = Math.round(seconds);
  if (whole < 3600) return `${Math.floor(whole / 60)} min ${whole % 60} s`;
  const minutes = Math.round(seconds / 60);
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export const count = (value) => value.toLocaleString("en-US", { notation: value >= 100_000 ? "compact" : "standard", maximumFractionDigits: 1 });
export const percent = (value) => (value === null ? "–" : `${(value * 100).toFixed(1)}%`);
export const plural = (number, word) => `${count(number)} ${word}${number === 1 ? "" : "s"}`;
export const words = (category) => category.replaceAll("_", " ");
export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);
export const when = (seconds, options = { dateStyle: "medium", timeStyle: "medium" }) => new Date(seconds * 1000).toLocaleString([], options);

/** The label of a chart bucket: a day in long periods, a time in short ones. */
export function bucketLabel(seconds, span, long = false) {
  if (span > 48 * 3600) return when(seconds, long ? { weekday: "short", day: "numeric", month: "short" } : { day: "numeric", month: "short" });
  return when(seconds, long ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });
}

export const statusLabel = (run) => el("span", { className: `status ${run.status}` }, capital(run.status) + (run.category ? `: ${words(run.category)}` : ""));
