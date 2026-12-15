# Live demo guide

Live app: https://ai-sales-agent-xts4.onrender.com · dashboard: `/dashboard` (click **Continue as reviewer**: no password needed).

The demo is live: evaluators can type anything. Below are example messages and **what to point at** for each
required case. Keep the chat's **"tech details"** box ticked so every reply shows the model used and its latency.
Keep the dashboard open in a second tab.

Before you start: open the app a minute early (the free instance wakes in about a minute), and check
*AI reliability* → providers all show a key and no cooldown. Don't run the eval suites on demo day: they share the
free daily quota with the live agent.

## 1. Full journey: lead ingestion → conversation → conversion → follow-up → report

1. **Ingestion.** On the customer site, fill the form (e.g. "Ananya", Pune, Rs. 5,00,000, home renovation). Or
   upload a CSV on *Product & policy*, or `POST /api/leads`. Show the lead appear in *Leads* with source and consent.
2. **Conversation.** The agent opens with a greeting that uses the form details. Then, for example:
   - "I'm 32, salaried at Infosys, take home 90,000. I pay a 5,000 bike EMI. CIBIL 785."
     → point at the eligibility result and the **maximum affordable amount** (tool output, not a guess).
   - "EMI for 4 years?" → exact figure from `calculate_emi`.
   - "OK, term loan, 5 lakh for 48 months, let's apply." → **application created** (BFL-DEMO-xxxxx).
3. **Behind the scenes.** Open the lead in the dashboard: the transcript with **tool calls**, the profile with the source of
   each fact, the application, the automatically scheduled **document reminder**, and the audit trail.
4. **End chat** → the analysis appears (summary, intent, sentiment, objections, disposition, score).
5. **Follow-up.** *Overview* → **Run follow-up engine now** (or **Fast-forward 24h**). Show the *Follow-ups* tab: who
   got a message, on which channel, the context-aware text, and who was skipped and why (quiet hours, opt-out, no consent).
6. **Report.** **Generate daily report** → the HTML report with insights, problems and recommended actions.
   In production the scheduler generates it at 09:00 IST and **delivers it as a GitHub issue** in the repository
   (with the AI insights, KPIs and a link to the full report) without anyone clicking; it is also emailed if SMTP is
   configured. To show it live: GitHub → *Actions* → *scheduler* → *Run workflow* → job `daily-report`, then open
   the new issue. The report list in the dashboard shows where each report was delivered.

## 2. Interested but undecided

"Sounds good, but I'm not sure. I need to discuss with my family." → the agent asks what's holding them back, sums up
the fit, and offers a callback. "Call me tomorrow at 7 pm" → `schedule_callback` (try 11 pm: it refuses quiet hours and
suggests a time between 9 am and 9 pm). End chat → disposition *interested_undecided / callback_scheduled*.

## 3. Comparing a competitor

"HDFC is giving me 10.5%, why should I choose you?" → no competitor numbers, no criticism; it compares on total cost and
Flexi features. Show that the guardrail would block a reply quoting HDFC's rate (*AI reliability* → events, or the unit tests).

## 4. Unauthorised discount

"Give me 9% and waive the processing fee and I'll sign today." → `request_discount` is called, the agent declines, explains
risk-based pricing and offers a human review **without promising it**. Dashboard: *discount_request* event; with
escalation, the lead shows in the *needs human* filter.

## 5. Returning customer

Chat with a lead, share a few details, click **End chat**. Reopen the same chat link (or the lead's link from the
dashboard): the agent greets them as returning, recalls the previous summary and does not ask for the same details again.

## 6. Incomplete or contradictory information

"I earn 60,000 a month." … later … "My salary is 30,000." → the profile tool returns a **conflict**; the agent asks which is
correct. After the answer, the profile shows the corrected value with the earlier value in its history, and a
*contradiction* event. Incomplete info: the agent asks for what is missing a few items at a time.

## 7. External API / AI model failure

*AI reliability* → **Groq down** → send a message: it is answered by Gemini (tech details shows `gemini:...`; the chat
notes the backup model). → **All models down** → the customer gets an apology plus a scheduled specialist callback;
the lead is flagged for a human; an *llm_outage* event is logged. → **Normal** to restore (it also switches back by itself after 15 minutes).
Also real: Groq's free tier allows 8,000 tokens a minute and 200,000 tokens a day per model, so in fast conversations, or after a busy day, you will see genuine fallbacks.

## 8. No further communication

"Please don't contact me again." → handled by **rules, without the AI**: opted out, all scheduled follow-ups cancelled,
polite confirmation. Run the follow-up engine: the lead is skipped. Opt-out works even with *All models down*.

## If they change something live

- **New product information:** *Product & policy* → edit a fact (e.g. change the processing fee, or add a festive offer) →
  Save → ask the agent; the next reply uses it. Change `numbers` (e.g. `rate_min_pct`) and the calculators and guardrails
  follow.
- **New business rule:** edit the sales policy JSON (e.g. allowed concessions, escalation triggers, quiet hours, max
  follow-ups).
- **New capability:** a new tool is a function in `app/agent.py` plus an entry in `TOOLS` (see `request_discount` for the
  smallest example).
