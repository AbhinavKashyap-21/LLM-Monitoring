# LLM monitoring

Shows the cost, latency and outcome of every LLM run, on top of [Langfuse](https://langfuse.com).
The design, metric definitions and operating guide are in the
[documentation](https://claude.ai/artifact/MHmwgkLWfhaoqeyayxeDfa).

## Try it with invented data

Needs Python 3.11 or later, and no accounts.

```sh
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dashboard]"
python -m llm_monitoring serve --demo
```

Open http://127.0.0.1:8000.

## Use it with your own runs

1. Create a Langfuse project (Langfuse Cloud, or self-hosted v4 or later) and an API key.
2. Copy `.env.example` to `.env` and fill in the three `LANGFUSE_` values. The commands read this file from
   the folder you run them in. Git ignores it; never commit or share it.
3. Check the connection: `python -m llm_monitoring verify`. It sends one test run and reads it back.
4. In your application, install this package and wrap each run:

   ```python
   from dotenv import load_dotenv
   load_dotenv()

   from langfuse.openai import OpenAI
   from llm_monitoring import RunFailure, monitored_run, setup_tracing

   setup_tracing()  # once, before other Langfuse code; removes personal data from traces
   client = OpenAI()

   with monitored_run("answer-support-question", input=question, user_id=user_id) as run:
       response = client.chat.completions.create(model=model, messages=messages)
       text = response.choices[0].message.content
       if not text:
           raise RunFailure("invalid_output", "The model returned no text")
       run.update(output=text)
   ```

   `examples/support_answer.py` is a complete program.
5. Start the dashboard: `python -m llm_monitoring serve`

## Commands

| Command | Does |
| --- | --- |
| `python -m llm_monitoring verify` | Sends one test run to Langfuse, reads it back, and says what is wrong if it fails |
| `python -m llm_monitoring serve` | Runs the dashboard, reads Langfuse every minute and sends alerts |
| `python -m llm_monitoring sync` | Reads new data from Langfuse once |
| `python -m llm_monitoring check` | Prints every alert; exits with 1 if one is firing |
| `python -m llm_monitoring forget-user ID` | Deletes a user's runs from the local store |

## Put it online

`render.yaml` describes the dashboard for the free plan of [Render](https://render.com), in Singapore:

1. In the Render dashboard, choose **New > Blueprint** and connect this repository.
2. Fill in the values Render asks for: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and optionally
   `LLM_MONITORING_WEBHOOK_URL`. They stay in Render, not in the repository.
   Langfuse in another region than the US also needs another `LANGFUSE_BASE_URL` in `render.yaml`.
3. Choose **Deploy Blueprint**, and open the address Render shows.

**There is no sign-in.** Anyone who has the address can see run names, costs, user IDs and error messages, but not
prompts and answers, which stay in Langfuse. An error message can quote part of a prompt. For a sign-in as `admin`,
remove `LLM_MONITORING_SIGN_IN` and set `LLM_MONITORING_PASSWORD` to at least 16 characters.

A service created without the Blueprint does not read `render.yaml`. Set these in its **Environment** page:
`LANGFUSE_BASE_URL`, the two Langfuse keys, and `LLM_MONITORING_SIGN_IN` = `false`.

The free plan has no disk and [sleeps](https://render.com/docs/free) after 15 minutes without visitors:

- The first visit after that takes about a minute. The dashboard then reads the last 30 days from Langfuse again,
  and says so until it is done.
- It sends no alerts while it sleeps. After waking, it sends every alert that is still firing again.
- Runs that Langfuse no longer keeps are gone.

`render.yaml` says what to change for a paid service that stays awake and keeps its runs.

### On another host

The `Dockerfile` runs on any host for containers. Set the Langfuse values and `LLM_MONITORING_PASSWORD` as environment
variables, put HTTPS in front, mount a disk at `/data` to keep stored runs, and run exactly one copy, because the
store is a single SQLite file.

To try the container on your computer, open http://localhost:8000 after:

```sh
docker build -t llm-monitoring .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -v llm-monitoring:/data llm-monitoring
```

The container installs the exact versions in `requirements.lock`. To update them, run:

```sh
uv pip compile pyproject.toml --extra dashboard --universal --python-version 3.13 --generate-hashes --upgrade -o requirements.lock
```

## Langfuse skill for coding agents

The [Langfuse skill](https://github.com/langfuse/skills) is included, so an agent opened in this folder
follows Langfuse's own practices. Claude Code reads it from `.claude/skills/langfuse`, and Google
Antigravity from `.agents/skills/langfuse`. To update both, or to install it in another project, run
`npx skills add langfuse/skills --skill langfuse`.

## Tests

```sh
pip install -e ".[dashboard,dev]"
python -m pytest
```

The tests need no network and no accounts: a small stand-in for Langfuse and the model provider runs
inside them.

## Code

| Phase | File |
| --- | --- |
| 1. Run tracking | `tracking.py`, `redaction.py`, `usage.py`, `categories.py`, `verify.py` |
| 2. Sync and store | `source.py`, `sync.py`, `store.py` |
| 3. Run logic | `runs.py`, `metrics.py` |
| 4. Alerts | `alerts.py` |
| 5. API and page | `server.py`, `static/` |

## The demo page without a server

`serve --demo --no-label` shows the same invented runs without the note in the header. It only works on your own computer.

`python tools/build_demo_page.py FOLDER` writes a copy of the page with invented runs that any web server can host. `tools/demo_server.js` answers in place of the service there, so change it together with `metrics.py`.

The page uses the Red Hat Display and Red Hat Text fonts under the SIL Open Font License (`static/FONT-LICENSE.txt`).
