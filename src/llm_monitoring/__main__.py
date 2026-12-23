"""Command line: python -m llm_monitoring verify | serve | sync | check | forget-user"""
import argparse
import ipaddress
import logging
import os
import sys
import tempfile
import time

from dotenv import load_dotenv

from . import alerts
from .config import Settings
from .store import Store
from .sync import Sync

log = logging.getLogger("llm_monitoring")

MIN_PASSWORD = 16  # characters, when others can reach the dashboard


def is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def check_public(args, settings):
    """Refuse settings that are fine on this computer but not where others can reach the dashboard."""
    if not settings.sign_in:
        log.warning("The sign-in is off: anyone who has the address can see every run")
    elif not settings.password:
        raise ValueError("Set LLM_MONITORING_PASSWORD before listening on an address others can reach")
    elif len(settings.password) < MIN_PASSWORD:
        raise ValueError(
            f"LLM_MONITORING_PASSWORD must have at least {MIN_PASSWORD} characters"
            " before listening on an address others can reach"
        )
    if args.no_label:
        raise ValueError("--no-label only works on this computer, so that nobody takes invented runs for real ones")


def port_from_environment():
    """Hosting services choose the port and pass it in PORT."""
    text = os.environ.get("PORT", "").strip() or "8000"
    if not (text.isdecimal() and 0 < int(text) < 65536):
        raise ValueError(f"PORT must be a port number, not {text!r}")
    return int(text)


def make_source():
    from .source import LangfuseSource

    names = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        raise ValueError(f"Set {', '.join(missing)} in .env first, or use serve --demo to try invented data")
    return LangfuseSource(*(os.environ[name] for name in names))


def make_sync(store, settings):
    source = make_source()
    return Sync(
        store,
        source.fetch_page,
        overlap_seconds=settings.overlap_minutes * 60,
        backfill_seconds=settings.backfill_days * 86400,
        retention_seconds=settings.retention_days * 86400,
    )


def verify(args, settings):
    """Send one small test run to Langfuse and read it back."""
    from .verify import verify_connection

    return verify_connection(make_source(), os.environ["LANGFUSE_BASE_URL"].rstrip("/"))


def serve(args, settings):
    import uvicorn

    from .server import create_app

    if not is_loopback(args.host):
        check_public(args, settings)
    port = port_from_environment() if args.port is None else args.port
    if args.demo:
        from .demo import DAY, demo_steps

        with tempfile.TemporaryDirectory() as folder:
            store = Store(f"{folder}/demo.db")
            now = time.time()
            store.save_steps(demo_steps(now, days=60))
            store.set("complete_from", now - 60 * DAY)
            store.set("last_sync", now)
            uvicorn.run(create_app(store, settings, demo=True, demo_label=not args.no_label), host=args.host, port=port)
        return 0
    store = Store(settings.db)
    app = create_app(
        store,
        settings,
        sync=make_sync(store, settings),
        send=alerts.webhook(settings.webhook_url) if settings.webhook_url else None,
        langfuse_url=os.environ["LANGFUSE_BASE_URL"].rstrip("/"),
    )
    uvicorn.run(app, host=args.host, port=port)
    return 0


def sync(args, settings):
    store = Store(settings.db)
    print(f"Read {make_sync(store, settings).run_once()} steps from Langfuse")
    return 0


def check(args, settings):
    """Print every alert, and exit with 1 if one is firing."""
    states = {True: "ALERT", False: "ok", None: "too few runs"}
    result = alerts.evaluate(Store(settings.db), settings, time.time())
    for alert in result:
        print(f"{states[alert.firing]:12}  {alert.name:15} {alert.text}")
    return int(any(alert.firing for alert in result))


def forget_user(args, settings):
    print(f"Deleted {Store(settings.db).delete_user(args.user_id)} runs from the local store")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m llm_monitoring")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("verify", help="send a test run to Langfuse and read it back").set_defaults(run=verify)
    command = commands.add_parser("serve", help="run the dashboard")
    command.add_argument("--host", default="127.0.0.1")
    command.add_argument("--port", type=int, help="default: PORT if it is set, otherwise 8000")
    command.add_argument("--demo", action="store_true", help="show invented data; needs no Langfuse account")
    command.add_argument("--no-label", action="store_true", help="with --demo, leave out the note that the runs are invented; only on this computer")
    command.set_defaults(run=serve)
    commands.add_parser("sync", help="copy new data from Langfuse once").set_defaults(run=sync)
    commands.add_parser("check", help="print the state of every alert").set_defaults(run=check)
    command = commands.add_parser("forget-user", help="delete a user's runs from the local store")
    command.add_argument("user_id")
    command.set_defaults(run=forget_user)

    args = parser.parse_args(argv)
    load_dotenv(".env")  # values already set in the environment win
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return args.run(args, Settings.from_env())
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
