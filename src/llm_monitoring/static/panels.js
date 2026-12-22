/* The smaller panels: runs worth a look, the week by hour, common errors and users. */
import { bucketLabel, capital, count, duration, el, meter, plural, usd, when, words } from "./format.js";

const COUNT_MS = 700;
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const shown = new Map(); // the last value of each counted figure

/** Count from the figure's last value to `value`. */
export function countTo(node, name, value, format) {
  const from = shown.get(name) ?? 0;
  shown.set(name, value);
  node.textContent = format(value);
  if (value === null || from === value || calm.matches) return;
  const begin = performance.now();
  const frame = (now) => {
    const share = Math.min(1, Math.max(0, (now - begin) / COUNT_MS));
    node.textContent = format(share < 1 ? from + (value - from) * (1 - (1 - share) ** 3) : value);
    if (share < 1 && node.isConnected) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

export function showHighlights(holder, { costliest, slowest, latest_failure: failure }, onOpen) {
  const card = (metric, title, run, value, note) => {
    if (!run) return null;
    const node = el("button", { type: "button", className: `highlight ${metric}` },
      el("span", { className: "quiet" }, title), el("strong", {}, value), el("span", {}, run.workflow), el("span", { className: "quiet" }, note));
    node.addEventListener("click", () => onOpen(run.id));
    return node;
  };
  const cards = [
    card("cost", "Costliest run", costliest, costliest && usd(costliest.cost), costliest && `${count(costliest.tokens)} tokens, ${when(costliest.start)}`),
    card("latency", "Slowest run", slowest, slowest && duration(slowest.latency), slowest && `${plural(slowest.model_calls, "model call")}, ${when(slowest.start)}`),
    card("fail", "Latest failure", failure, failure && capital(words(failure.category)), failure && when(failure.start)),
  ].filter(Boolean);
  holder.hidden = !cards.length;
  holder.replaceChildren(...cards);
}

const HEAT = {
  runs: { color: "var(--runs)", most: "Busiest", format: (value) => plural(value, "run") },
  cost: { color: "var(--cost)", most: "Costliest", format: usd },
  failed: { color: "var(--fail)", most: "Most failures", format: (value) => `${count(value)} failed` },
};
// Monday to Sunday in the viewer's language. 5 January 2026 is a Monday.
const DAYS = Array.from({ length: 7 }, (_, day) => new Date(2026, 0, 5 + day).toLocaleDateString([], { weekday: "short" }));
const clock = (hour) => new Date(2026, 0, 5, hour).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** Draw the week by hour and return one sentence about it. */
export function showHeatmap(holder, { hours, since, until }, metric) {
  if (until - since <= 48 * 3600) {
    holder.replaceChildren(el("p", { className: "empty" }, "Choose 7 or 30 days to see which hours stand out."));
    return "";
  }
  const { color, most, format } = HEAT[metric];
  const top = hours.reduce((a, b) => (b[metric] > (a?.[metric] ?? 0) ? b : a), null);
  if (!holder.querySelector(".week")) {
    const cells = DAYS.flatMap((day, row) => [
      el("span", { className: "day" }, day),
      ...Array.from({ length: 24 }, (_, hour) => {
        const cell = el("i", { className: "cell" });
        cell.dataset.at = `${row}-${hour}`;
        cell.style.animationDelay = `${(row + hour) * 14}ms`;
        return cell;
      }),
    ]);
    const marks = Array.from({ length: 24 }, (_, hour) => el("span", { className: "hour" }, hour % 6 ? "" : clock(hour)));
    const tooltip = el("div", { className: "tooltip", hidden: true });
    const week = el("div", { className: "week", role: "img" }, ...cells, el("span"), ...marks);
    week.addEventListener("pointerover", ({ target }) => {
      tooltip.hidden = !target.dataset.text;
      if (tooltip.hidden) return;
      const [title, ...lines] = target.dataset.text.split("\n");
      tooltip.replaceChildren(el("b", {}, title), ...lines.map((line) => el("div", {}, line)));
      tooltip.style.left = `${Math.max(0, Math.min(holder.clientWidth - tooltip.offsetWidth, target.offsetLeft + target.offsetWidth / 2 - tooltip.offsetWidth / 2))}px`;
      tooltip.style.top = `${target.offsetTop - tooltip.offsetHeight - 6}px`;
    });
    week.addEventListener("pointerleave", () => (tooltip.hidden = true));
    holder.replaceChildren(week, tooltip);
  }
  const week = holder.querySelector(".week");
  week.style.setProperty("--heat", color);
  const found = new Map(hours.map((cell) => [`${cell.day}-${cell.hour}`, cell]));
  for (const cell of week.querySelectorAll(".cell")) {
    const [day, hour] = cell.dataset.at.split("-").map(Number);
    const data = found.get(cell.dataset.at) ?? { runs: 0, failed: 0, cost: 0 };
    // The lowest step is still visible, so that a quiet hour differs from an empty one.
    cell.style.setProperty("--share", data[metric] ? `${Math.round(18 + 82 * (data[metric] / top[metric]))}%` : "0%");
    cell.dataset.text = [`${DAYS[day]} ${clock(hour)}`, plural(data.runs, "run"), usd(data.cost), `${count(data.failed)} failed`].join("\n");
  }
  const tied = top && hours.filter((cell) => cell[metric] === top[metric]).length > 1;
  let finding = "Nothing to show in this period";
  if (top) finding = tied ? `At most ${format(top[metric])} in one hour` : `${most} on ${DAYS[top.day]} at ${clock(top.hour)}: ${format(top[metric])}`;
  week.setAttribute("aria-label", finding);
  return finding;
}

function rows(holder, lines, empty) {
  holder.replaceChildren(...(lines.length ? lines : [el("p", { className: "empty" }, empty)]));
}

export function showErrors(holder, errors, onPick) {
  rows(holder, errors.map((error) => {
    const row = el("button", { type: "button", className: "row", title: "Show these runs" },
      el("span", { className: "text" }, error.message), el("b", {}, count(error.runs)),
      el("span", { className: "quiet" }, `${capital(words(error.category))}, last on ${bucketLabel(error.last, 1, true)}`));
    row.addEventListener("click", () => onPick(error));
    return row;
  }), "No error messages in this period");
}

export function showModels(holder, models) {
  const top = models[0]?.cost ?? 0;
  rows(holder, models.map((model) => el("div", { className: "row still" },
    el("span", { className: "text", title: model.model }, model.model), el("b", {}, usd(model.cost)),
    meter(model.cost, top, "cost"),
    el("span", { className: "quiet" }, `${plural(model.calls, "call")}, ${count(model.failed_calls)} failed, ${count(model.tokens)} tokens`))),
  "No model calls in this period");
}

export function showUsers(holder, users, onPick) {
  const top = users[0]?.cost ?? 0;
  rows(holder, users.map((user) => {
    const row = el("button", { type: "button", className: "row", title: "Show these runs" },
      el("span", { className: "text" }, user.user_id), el("b", {}, usd(user.cost)),
      meter(user.cost, top, "cost"),
      el("span", { className: "quiet" }, plural(user.runs, "run") + (user.failed ? `, ${count(user.failed)} failed` : "")));
    row.addEventListener("click", () => onPick(user));
    return row;
  }), "No run in this period names a user");
}
