<p align="center">
  <img src="docs/readme/hero.svg" width="100%" alt="LLM Monitoring. Every LLM run: what it cost, how long it took, why it failed. A field of demo runs placed by time and latency, with failures in pink.">
</p>

<p align="center">
  <a href="#try-it-with-invented-data"><b>Try it with demo data</b></a> &nbsp;·&nbsp;
  <a href="https://abhinav-portfolio-henna.vercel.app/crafts/llm-monitoring.mp4">22-second video</a> &nbsp;·&nbsp;
  <a href="#track-your-own-runs">Track your own runs</a> &nbsp;·&nbsp;
  <a href="docs/deploy.md">Put it online</a> &nbsp;·&nbsp;
  <a href="https://claude.ai/artifact/MHmwgkLWfhaoqeyayxeDfa">Design and operating guide</a>
</p>

LLM apps fail quietly. A prompt change doubles the bill, one workflow slows down, a provider starts returning errors, and nobody notices until a user complains.

**This dashboard sits on top of [Langfuse](https://langfuse.com) and answers three questions about every run: what did it cost, how long did it take, and why did it fail.** It opens with a sentence, not a wall of charts, and sends a message when a limit is crossed.

<img src="docs/readme/dashboard.webp" width="100%" alt="The dashboard on demo data. Its headline reads 'Failures rose from 2.9% to 4.5%', above cards for failure rate, cost and latency, and a chart with one dot per run.">

<p align="center"><sub>Demo data. Each dot is one run: higher is slower, larger is more expensive, pink failed.</sub></p>

## What it tells you

- **Whether more runs are failing.** The headline compares the failure rate with the period before, in plain words, and names the leading cause when there is one.
- **Where the money goes.** Cost by workflow, model and user, a 30-day projection, and a warning when some calls have no price, because then the real bill is higher.
- **What is slow.** The median and the 95th percentile, over time and for each workflow.
- **Why runs fail.** Eight causes, from timeouts and rate limits to invalid output, with the most common error messages.
- **Which run it was.** Search by user, session, error or run ID, open any run, and export the list as CSV.

<details>
<summary>See the breakdowns</summary>
<br>
<img src="docs/readme/breakdown.webp" width="100%" alt="Cost, latency and outcomes by day, the hours of the week, why runs fail, and tables by workflow, model, error and user.">
</details>

## Try it with invented data

Needs Python 3.11 or later, and no accounts.

```sh
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dashboard]"
python -m llm_monitoring serve --demo
```

Open http://127.0.0.1:8000.

## Track your own runs

Wrap each run in your app. Calls made inside it are traced by Langfuse and counted as one run.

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

1. Create a Langfuse project (Langfuse Cloud, or self-hosted v4 or later) and an API key.
2. Copy `.env.example` to `.env` and fill in the three `LANGFUSE_` values. The commands read this file from the folder you run them in. Git ignores it; never commit or share it.
3. Check the connection with `python -m llm_monitoring verify`. It sends one test run and reads it back.
4. Start the dashboard with `python -m llm_monitoring serve`.

[`examples/support_answer.py`](examples/support_answer.py) is a complete program.

## How it works

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 280, "nodeSpacing": 28, "rankSpacing": 28, "diagramPadding": 4}}}%%
flowchart TB
    APP["<b>Your app</b><br/>monitored_run"] --> RED["<b>Redaction</b><br/>emails, phones, cards and keys"]
    RED --> LF[(Langfuse)]
    LF -- "sync, every minute" --> DB[(SQLite)]
    DB --> M["<b>Metrics</b>"] --> UI([Dashboard])
    DB --> AL{{"<b>Six alerts</b>"}} -- "starts or ends" --> SL([Slack or webhook])
    classDef teal fill:#0fa3b1,stroke:#0fa3b1,color:#000
    classDef pink fill:#ef3b6e,stroke:#ef3b6e,color:#000
    classDef amber fill:#f5b84a,stroke:#f5b84a,color:#000
    class UI teal
    class AL pink
    class RED amber
```

**Personal data is removed before a trace leaves your app.** Emails, phone numbers, card numbers and API keys are replaced across the whole trace, error messages included. If the cleaning fails, the trace is dropped, not sent.

**Six alerts, one message each time one starts or ends:**

| Alert | Fires when |
|---|---|
| `failure_rate` | Too many runs failed in the last hour |
| `latency` | The 95th percentile was too slow in the last hour |
| `daily_spend` | The last 24 hours cost more than the budget |
| `run_budget` | A single run cost more than its limit |
| `uncosted_calls` | Some model calls have no price, so the spend shown is too low |
| `sync` | The dashboard has stopped reading from Langfuse |

The first two wait until there are enough runs to judge.

## Commands

| Command | Does |
|---|---|
| `python -m llm_monitoring verify` | Sends one test run to Langfuse, reads it back, and says what is wrong if it fails |
| `python -m llm_monitoring serve` | Runs the dashboard, reads Langfuse every minute and sends alerts |
| `python -m llm_monitoring sync` | Reads new data from Langfuse once |
| `python -m llm_monitoring check` | Prints every alert; exits with 1 if one is firing |
| `python -m llm_monitoring forget-user ID` | Deletes a user's runs from the local store |

## Before you put it online

> [!WARNING]
> The included Render setup has **no sign-in**. Anyone with the address can see run names, costs, user IDs and error messages, and an error message can quote part of a prompt. Prompts and answers stay in Langfuse. [How to turn the sign-in on, and how to deploy](docs/deploy.md).

## Where things are

| Phase | File in [`src/llm_monitoring`](src/llm_monitoring) |
|---|---|
| 1. Run tracking | `tracking.py`, `redaction.py`, `usage.py`, `categories.py`, `verify.py` |
| 2. Sync and store | `source.py`, `sync.py`, `store.py` |
| 3. Run logic | `runs.py`, `metrics.py` |
| 4. Alerts | `alerts.py` |
| 5. API and page | `server.py`, `static/` |

Run the tests with `pip install -e ".[dashboard,dev]"` and `python -m pytest`. They need no network and no accounts: a small stand-in for Langfuse and the model provider runs inside them.

The [Langfuse skill](https://github.com/langfuse/skills) for coding agents is included: [how to use and update it](docs/deploy.md#langfuse-skill-for-coding-agents).

---

<sub>The page uses the Red Hat Display and Red Hat Text fonts under the <a href="src/llm_monitoring/static/FONT-LICENSE.txt">SIL Open Font License</a>.</sub>

<sub>Made by Abhinav Kashyap, who also built <a href="https://github.com/AbhinavKashyap-21/nyaya-rag">Nyaya</a>, <a href="https://github.com/AbhinavKashyap-21/invoice-exception-desk">Invoice Exception Desk</a>, <a href="https://github.com/AbhinavKashyap-21/desk-hand">Deskhand</a> and <a href="https://github.com/AbhinavKashyap-21/grid-demand-platform">Grid Demand</a>.</sub>
