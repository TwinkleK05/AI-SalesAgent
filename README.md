# AI Sales Agent: Bajaj Finserv Personal Loans (demo)

An end-to-end AI sales agent that takes in leads, talks to customers, qualifies them, recommends the right
personal-loan variant, handles objections, opens applications, follows up on its own and sends management a
daily report. Built for the CredResolve Forward Deployed Engineer assignment.

> Demo project. Not affiliated with Bajaj Finserv. Product information is from public sources; all customers are
> synthetic, and follow-up messages go to a simulated outbox.

**Live app:** https://ai-sales-agent-xts4.onrender.com · **Dashboard:** https://ai-sales-agent-xts4.onrender.com/dashboard (click **Continue as reviewer**: no password needed)

Free hosting: the first request after 15 idle minutes takes about a minute while the app wakes up.

## What it does

| Assignment area | Where |
|---|---|
| Business understanding | [docs/BUSINESS.md](docs/BUSINESS.md) |
| Architecture | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Model selection and benchmarks | [docs/MODEL_SELECTION.md](docs/MODEL_SELECTION.md) · [docs/benchmark_results.md](docs/benchmark_results.md) |
| AI evaluation framework and results | [docs/EVALUATION.md](docs/EVALUATION.md) |
| Unit economics | [docs/UNIT_ECONOMICS.md](docs/UNIT_ECONOMICS.md) |
| Sample management report | [docs/sample_report.html](docs/sample_report.html) |
| Limitations and improvements | [docs/LIMITATIONS.md](docs/LIMITATIONS.md) |
| Demo script for the 7 mandatory scenarios | [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) |

**Agent capabilities:** starts or receives conversations, understands intent, asks follow-up questions,
qualifies leads with exact eligibility and EMI tools, recommends a variant, personalises the pitch, handles
objections, retrieves product facts, opens applications, schedules callbacks, remembers earlier conversations,
escalates to a human, and respects opt-outs. Conversations are model-driven with tools, not scripts or decision trees.

**Around the agent:** guardrails on every reply · automatic Groq → Groq → Gemini → Gemini failover · per-conversation
analysis and lead scoring · autonomous follow-up engine (consent, quiet hours, stop rules) · AI-written daily
report · evaluation suite with an AI judge · live-editable product facts and sales policy · failure simulation ·
full audit trail.

## Run locally

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (source .venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
copy .env.example .env            # then add GROQ_API_KEY and GEMINI_API_KEY (both free)
uvicorn app.main:app --reload
```

Open http://localhost:8000 (customer site) and http://localhost:8000/dashboard (`admin` / the `ADMIN_PASSWORD` in `.env`).
Locally the app uses SQLite (`local.db`) and loads 30 synthetic leads on first start.

```bash
python -m unittest discover tests          # guardrails, opt-out, loan maths, report formatting
python -m app.evals knowledge              # 12 product-knowledge questions
python -m app.evals scenarios              # 8 conversation scenarios (or: scenarios discount)
python scripts/benchmark_models.py         # compare candidate models
python scripts/simulate_activity.py        # a simulated day on synthetic leads -> docs/sample_report.html
```

Evals wait `EVAL_PACE_SECONDS` (default 20) between calls so free-tier runs stay within Groq's 8,000 tokens/minute.

## Deploy (all free)

1. **Database:** create a free project at neon.tech and copy the connection string.
2. **Code:** push this repository to GitHub.
3. **App:** on render.com choose *New → Blueprint* and select the repo (it reads `render.yaml`). Enter the secrets:
   `GROQ_API_KEY`, `GEMINI_API_KEY`, `DATABASE_URL` (Neon), `ADMIN_PASSWORD` (8+ characters; placeholders are
   refused when deployed, which keeps the dashboard off), `PUBLIC_BASE_URL` (the Render URL). Render generates
   `JOB_TOKEN`. Optional: `SMTP_USER`, `SMTP_PASSWORD` (Gmail app password), `REPORT_RECIPIENTS`.
4. **Scheduler:** in GitHub → *Settings → Secrets and variables → Actions*, add `APP_URL` (the Render URL) and
   `JOB_TOKEN` (copy the value Render generated). The workflow in `.github/workflows/scheduler.yml` runs the follow-up engine hourly
   and the daily report at 09:00 IST. The report is **delivered as a GitHub issue** in this repository (the workflow's
   own token, no extra setup; GitHub notifies the repository's watchers), and also emailed if the SMTP settings are
   filled in. Run either job manually from the *Actions* tab to test.

Free-tier behaviour to know: Render sleeps after 15 idle minutes, and the first request then takes about a minute.
Open the app a minute before a demo.

## Project layout

```
app/            FastAPI app, agent, model router, tools, guardrails, analysis, follow-ups, reporting, evals
static/         customer site, chat (with voice), dashboard
data/           knowledge base, sales policy, synthetic leads
docs/           documentation and results
scripts/        synthetic lead generator, model benchmark, activity simulator
tests/          unit tests
```
