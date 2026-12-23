# Put it online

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

## On another host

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

## The demo page without a server

`serve --demo --no-label` shows the same invented runs without the note in the header. It only works on your own computer.

`python tools/build_demo_page.py FOLDER` writes a copy of the page with invented runs that any web server can host. `tools/demo_server.js` answers in place of the service there, so change it together with `metrics.py`.
