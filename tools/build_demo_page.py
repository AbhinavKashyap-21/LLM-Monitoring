"""Build the demo page that opens without a server: python tools/build_demo_page.py FOLDER

It is the real page with invented runs. `demo_server.js` answers in place of the service.
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from llm_monitoring.config import Settings
from llm_monitoring.demo import DAY, demo_steps
from llm_monitoring.server import PAGE_FILES, STATIC, create_app
from llm_monitoring.store import Store

TITLE = "LLM runs (demo with invented data)"
DESCRIPTION = (
    "A monitoring dashboard for LLM application runs, shown with invented demo data. A black page with teal for runs,"
    " amber for cost, violet for latency and pink for failures. It plots every run by time, latency and cost, with charts,"
    " an hour-of-week heatmap and rankings below. A person filters, drags across the plot to zoom, searches runs and opens"
    " one to see its steps. It resembles an observability or APM dashboard."
)


def rounded(value):
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, list):
        return [rounded(item) for item in value]
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    return value


def write_lines(path, rows):
    lines = ",\n".join(json.dumps(rounded(row), separators=(",", ":")) for row in rows)
    path.write_text(f"[\n{lines}\n]\n", encoding="utf-8")


def build(folder, now):
    folder.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    with tempfile.TemporaryDirectory() as scratch:
        store = Store(f"{scratch}/demo.db")
        store.save_steps(demo_steps(now, days=60))
        store.set("last_sync", now)
        store.set("complete_from", now - 60 * DAY)
        client = TestClient(create_app(store, settings, demo=True, clock=lambda: now))
        runs, steps = [], []
        for since in (now - 60 * DAY, now - 30 * DAY):
            offset = 0
            while True:
                query = {"since": since, "until": since + 30 * DAY, "limit": 200, "offset": offset}
                body = client.get("/api/runs", params=query).json()
                runs += body["runs"]
                offset += len(body["runs"])
                if offset >= body["total"]:
                    break
        runs.sort(key=lambda run: run["start"])  # the order of the service
        for run in runs:
            usage = store.models(run["start"], run["start"] + 1e-6)
            run["models"] = [[m["model"], m["calls"], m["failed_calls"], m["tokens"], m["cost"]] for m in usage]
            if run["start"] >= now - 30 * DAY:  # older runs only serve the comparison
                steps.append({"run": run["id"], "steps": client.get(f"/api/runs/{run['id']}").json()["steps"]})
        facts = {"now": now, "complete_from": now - 60 * DAY, "filters": store.filters(), "run_budget_usd": settings.run_budget_usd}

    write_lines(folder / "runs.json", runs)
    write_lines(folder / "steps.json", steps)
    (folder / "facts.json").write_text(json.dumps(facts), encoding="utf-8")
    for name in [name for names in PAGE_FILES.values() for name in names]:
        shutil.copyfile(STATIC / name, folder / name)
    shutil.copyfile(Path(__file__).with_name("demo_server.js"), folder / "demo_server.js")
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    for old, new in (
        ("<title>LLM runs</title>", f'<title>{TITLE}</title>\n<meta name="claude:search" content="{DESCRIPTION}">'),
        ('<script type="module" src="dashboard.js">', '<script src="demo_server.js"></script>\n<script type="module" src="dashboard.js">'),
    ):
        if page.count(old) != 1:
            raise SystemExit(f"index.html no longer contains {old}")
        page = page.replace(old, new)
    (folder / "index.html").write_text(page, encoding="utf-8")


if __name__ == "__main__":
    build(Path(sys.argv[1]), time.time())
