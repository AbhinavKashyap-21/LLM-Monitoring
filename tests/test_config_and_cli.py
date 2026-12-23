import pytest

from llm_monitoring.__main__ import is_loopback, main
from llm_monitoring.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    import os

    for name in list(os.environ):
        if name.startswith("LLM_MONITORING_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)  # so that a real .env in the project folder is not read
    monkeypatch.setenv("LLM_MONITORING_DB", str(tmp_path / "cli.db"))


def test_defaults_match_the_example_file():
    from pathlib import Path

    lines = (Path(__file__).parent.parent / ".env.example").read_text().splitlines()
    example = dict(line.split("=", 1) for line in lines if line.startswith("LLM_MONITORING_"))
    assert Settings.from_env(example) == Settings()
    assert len(example) == len(Settings.__dataclass_fields__)


def test_blank_values_mean_the_default():
    assert Settings.from_env({"LLM_MONITORING_MIN_RUNS": "  "}) == Settings()


@pytest.mark.parametrize(
    "environment",
    [
        {"LLM_MONITORING_RUN_BUDGET_USD": "$1"},
        {"LLM_MONITORING_MIN_RUNS": "2.5"},
        {"LLM_MONITORING_MAX_FAILURE_RATE": "nan"},
        {"LLM_MONITORING_SYNC_SECONDS": "0"},
        {"LLM_MONITORING_BACKFILL_DAYS": "100"},
        {"LLM_MONITORING_SIGN_IN": "flase"},  # a typing mistake must not decide this
        {"LLM_MONITORING_PASSWORD": "pässword"},  # browsers and servers disagree on how to encode it
    ],
)
def test_mistakes_name_the_setting(environment):
    [name] = environment
    with pytest.raises(ValueError, match=name):
        Settings.from_env(environment)


@pytest.mark.parametrize(
    ("host", "expected"),
    [("127.0.0.1", True), ("::1", True), ("localhost", True), ("0.0.0.0", False), ("192.168.1.5", False), ("example.com", False)],
)
def test_loopback(host, expected):
    assert is_loopback(host) is expected


def test_the_dashboard_refuses_to_be_public_without_a_password(capsys):
    assert main(["serve", "--demo", "--host", "0.0.0.0"]) == 2
    assert "LLM_MONITORING_PASSWORD" in capsys.readouterr().err


@pytest.fixture
def served(monkeypatch):
    """Records what `serve` would run, without running it."""
    import uvicorn

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append(options))
    monkeypatch.delenv("PORT", raising=False)
    return calls


def test_a_public_password_needs_16_characters(monkeypatch, capsys, served):
    monkeypatch.setenv("LLM_MONITORING_PASSWORD", "x" * 15)
    assert main(["serve", "--demo", "--host", "0.0.0.0"]) == 2
    error = capsys.readouterr().err
    assert "at least 16 characters" in error and "x" * 15 not in error
    assert main(["serve", "--demo"]) == 0  # fine on this computer
    monkeypatch.setenv("LLM_MONITORING_PASSWORD", "x" * 16)
    assert main(["serve", "--demo", "--host", "0.0.0.0"]) == 0
    assert [call["host"] for call in served] == ["127.0.0.1", "0.0.0.0"]


@pytest.mark.parametrize("password", ["", "short", "x" * 16])
def test_the_sign_in_can_be_turned_off_on_purpose(monkeypatch, caplog, served, password):
    monkeypatch.setenv("LLM_MONITORING_PASSWORD", password)
    monkeypatch.setenv("LLM_MONITORING_SIGN_IN", "False")
    assert main(["serve", "--demo", "--host", "0.0.0.0"]) == 0
    assert "sign-in is off" in caplog.text
    assert main(["serve", "--demo", "--no-label", "--host", "0.0.0.0"]) == 2
    assert len(served) == 1


def test_no_password_is_needed_on_this_computer(served):
    assert main(["serve", "--demo"]) == 0


def test_invented_runs_without_the_label_stay_on_this_computer(monkeypatch, capsys, served):
    monkeypatch.setenv("LLM_MONITORING_PASSWORD", "x" * 16)
    assert main(["serve", "--demo", "--no-label", "--host", "0.0.0.0"]) == 2
    assert "--no-label" in capsys.readouterr().err
    assert main(["serve", "--demo", "--no-label"]) == 0
    assert len(served) == 1


@pytest.mark.parametrize(
    ("environment", "arguments", "expected"),
    [(None, [], 8000), ("", [], 8000), ("10000", [], 10000), ("10000", ["--port", "8011"], 8011)],
)
def test_the_port(monkeypatch, served, environment, arguments, expected):
    if environment is not None:
        monkeypatch.setenv("PORT", environment)
    assert main(["serve", "--demo", *arguments]) == 0
    assert served[0]["port"] == expected


@pytest.mark.parametrize("port", ["web", "-1", "0", "65536", "80.5"])
def test_a_wrong_port_is_named(monkeypatch, capsys, served, port):
    monkeypatch.setenv("PORT", port)
    assert main(["serve", "--demo"]) == 2
    assert "PORT must be" in capsys.readouterr().err and not served


def test_missing_keys_are_named(monkeypatch, capsys):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    assert main(["sync"]) == 2
    error = capsys.readouterr().err
    assert "LANGFUSE_SECRET_KEY, LANGFUSE_BASE_URL" in error and "LANGFUSE_PUBLIC_KEY" not in error


def test_check_exits_with_1_when_an_alert_is_firing(capsys):
    assert main(["check"]) == 1
    assert "never read data" in capsys.readouterr().out


def test_keys_are_read_from_a_dotenv_file_but_the_environment_wins(monkeypatch, tmp_path, capsys):
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"):
        monkeypatch.setenv(name, "")  # restored after the test, whatever .env sets
        monkeypatch.delenv(name)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "from-environment")
    (tmp_path / ".env").write_text('LANGFUSE_PUBLIC_KEY="from-file"\nLANGFUSE_SECRET_KEY="from-file"\n')
    import os

    assert main(["sync"]) == 2
    assert "Set LANGFUSE_BASE_URL in" in capsys.readouterr().err
    assert (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]) == ("from-environment", "from-file")
