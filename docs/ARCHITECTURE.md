# System architecture

```mermaid
flowchart LR
  subgraph Leads
    F[Web form] --> I
    W[Webhook POST /api/leads] --> I
    C[CSV upload] --> I
  end
  I[Lead intake] --> DB[(Postgres - Neon)]
  CU[Customer: web chat + voice] <--> A[Agent loop]
  A --> R[Model router]
  R --> G1[Groq gpt-oss-120b] & G2[Groq gpt-oss-20b] & GM[Gemini 3.5 flash-lite] & GM2[Gemini 3.1 flash-lite]
  A --> T[Tools: profile, eligibility, EMI, knowledge search, application, callback, discount, escalate, opt-out]
  T --> DB
  A --> GR[Guardrails]
  S[GitHub Actions cron] -->|hourly| FU[Close idle chats + analysis + follow-up engine]
  S -->|09:00 IST| RP[Daily report]
  FU --> DB
  RP --> DB
  RP --> GI[GitHub issue: daily report delivery]
  RP -.->|if SMTP set| EM[Email]
  D[Dashboard] <--> DB
```

| Piece | File | What it does |
|---|---|---|
| Web app | `app/main.py` | FastAPI: chat API, lead intake, admin APIs, scheduler endpoints, static pages |
| Agent | `app/agent.py` | System prompt, 9 tools, tool-calling loop (max 5 rounds), guardrail retry, outage handling |
| Model router | `app/llm.py` | One entry point for every model call; ordered fallback, cooldowns, simulated outages, per-call logging |
| Loan maths | `app/loans.py` | EMI, indicative rate band, eligibility and affordability pre-screen (deterministic) |
| Knowledge | `app/knowledge.py` | BM25 keyword retrieval over the knowledge base table |
| Guardrails | `app/guardrails.py` | Opt-out detection (no LLM needed); reply checks: rate range, discounts, approval promises, competitor numbers, claiming to be human, rupee amounts and timelines not backed by a tool result, fact or customer figure |
| Analysis | `app/analysis.py` | Post-chat summary, intent, sentiment, objections, disposition, next action, lead score |
| Follow-ups | `app/followups.py` | Who / when / channel / context / stop / human, with consent, quiet hours and caps |
| Reporting | `app/reporting.py` | Metrics in code; AI-written insights; HTML report; Markdown for delivery (GitHub issue), optional email |
| Evaluation | `app/evals.py` | Knowledge accuracy suite and 8 conversation scenarios with rule checks and an AI judge |
| Data | `app/db.py` | SQLAlchemy models; SQLite locally, Postgres (Neon) in production |
| UI | `static/` | Customer site, chat (with browser speech input and read-aloud), sales dashboard |

## One customer message, step by step

1. `POST /api/chat/{token}/message` saves the message and cancels the engine's pending reminders (the customer replied).
2. **Opt-out check by rules.** A match opts the customer out, cancels follow-ups and confirms. No model call, so it works during an outage.
3. **Context.** The prompt holds the profile so far, what is still missing, summaries of the last 3 conversations,
   open applications and follow-ups, the sales policy, the core product facts, and the 3 facts most relevant to this message.
4. **Model + tools loop.** The model may call tools. Tools do all arithmetic and decisions; the model never computes an EMI
   or decides eligibility. Tool calls and results are stored as messages, so the transcript shows exactly what happened.
5. **Guardrails** check the reply. On a violation the model gets one corrective retry. If that also fails, a safe reply is
   sent, the message is flagged and the lead goes to a human.
6. **Outage.** If every model fails, the customer gets an apology, a specialist callback is booked inside allowed hours, and
   the lead is flagged for a human.

## Why these choices

| Choice | Why | Alternative considered |
|---|---|---|
| Web chat + browser voice | Works live in any demo with zero setup or cost; voice shows the CredResolve-relevant path | Telephony (Twilio/Vapi): realistic but paid, and fragile in a live demo. WhatsApp sandbox: only reaches opted-in test numbers |
| Tools for maths and decisions | Numbers are exact and auditable; the model can't make up an EMI | Letting the model compute: unreliable |
| Rules for opt-out and guardrails | Compliance must not depend on a model being up or obedient | LLM-only moderation: slower, can fail open |
| One analysis call per conversation | Free tiers allow 100 requests and 200,000 tokens a day per Groq model; classifying every message would burn the quota | Per-message intent/sentiment model: better real-time signals, 2x the calls |
| Postgres on Neon | Render's free disk is wiped on restart; Render's free Postgres expires after 30 days | SQLite on disk (data loss), Supabase (similar) |
| GitHub Actions as scheduler | Free; the free Render instance sleeps and can't run timers | Render cron jobs (paid), an always-on worker (paid) |
| Daily report delivered as a GitHub issue | Free and needs no extra account or password; GitHub notifies the repository's watchers; the dashboard records where each report went | Gmail SMTP (built in, optional: needs an app password), Slack webhook |
| Product facts in a database table | Product information can be changed live from the dashboard during an evaluation; the next reply uses it | Facts hard-coded in the prompt: needs a redeploy |

## Deployment

| Part | Where | Notes |
|---|---|---|
| Web app | Render free web service, Singapore (`render.yaml` blueprint) | Sleeps after 15 idle minutes; wakes in about a minute. Auto-deploys on every push to `main` |
| Database | Neon Postgres free tier, Singapore (`ap-southeast-1`), pooled connection over TLS | Same region as the app, so each query is a few milliseconds |
| Scheduler | GitHub Actions (`.github/workflows/scheduler.yml`) | Hourly: close idle chats, analyse them, run the follow-up engine. 09:00 IST: daily report, delivered as an issue |
| Secrets | Render environment and GitHub Actions secrets | Never in the repository. Admin and job endpoints refuse to run with a missing or placeholder secret |
| Models | Groq and Google AI Studio free tiers | No card on file anywhere |

## Data model (main tables)

`leads` (contact details, consent, opt-out, status, disposition, score, profile JSON with value history) ·
`conversations` (summary, analysis JSON) · `messages` (incl. tool calls, model, latency, flags) ·
`events` (audit trail) · `applications` · `followups` (also the simulated outbox) · `llm_calls` ·
`knowledge` · `settings` (sales policy, failure simulation) · `reports` · `eval_runs`.

## Lead status lifecycle

`new` → `contacted` → `engaged` → `qualified` → `application_created`;
side exits: `not_eligible`, `lost` (not interested, or 4 follow-ups without a reply), `opted_out`.
`needs_human` is a flag on top of any status, with a queue on the dashboard.

## Security and privacy

- Secrets only in environment variables; `.env` is git-ignored.
- Dashboard behind a sign-in page with a one-click **Continue as reviewer** for the people assessing the assignment
  (no password; turn it off with `REVIEWER_ACCESS=off`). Admin sign-in: a signed, HttpOnly session cookie (12 hours, keyed to the admin password, so changing
  the password signs everyone out); 10 sign-in attempts per 10 minutes per IP. Scripts may still use HTTP Basic; browsers may not (a password remembered from a login pop-up would otherwise skip the sign-in page and undo "Sign out").
  Scheduler endpoints need a secret header.
- Customer chat links use unguessable tokens.
- Synthetic data only; outbound messages go to a simulated outbox, never to real people.
