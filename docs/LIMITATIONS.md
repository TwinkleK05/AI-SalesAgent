# Known limitations and improvement opportunities

## Limitations (honest list)

| Area | Limitation | Why it is acceptable for this demo | What production would need |
|---|---|---|---|
| Product data | Bajaj's site blocks automated access; rate range, fee, tenure and disbursal time come from aggregators and are marked *indicative* | The agent labels them as indicative; every fact is editable live from the dashboard | A feed from the lender's product team and the Key Fact Statement, with a version per change |
| Eligibility | Pre-screen uses public criteria plus **our assumptions** (50% EMI-to-income limit, CIBIL rate bands) | Clearly labelled "indicative, not an approval"; thresholds are editable | The lender's credit policy engine / bureau pull through an API |
| Channels | Web chat (+ browser voice) is live; WhatsApp/SMS/email follow-ups go to a **simulated outbox** | The assignment forbids contacting real people; all leads are synthetic | WhatsApp Business API / SMS gateway with DLT-registered templates; telephony for voice |
| Voice | Browser speech recognition: good in Chrome/Edge, missing in Firefox; English (India) only | Free and zero-setup | Streaming STT/TTS (e.g. Deepgram/ElevenLabs/Sarvam for Indian languages) over telephony, with barge-in |
| Languages | Replies follow the customer's Hindi/Hinglish, but guardrail and opt-out rules cover English plus a few Hindi phrases | Covers the demo cases | Opt-out and policy rules per supported language; evals per language |
| Free-tier quotas | Groq allows 100 requests and 200,000 tokens a day, and 8,000 tokens a minute, per model (the daily token cap binds first: about 25–30 customer turns per model); heavy use falls back to the next model | Failover is automatic and visible on the dashboard | Paid tier or a dedicated deployment; quota alerts |
| Guardrails | Rules catch rates outside the published range, discounts, approval promises, competitor numbers, claims to be human, rupee amounts and hour/day/week timelines that no tool result, fact or customer message supports. Gaps: a wrong but in-range rate; a month/year figure that happens to equal another known number; a wrong amount equal to some other known figure; numbers written in Devanagari or as Hindi words | Product numbers come from tools; replaying 119 stored replies flagged only the one real slip | An LLM fact-check pass against the knowledge base and tool results; rules per supported language; sample human QA |
| Analysis cadence | Intent/sentiment/objections are extracted once per conversation, not per message | Saves free-tier quota | Lightweight per-message classifier for real-time routing |
| Lead scoring | Transparent heuristic weights, not a trained model | No labelled outcome history exists for a new deployment | Train on real outcomes (application → sanction → repayment) and recalibrate monthly |
| Scheduler | GitHub Actions cron can be delayed by several minutes; free Render instance takes ~1 minute to wake | Follow-ups and reports are not minute-critical | Always-on worker or managed queue |
| Report delivery | The daily report is delivered as a GitHub issue in the (public) repository; email needs a Gmail app password, which is optional and not set in the live demo | Free, no extra account, and the data is synthetic; the full report and lead details stay behind the dashboard login | Email or Slack to named managers, with the report behind SSO |
| Auth | One shared admin account (sign-in page, signed session cookie), plus open reviewer access for the assignment review (`REVIEWER_ACCESS=off` closes it) | Demo | SSO, roles (agent / manager / compliance), audit of admin actions |
| Data protection | Synthetic data only; no encryption-at-rest configuration beyond the provider's default | No real personal data | DPDP Act compliance: consent records, retention limits, PII masking in logs and prompts |
| Concurrency | Single web instance; in-process circuit breaker state | Demo traffic | Shared state (Redis) for cooldowns and rate limits across instances |
| Abuse protection | Public lead form and chat are open; per-visitor limits (30 leads/hour, 40 messages/10 min per IP, 150 messages/day per lead) are kept in memory and reset on restart | Stops one script from using up the shared free AI quota during a demo | CAPTCHA on the form, OTP-verified phone before chat, shared rate limiter (Redis/API gateway) |

## Improvement opportunities (in priority order)

1. **Approved concession rules.** Today every discount request ends in a human escalation. A rule
   the business approves (for example a processing-fee concession for CIBIL 780+ with income above a threshold)
   would let the agent close those deals without a human, and the guardrail would allow exactly that concession.
2. **Document collection in chat.** Most drop-off in a personal-loan funnel happens at documents. Let the
   customer upload KYC and salary slips in the chat, with OCR checks.
3. **Real channels.** WhatsApp first: it is the customer's preferred channel in most of the synthetic leads,
   and in India generally.
4. **Prompt and model A/B testing.** The eval suite already stores results per prompt version; run two versions
   on live traffic and compare conversion, not just eval scores.
5. **Collections link.** Feed repayment outcomes back into lead scoring: the business goal is loans that get
   repaid, not just applications. This is where a sales agent and CredResolve's collections platform meet.
