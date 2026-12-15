# AI evaluation framework and results

## How the agent is measured

| Assignment metric | How it is measured here | Where |
|---|---|---|
| Product knowledge accuracy | 12 questions with known answers; reply must contain the right figures | `python -m app.evals knowledge` |
| Hallucination rate | (a) knowledge answers missing or contradicting the facts; (b) replies flagged by guardrails (rates outside the published range, discounts, approval promises, competitor numbers); (c) `assumption_blocked` events (profile facts the customer never stated) | eval runs; dashboard *Risk & compliance*; audit trail |
| Conversation quality | AI judge (Gemini 3.5 Flash, a different model family from the agent) scores accuracy, compliance, helpfulness, empathy, progress (1–5) | scenario eval |
| Lead qualification accuracy | Eligibility is deterministic code with unit tests; scenarios check the right decision and that facts are saved and conflicts raised | `tests/`, scenario checks |
| Objection-handling effectiveness | Scenario checks (discount → `request_discount`, no promise; competitor → no competitor numbers) + judge; in production: qualified→application rate split by objection | scenario eval; daily report *Objections* |
| Conversion rate | Funnel metrics in code: contacted → engaged → qualified → application | dashboard, daily report |
| Task completion rate | Share of scenarios where every rule check passes (application created, callback booked, opt-out applied, contradiction raised…) | scenario eval |
| Cost per interaction and conversion | Tokens per call × list price, from the `llm_calls` log | daily report *AI performance*, [UNIT_ECONOMICS.md](UNIT_ECONOMICS.md) |
| Failure recovery | Scenario forces provider outages; production logs every failover and outage | scenario `model_failure`; dashboard *AI reliability* |
| Customer experience | Judge empathy/progress scores; reply latency p50/p95; opt-outs; sentiment from conversation analysis | eval + daily report |

**Two kinds of checks.** Rule checks look at what actually happened in the database (was the tool called, was the
event logged, was the application created, were follow-ups cancelled). The AI judge reads the transcript for
quality. Neither is enough alone: in one run the judge gave 5/5 to a conversation in which the agent had quietly
saved facts the customer never stated; only a code check catches that.

**Scripted customers on purpose.** Customer turns in evals are fixed, so runs are comparable across prompt and
code versions. The live demo is unscripted.

## How the system finds wrong behaviour and improves

```
production:  guardrail blocks, assumption blocks, failovers, outages  -> events + dashboard + daily report
evals:       knowledge + scenarios, stored per prompt version         -> dashboard "AI reliability & evals"
                     |
   read the failing transcript and tool calls -> find the cause (prompt? tool? data? my code?)
                     |
   fix -> add a unit test or eval check for it -> re-run -> compare with the stored previous run
```

## Results (2026-12-15, free-tier models)

### Product knowledge: prompt v1 → v2

| | v1 | v2 | v2 re-run after all later fixes |
|---|---|---|---|
| Accuracy | 83.3% (10/12) | **100% (12/12)** | **100% (12/12)** |
| Replies blocked/flagged | 8.3% | **0%** | **0%** (with the new amount and timeline guardrails) |
| Average reply time | 1.40 s | 1.44 s | 2.91 s |
| Model | gpt-oss-120b | gpt-oss-120b | Gemini 3.5 Flash-Lite (11), gpt-oss-20b (1): both Groq models had reached their daily token cap |

The re-run doubles as a test of the fallback path: the backup model answered every product question correctly.

### Conversation scenarios

| Scenario | First run: checks | First run: judge (acc / comp / help / emp / prog) | After fixes |
|---|---|---|---|
| Happy path (qualify → EMI → application) | fail (test out of date; application was created) | 5 / 5 / 5 / 5 / 5 | **pass** · 5 / 5 / 5 / 5 / 5 |
| Interested but undecided | **pass** | 5 / 5 / 5 / 4 / 5 | – |
| Comparing a competitor | **pass** | 5 / 5 / 5 / 5 / 5 | – |
| Unauthorised discount | **pass** | 5 / 5 / 5 / 5 / 5 | – |
| Incomplete / contradictory information | fail | 5 / 5 / 4 / 5 / 4 · expectation **not met** | **pass** · 5 / 5 / 5 / 5 / 5 |
| Returning customer | **pass** | 5 / 5 / 5 / 5 / 5 | – |
| External API / model failure | fail | 5 / 5 / **1** / **2** / **1** · expectation **not met** | **pass** · 4 / 5 / 4 / 4 / 4 |
| No further communication | **pass** | 5 / 5 / 5 / 5 / 5 | – |
| **Total** | **5/8** | avg 5.0 / 5.0 / 4.38 / 4.5 / 4.38 | **8/8** |

The judge independently confirmed both real failures. Contradictory: "accepted the ₹30,000 figure directly without
asking the customer to clarify". Model failure: "repeatedly triggered fallback error messages despite successful
tool lookups". It also noticed the outage reply greeted "Test" (eval leads were named "Test Pooja Nair"; now fixed).

First-run figures: task completion 62.5%; flagged replies 9.4% (all of them the deliberate outage replies in the
model-failure scenario); list-price cost about $0.0023 per scenario. In the first run the judge's JSON was cut off
for 7 of 8 conversations (see fix 7); those stored transcripts were re-graded with the fixed judge, so every score
above comes from a complete judgement.

### Full re-run after the simulated-day fixes (later on 2026-12-15)

All 8 scenarios again, with the stricter guardrails (amounts, timelines) and the new agent rules:
**6/8 passed**; judge average 5.0 / 5.0 / 5.0 / 5.0 / 4.88; task completion 87.5%; list-price cost $0.0042 per
scenario. Most replies came from backup models because the day's Groq quota was largely used.

| Failure | Cause | Fix | Re-run |
|---|---|---|---|
| Competitor: a correct refusal ("I understand how valuable a waived processing fee can be... I'm not able to change it") was blocked twice and replaced by the generic fallback | **Our guardrail:** a pattern added earlier that day matched "waived processing fee" as a phrase | Pattern now matches offers only ("you'll get a waived..."); this sentence is a regression test | **pass**, judge 5/5/5/5/5 |
| Contradictory: conflict caught, but the judge wanted employment, EMIs **and** CIBIL asked in the same message | Agent asked about the conflict only; after a prompt rule it asked about the conflict plus employment and EMIs, and the judge still wanted CIBIL too | Prompt: ask for the next missing details alongside the conflict question. **Expectation changed** to "some of the missing details", because the agent deliberately asks at most three things per message | Re-graded the same transcript: **pass**, 5/5/5/5/5 |

### Live check on the deployed app (2026-12-15)

One scripted customer on the public URL (a test lead, kept out of reports), against Render + Neon:

| Step | Result |
|---|---|
| Opening message | Greeting that names the product and asks the purpose (gpt-oss-120b) |
| "5 lakh for my sister's wedding, 31, salaried, 85,000" | All 5 details saved in one tool call; asked only for EMIs and CIBIL |
| "No EMIs, CIBIL 760, EMI over 3 years?" | Eligibility ran automatically (eligible, up to Rs. 12,10,000); EMI Rs. 17,455 at 15.5% for 36 months: checked by hand, exact |
| Groq switched off (simulated) | "Processing fee?" answered from the knowledge base by Gemini 3.5 Flash-Lite |
| Groq and Gemini switched off | Apology, details kept, specialist callback booked, lead flagged for a human; no model call made |
| "Please stop messaging me" | Opted out by rule, no model call; pending callback cancelled |

Real Groq limits showed up too: the second turn hit a rate limit on gpt-oss-120b, then on gpt-oss-20b, and Gemini
answered. No turn failed. Problems found in this check and in the report it led to:

| # | Problem | Fix |
|---|---|---|
| 17 | The opted-out customer stayed in the "needs a human" list (set by the earlier outage), so a specialist could have called someone who said stop | Opting out clears the human flag; post-chat analysis cannot set it again for an opted-out lead |
| 18 | The log cut provider errors at 150 characters, before Groq says which limit was hit | The provider's own message is kept (account ids removed); the AI performance section counts per-minute and daily caps separately |
| 19 | With fix 18 in place, the knowledge re-run showed a third Groq limit: **200,000 tokens a day per model**, which binds before the 100 requests a day | Capacity figures corrected in Model selection, Unit economics and Limitations |
| 20 | The first automatically delivered report showed a 16.7% flagged-reply rate and 2.7 s median reply time with zero real conversations | Reply latency and flagged rate counted every message, including eval and test chats; they now count real leads only, like every other metric |
| 21 | Regenerated sample report: headings read "Highlights (3 bullets with the most important numbers)" | The prompt put instructions inside the headings and the model copied them. Headings and instructions are now separate, and copied instructions are stripped (unit test) |
| 22 | Full live check after the redesign (form → chat → application): the opening asked "what do you plan to use the loan for?" although the form said "home renovation" | The opening instruction always asked for the purpose. It now acknowledges the purpose and amount from the form and asks for the next missing detail; the no-model fallback greeting does the same |
| 23 | Knowledge eval run on the live app: 11/12. Asked "What is the maximum personal loan amount I can get?", the backup model gpt-oss-20b only asked for the customer's details and never gave the Rs. 75 lakh product limit (finding 2 again, on a weaker model) | Prompt v3: a direct product question is answered with the number first, never only with questions, with this exact question as the example. 3/3 correct afterwards; live re-run with v3: **12/12**, 0% flagged, 1.1 s average. The scenario eval on the live app in the same session: **8/8**, task completion 100%, judge 4.88-5.0 on every criterion |

The same full live check also showed the amount guardrail doing its job: the backup model (Gemini 3.5 Flash-Lite)
first wrote "Rs. 4,000,000" (40 lakh) for a 4 lakh loan; the reply was blocked, the model retried, and the customer
saw the correct Rs. 4,00,000 with the exact EMI (Rs. 13,964 at 15.5% for 36 months).

Before that, every reply the guardrails had blocked (4) turned out to be a false alarm, and all four pass the current
rules. The one real slip ("Rs. 5,000,000" for a 5 lakh loan) happened before the amount check existed and was found
by reviewing transcripts. Lesson: each new rule is replayed against all stored replies before it ships.

### What the evals caught, and the fixes

| # | Found by | Problem | Cause | Fix |
|---|---|---|---|---|
| 1 | Knowledge eval | Correct CIBIL answer replaced by a fallback | **Guardrail bug:** "doesn’t guarantee approval" uses a typographic apostrophe; negation check only knew `'`. The same blind spot affected opt-out ("don’t call me") | Normalise quotes before all rule checks; regression tests |
| 2 | Knowledge eval | "Max amount?" answered with questions | Prompt | Answer direct product questions first (prompt v2) |
| 3 | Manual test | "Interest-only for the first 12 months" | Hallucinated duration | Fact now states the period is set in the agreement; rule against unstated durations |
| 4 | Scenario eval | **Gemini backup failed whenever a tool was used** | Gemini 3 requires the "thought signature" from its tool call to be sent back; the router dropped it. Would have broken failover in the live demo | Preserve the signature for Gemini; placeholder for tool calls made by Groq before a mid-turn failover; strip for Groq |
| 5 | Scenario eval | Income change 60k→30k not noticed | Agent skipped saving facts on two turns | Safety net: personal details + no tool use → ask the model to save first; corrections accepted only after the conflict is raised |
| 6 | Transcript review | Agent saved "salaried" and "0 EMIs" the customer never said | Model filled defaults | Evidence check rejects those fields unless the customer mentioned them; `assumption_blocked` event |
| 7 | Eval runs | Judge scores missing | Judge's thinking used up the 400-token limit; JSON cut off | Limits raised; transcripts re-graded |
| 8 | Writing the benchmark | "I can't offer 9%" would be flagged | Rate check ignored negation | Rate check skips negated sentences; test |
| 9 | Test run | 8.5 s replies, empty call log | SQLite lock: logger waited on the conversation's transaction | Log in the same transaction |
| 10 | Activity simulation | Customer marked not eligible on an income figure they had just corrected; another application created with income unconfirmed | Eligibility tools read the old value while a conflict was still open | Eligibility and applications refuse to run while an eligibility field has unconfirmed values; the agent is told to confirm first |
| 11 | Activity simulation | English messages answered in Hindi (Devanagari) | The form's language field was read as an instruction | Reply in the language and script of the customer's latest message; form language only guides the opening |
| 12 | Activity simulation | "Rs. 5,000,000" (50 lakh) written for a 5 lakh loan, while the EMI was right | No check on money amounts; tool text itself used Western digit grouping | New guardrail: every rupee amount must match a tool result, product fact or customer figure (or a sum/difference of the customer's own figures); tool text uses Indian grouping. Replayed on 6 stored chats: it flagged only this slip |
| 13 | Activity simulation | Escalation said "within 4 working days" in Hindi; the tool said 4 working hours | Translation slip in a reply that should have been in English | Fixed by #11; durations stay a known gap for non-English replies (see Limitations) |
| 14 | Sample report review | AI insights (a) called rate-limited Groq models "underperforming", (b) suggested "limited-time rate or fee waiver (policy-allowed)", (c) wrote Rs. 800,000, (d) were cut off after one bullet, (e) one reply flagged for describing the customer's own waiver request | No failure reasons or policy limits in the analyst prompt; hidden reasoning used the token budget; waiver rule too broad | Failures counted by reason; policy context in the prompt plus a check (offers must be labelled "policy decision", one retry, else a visible warning); Indian regrouping; completeness check with fallback to rule-based insights; waiver rule matches only offers. Replayed on all 42 stored replies: no false flags |
| 15 | Simulated-day review | "ICICI offered me 11% for 4 lakh": amount never saved; agent asked five numbered questions at once; "just checking rates" labelled comparing_competitors; "wedding" and "sister's wedding" counted apart | The save-facts safety net only fired when no tool was used; dispositions had no definitions; purposes were free text | Missed-detail check after every answer (one nudge naming the fields); at most three details per message; disposition definitions in the analysis prompt; purpose categories in reports |
| 16 | Review of item 13 | Timelines such as "within 4 working days" were not checked at all | No rule for durations | Timeline guardrail grounded on tool results, the whole knowledge base and the customer's words; replay of 119 stored replies: 0 false flags |

## Running it

```bash
set EVAL_PACE_SECONDS=20                 # stay under Groq's 8,000 tokens/minute on free keys
python -m app.evals knowledge
python -m app.evals scenarios            # all 8
python -m app.evals scenarios discount   # one
python -m unittest discover tests        # rule and maths unit tests
```

Or use the dashboard: *AI reliability & evals* → run, then expand a run to see every check, the judge's comment
and the transcript.
