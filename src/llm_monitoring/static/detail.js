/* The panel with the steps of one run. */
import { count, duration, el, statusLabel, usd, when } from "./format.js";

const PROBLEM_INCOMPLETE = "The run stopped sending steps and never reported a result. The process probably died.";

/** Steps in the order they started, each under its parent, with how deep it is. */
export function nest(steps) {
  const known = new Map(steps.map((step) => [step.id, step]));
  const depth = (step) => {
    let level = 0;
    const seen = new Set([step.id]);
    for (let parent = known.get(step.parent_id); parent && !parent.is_root && !seen.has(parent.id); parent = known.get(parent.parent_id)) {
      seen.add(parent.id);
      level += 1;
    }
    return level;
  };
  return steps.filter((step) => !step.is_root).map((step) => ({ ...step, depth: depth(step) }));
}

/** One sentence on where the time went, or null when no single step stands out. */
export function slowest(steps, latency) {
  const parents = new Set(steps.map((step) => step.parent_id));
  const leaves = steps.filter((step) => step.end !== null && !parents.has(step.id));
  if (!latency || leaves.length < 2) return null;
  const longest = leaves.reduce((a, b) => (b.end - b.start > a.end - a.start ? b : a));
  const share = (longest.end - longest.start) / latency;
  return share >= 0.3 && share <= 1 ? `${longest.name || longest.type.toLowerCase()} took ${Math.round(share * 100)}% of the time.` : null;
}

export function fillDetail(dialog, run, { before, after }) {
  const button = (text, action, props = {}) => {
    const node = el("button", { type: "button", ...props }, text);
    node.addEventListener("click", action ?? (() => {}));
    return node;
  };
  const copy = button("Copy run ID", async () => {
    try {
      await navigator.clipboard.writeText(run.id);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Select the ID below to copy it";
    }
  });
  const fact = (label, value) => (value ? el("div", {}, el("dt", {}, label), el("dd", {}, value)) : null);
  const steps = nest(run.steps);
  const begin = Math.min(run.start, ...run.steps.map((step) => step.start));
  const finish = Math.max(run.start + (run.latency ?? 0), ...run.steps.map((step) => step.end ?? step.start));
  const length = Math.max(finish - begin, 0.001);
  const problem = run.category === "incomplete" ? PROBLEM_INCOMPLETE : run.message;
  const insight = slowest(steps, run.latency);

  dialog.replaceChildren(...[
    el("div", { className: "top" },
      el("div", { className: "actions" },
        button("Previous run", before, { disabled: !before, className: "before" }), button("Next run", after, { disabled: !after, className: "after" }),
        button("Close", () => dialog.close(), { className: "close" })),
      el("h2", { id: "detail-title" }, run.workflow),
      el("p", {}, `${when(run.start)}, ${run.environment}`),
      el("dl", {},
        fact("Status", statusLabel(run)), fact("Latency", duration(run.latency)), fact("Cost", usd(run.cost) + (run.uncosted_calls ? " +" : "")),
        fact("Tokens", count(run.tokens)), fact("User", run.user_id), fact("Session", run.session_id))),
    problem ? el("p", { className: run.status === "failed" ? "problem failed" : "problem" }, problem) : null,
    el("div", { className: "steps-top" }, el("h3", {}, "Steps"), insight ? el("p", {}, insight) : null),
    el("div", { className: "scale", ariaHidden: "true" }, ...[0, 0.25, 0.5, 0.75, 1].map((share) => el("span", {}, share ? duration(length * share) : "0"))),
    ...steps.map((step, index) => {
      const bar = el("i");
      bar.style.animationDelay = `${Math.min(index * 40, 600)}ms`;
      bar.style.left = `${((step.start - begin) / length) * 100}%`;
      bar.style.width = `${(((step.end ?? step.start) - step.start) / length) * 100}%`;
      const call = ["GENERATION", "EMBEDDING"].includes(step.type);
      const failed = step.level === "ERROR";
      const facts = [
        step.model,
        step.end === null ? "not finished" : duration(step.end - step.start),
        step.first_token_seconds === null ? null : `first token ${duration(step.first_token_seconds)}`,
        call && step.tokens ? `${count(step.tokens)} tokens` : null,
        step.uncosted ? "not priced" : call ? usd(step.cost) : null,
      ].filter(Boolean).join(", ");
      const node = el("div", { className: `step${call ? " call" : ""}${failed ? " error" : ""}` },
        el("div", { className: "line" },
          el("span", {}, step.name || step.type.toLowerCase(), failed ? el("span", { className: "flag" }, " failed") : null),
          el("span", { className: "quiet" }, facts)),
        el("div", { className: "track" }, bar),
        step.message ? el("p", { className: "quiet" }, step.message) : null);
      node.style.setProperty("--depth", Math.min(step.depth, 6));
      return node;
    }),
    steps.length ? null : el("p", { className: "empty" }, "This run reported no steps."),
    el("div", { className: "bottom" }, copy,
      run.langfuse_url ? el("a", { href: run.langfuse_url, target: "_blank", rel: "noopener" }, "Open in Langfuse for prompts and answers") : null,
      el("p", { className: "id" }, run.id)),
  ].filter(Boolean));
}
