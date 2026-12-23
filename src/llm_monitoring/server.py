"""Phase 5: the JSON API and the dashboard page."""
import csv
import io
import logging
import math
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, NamedTuple
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from . import alerts, metrics
from .categories import message_detail
from .metrics import DAY, HOUR

log = logging.getLogger("llm_monitoring")

STATIC = Path(__file__).parent / "static"
PERIODS = {"1h": HOUR, "24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY}
Period = Literal["1h", "24h", "7d", "30d"]
Status = Literal["succeeded", "failed", "cancelled", "running"]
Sort = Literal["start", "cost", "latency"]
PAGE_FILES = {
    "text/javascript": ("dashboard.js", "charts.js", "detail.js", "field.js", "format.js", "panels.js"),
    "text/css": ("dashboard.css",),
    "font/woff2": ("red-hat-display.woff2", "red-hat-text.woff2"),
}
MOST_POINTS = 4000
LONGEST = 31 * DAY
LONGEST_SEARCH = 500  # as long as the longest stored error message, which the page can search for


class Selection(NamedTuple):
    """The runs a request is about: a stretch of time, and optionally one environment and workflow."""

    since: float
    until: float
    environment: str | None
    workflow: str | None


def _time_zone(tz: str = "UTC"):
    try:
        return ZoneInfo(tz)
    except (KeyError, ValueError, OSError):
        raise HTTPException(422, f"Unknown time zone {tz!r}") from None


def _mentions(run, text):
    places = (run.id, run.workflow, run.user_id, run.session_id, run.message)
    return any(text in place.casefold() for place in places if place)


def _run_json(run, status, category, settings):
    return {
        "id": run.id,
        "workflow": run.workflow,
        "environment": run.environment,
        "user_id": run.user_id,
        "session_id": run.session_id,
        "start": run.start,
        "latency": run.latency,
        "status": status,
        "category": category,
        "message": message_detail(run.message) if status in ("failed", "cancelled") else None,
        "cost": run.cost,
        "over_budget": run.cost > settings.run_budget_usd,
        "tokens": run.tokens,
        "model_calls": run.model_calls,
        "failed_calls": run.failed_calls,
        "uncosted_calls": run.uncosted_calls,
    }


CSV_COLUMNS = (
    "id", "start", "workflow", "environment", "status", "category", "message", "latency", "cost",
    "uncosted_calls", "tokens", "model_calls", "failed_calls", "user_id", "session_id",
)


def _csv(rows, tz, settings):
    """The runs as a spreadsheet file, with start times on the viewer's clock."""
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        run = _run_json(*row, settings)
        run["start"] = datetime.fromtimestamp(run["start"], tz).isoformat(sep=" ", timespec="seconds")
        writer.writerow([_plain(run[name]) for name in CSV_COLUMNS])
    return "\ufeff" + text.getvalue()  # the mark tells Excel that the file is UTF-8


def _plain(value):
    """Names and messages come from traces, so a spreadsheet must not run them as formulas."""
    if isinstance(value, str) and value.lstrip()[:1] in ("=", "+", "-", "@"):
        return f"'{value}"
    return value


def create_app(store, settings, *, sync=None, send=None, langfuse_url=None, demo=False, demo_label=True, clock=time.time):
    """Build the app. With `sync`, a background thread keeps the store current and checks alerts."""
    stop = threading.Event()
    problem = {"sync": None}

    def work():
        while not stop.is_set():
            try:
                sync.run_once()
                problem["sync"] = None
            except Exception as exc:  # keep serving stored data; the next round tries again
                log.exception("Sync failed")
                problem["sync"] = type(exc).__name__
            if send:
                try:
                    alerts.check(store, settings, clock(), send)
                except Exception:
                    log.exception("Alert check failed")
            stop.wait(settings.sync_seconds)

    @asynccontextmanager
    async def lifespan(_):
        if sync:
            threading.Thread(target=work, name="sync", daemon=True).start()
        yield
        stop.set()

    basic = HTTPBasic(auto_error=False)

    def require_password(credentials: Annotated[HTTPBasicCredentials | None, Depends(basic)]):
        if not (settings.sign_in and settings.password):
            return
        given = credentials or HTTPBasicCredentials(username="", password="")
        name_ok = secrets.compare_digest(given.username.encode(), b"admin")
        password_ok = secrets.compare_digest(given.password.encode(), settings.password.encode())
        if not (name_ok and password_ok):
            raise HTTPException(401, "Sign in", {"WWW-Authenticate": "Basic"})

    app = FastAPI(title="LLM monitoring", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    private = [Depends(require_password)]

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline';"
            " font-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none';"
            " frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"  # search engines must not list a dashboard without a sign-in
        response.headers["Cache-Control"] = "no-store"
        return response

    def selection(
        period: Period = "24h",
        since: float | None = None,
        until: float | None = None,
        environment: str | None = None,
        workflow: str | None = None,
    ):
        """`since` and `until` pick an exact stretch of time and replace `period`."""
        if since is None and until is None:
            until = clock()
            since = until - PERIODS[period]
        elif since is None or until is None:
            raise HTTPException(422, "Give both since and until, or neither")
        elif not (math.isfinite(since) and math.isfinite(until) and 0 <= since < until <= clock() + DAY):
            raise HTTPException(422, "since must come before until, and until cannot be in the future")
        elif until - since > LONGEST:
            raise HTTPException(422, "The longest stretch of time is 31 days")
        return Selection(since, until, environment, workflow)

    Selected = Annotated[Selection, Depends(selection)]

    def rows(chosen):
        # Whether a run is stale depends on the time now, also when looking at an earlier day.
        return metrics.with_outcomes(store.runs(*chosen), clock(), settings.stale_minutes * 60)

    def summary_before(chosen):
        """Figures for the equally long stretch just before, or None if the store does not reach back that far."""
        since = chosen.since - (chosen.until - chosen.since)
        complete_from = store.get("complete_from")
        if complete_from is None or since < max(complete_from, clock() - settings.retention_days * DAY):
            return None
        return metrics.summarise(rows(chosen._replace(since=since, until=chosen.since)))

    @app.get("/healthz")
    def health():
        last_sync = store.get("last_sync")
        return {
            "status": "ok",
            "seconds_since_sync": None if last_sync is None else max(0, round(clock() - last_sync)),
        }

    @app.get("/api/overview", dependencies=private)
    def overview(chosen: Selected, tz: Annotated[ZoneInfo, Depends(_time_zone)]):
        now = clock()
        selected = rows(chosen)
        last_sync = store.get("last_sync")
        # An empty store fills up from the oldest run on. Until then the figures are too low, but nothing is wrong.
        first_read = sync is not None and last_sync is None and problem["sync"] is None
        return {
            "now": now,
            "since": chosen.since,
            "until": chosen.until,
            "summary": metrics.summarise(selected),
            "previous": summary_before(chosen),
            "series": metrics.series(selected, chosen.since, chosen.until, tz),
            "hours": metrics.by_hour(selected, tz),
            "failures": metrics.failures(selected),
            "errors": metrics.common_errors(selected),
            "users": metrics.by_user(selected),
            "highlights": {
                name: row and _run_json(*row, settings) for name, row in metrics.highlights(selected).items()
            },
            "workflows": metrics.by_workflow(selected),
            "models": store.models(*chosen),
            "filters": store.filters(),
            "alerts": []
            if demo
            else [
                {"name": a.name, "text": a.text}
                for a in alerts.evaluate(store, settings, now)
                if a.firing and not (first_read and a.name == "sync")
            ],
            "sync": {
                "last": last_sync,
                "problem": problem["sync"],
                "first_read": first_read,
                "read_until": store.get("position"),
            },
            "run_budget_usd": settings.run_budget_usd,
            "demo": demo,
            "demo_label": demo and demo_label,
        }

    @app.get("/api/points", dependencies=private)
    def points(chosen: Selected):
        """One point per run for the scatter plot. Failed runs are kept first when there are too many."""
        selected = rows(chosen)
        timed = [row for row in selected if row[0].latency is not None]
        shown = metrics.sample(timed, MOST_POINTS)
        return {
            "total": len(selected),
            "timed": len(timed),
            "points": [
                {"id": run.id, "start": run.start, "latency": run.latency, "cost": run.cost,
                 "status": status, "category": category, "workflow": run.workflow}
                for run, status, category in shown
            ],
        }

    def matching(
        chosen: Selected,
        status: Status | None = None,
        category: str | None = None,
        search: Annotated[str, Query(max_length=LONGEST_SEARCH)] = "",
        sort: Sort = "start",
        descending: bool = True,
    ):
        """The rows of the runs table, sorted."""
        selected = rows(chosen)
        if status:
            selected = [row for row in selected if row[1] == status]
        if category:
            selected = [row for row in selected if row[2] == category]
        if text := search.strip().casefold():
            selected = [row for row in selected if _mentions(row[0], text)]
        # Runs without a latency go last in both directions.
        known = [row for row in selected if getattr(row[0], sort) is not None]
        unknown = [row for row in selected if getattr(row[0], sort) is None]
        known.sort(key=lambda row: (getattr(row[0], sort), row[0].id), reverse=descending)
        return known + unknown

    Matching = Annotated[list, Depends(matching)]

    @app.get("/api/runs", dependencies=private)
    def runs(
        found: Matching,
        limit: Annotated[int, Query(ge=1, le=200)] = 25,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        page = found[offset : offset + limit]
        return {"total": len(found), "runs": [_run_json(*row, settings) for row in page]}

    @app.get("/api/runs.csv", dependencies=private)
    def runs_csv(found: Matching, tz: Annotated[ZoneInfo, Depends(_time_zone)]):
        headers = {"Content-Disposition": 'attachment; filename="llm-runs.csv"'}
        return Response(_csv(found, tz, settings), media_type="text/csv; charset=utf-8", headers=headers)

    @app.get("/api/runs/{run_id}", dependencies=private)
    def run_detail(run_id: str):
        run = store.run(run_id)
        if run is None:
            raise HTTPException(404, "No such run")
        link = f"{langfuse_url}/project/{run.project_id}/traces/{run.id}" if langfuse_url and run.project_id else None
        return {
            **_run_json(run, *run.outcome(clock(), settings.stale_minutes * 60), settings),
            "langfuse_url": link,
            "steps": [
                {
                    "id": step.id,
                    "parent_id": step.parent_id,
                    "is_root": step.is_root,
                    "type": step.type,
                    "name": step.name,
                    "start": step.start,
                    "end": step.end,
                    "level": step.level,
                    "message": step.message,
                    "model": step.model,
                    "tokens": step.tokens,
                    "cost": step.cost if step.is_model_call else None,
                    "uncosted": step.is_uncosted,
                    "first_token_seconds": step.first_token_seconds,
                }
                for step in store.steps(run_id)
            ],
        }

    @app.get("/", dependencies=private)
    def page():
        return FileResponse(STATIC / "index.html")

    @app.get("/{name}", dependencies=private)
    def page_file(name: str):
        for media_type, names in PAGE_FILES.items():
            if name in names:
                return FileResponse(STATIC / name, media_type=media_type)
        raise HTTPException(404, "No such file")

    return app
