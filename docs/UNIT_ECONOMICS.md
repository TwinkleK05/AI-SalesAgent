# Estimated unit economics

**Actual spend for this project: Rs. 0.** Every service runs on a free tier. The figures below are the
**list-price equivalent**, meaning what the same traffic would cost on paid plans, so the business case
holds at scale. **Measured** figures come from the `llm_calls` log of the evaluation conversations
(2026-12-15). **Assumptions** are marked; change them to your own numbers.

USD → INR at 85 (assumption).

## 1. AI cost per conversation (measured)

From 11 evaluation conversations with 2+ customer turns:

| Measure | Value |
|---|---|
| Customer turns per conversation | median 3 |
| Model calls per customer turn | 1.97 (a reply, plus a tool round when the agent uses a tool) |
| Tokens per call | ~2,600 (about 95% is input: instructions, tools, product facts, history) |
| Cost per conversation, actual model mix | **$0.00225 ≈ Rs. 0.19** |
| Cost per conversation if all on gpt-oss-120b | **$0.00254 ≈ Rs. 0.22** (max seen $0.0046 ≈ Rs. 0.39) |
| Opening message | ~1,600 tokens, $0.00025 |
| Post-chat analysis (summary, intent, objections…) | ~1,000 tokens, $0.00036 |

List prices used (USD per 1M tokens, in/out): gpt-oss-120b 0.15/0.60 · gpt-oss-20b 0.075/0.30 ·
qwen3.8-27b 0.29/0.59 · Gemini flash 0.30/2.50. Kept in `app/config.py`; the dashboard and daily report recompute from it.

The dashboard and the daily report show a broader figure, **all** AI spend (openings, chats, analysis, follow-up
messages, the report's own insights) divided by conversations: Rs. 0.7 in the [sample report](sample_report.html).
Section 2 below adds those same parts up per lead.

## 2. AI cost per lead and per application (measured cost × assumed behaviour)

| Per lead | Assumption | Cost |
|---|---|---|
| Conversations | 1.5 per engaged lead | 1.5 × $0.00315 (chat 0.00254 + opening 0.00025 + analysis 0.00036) = $0.0047 |
| Follow-up messages (small model) | 3 per lead, ~800 tokens each | 3 × ~$0.0003 = $0.0009 |
| **AI cost per lead** | | **≈ $0.0056 ≈ Rs. 0.48** |

| Lead → application rate (assumption) | AI cost per application |
|---|---|
| 3% | Rs. 16 |
| 5% | Rs. 9.6 |
| 10% | Rs. 4.8 |

Daily report: one call (~3,000 tokens) per day, about Rs. 0.10, which doesn't matter at any volume.

## 3. Infrastructure

| | Free (this demo) | Paid, production-like (assumption: entry plans) |
|---|---|---|
| App hosting (Render) | Rs. 0, sleeps when idle | ~$7/month always-on instance |
| Database (Neon) | Rs. 0, 0.5 GB class | ~$19/month |
| Scheduler (GitHub Actions) | Rs. 0 | Rs. 0 |
| LLM | Rs. 0, 100 requests and 200,000 tokens a day per Groq model | per token, as above |

At 10,000 leads a month, infrastructure adds about Rs. 0.22 per lead ($26 × 85 / 10,000).

## 4. Compared with a human tele-caller (assumptions, for illustration)

| Assumption | Value |
|---|---|
| Tele-caller monthly cost (salary + overheads) | Rs. 25,000 |
| Working days per month | 22 |
| Connected conversations per day | 40 |
| **Cost per connected conversation** | **Rs. 25,000 / (22 × 40) ≈ Rs. 28** |

| | Human tele-caller | AI agent |
|---|---|---|
| Cost per conversation | ≈ Rs. 28 | ≈ Rs. 0.2–0.4 (model) + ~Rs. 0.2 (infra at volume) |
| Availability | Office hours | 24x7 replies; outbound contact only 09:00–21:00 |
| Speed to first response | Minutes to hours | Seconds |
| Consistency with product facts and policy | Varies | Enforced by tools and guardrails, measured by evals |

The AI agent doesn't remove humans. It moves them to the leads that need them: escalations, high-value loans,
discount reviews, angry customers. Those arrive in the dashboard queue with the full context. A realistic
model is a small human team handling the AI's handoffs, so the human cost per application falls, rather than
disappearing.

## 5. Why this matters for an outcome-priced business

CredResolve is paid for outcomes, not activity, so cost per outcome is the number that matters. Here the AI cost
of one application is a few rupees at most, even at a low conversion rate. The levers that move the economics are
therefore **conversion** (better qualification, objection handling and follow-up timing) and **human time per
outcome**, not model choice. The dashboard and daily report track both.

## 6. Free-tier capacity (what this deployment can handle at Rs. 0)

Groq: 100 requests and 200,000 tokens a day per model. The token cap binds first: at ~3,000 tokens a call and
~2 calls per customer turn, the main model covers roughly 30 customer turns a day, the backup model as many again,
and Gemini adds more. That's about 15–25 full conversations a day before replies move to Gemini 3.5 Flash-Lite,
which scored 12/12 on the knowledge eval. Enough for a demo; production needs a paid tier.

Groq also caps each model at 8,000 tokens a minute. A turn with tool calls is 2–3 calls of about 3,000 prompt tokens,
so a second quick turn inside the same minute is served by the backup model. Seen on the live app on 15 Dec 2026:
the first turn (about 7,300 tokens in 20 seconds) ran on gpt-oss-120b; within the next turn Groq refused both
gpt-oss models and Gemini 3.5 Flash-Lite answered, and no turn failed.
