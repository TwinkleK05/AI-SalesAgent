# Business problem and solution

**Business chosen:** Bajaj Finserv personal loans (Bajaj Finance Ltd, one of India's largest NBFCs).
This is a demo built on public product information; it is not affiliated with Bajaj Finserv and uses synthetic customers only.

**Why this business:** CredResolve recovers loans for banks, NBFCs and fintechs. A personal-loan sales agent
works with the same customers, at the start of the loan's life instead of the end. Selling responsibly at the
start (not lending more than a customer can repay) is what makes collections easier later, and that is the
idea this demo is built around.

## 1. The product

| | |
|---|---|
| Product | Unsecured personal loan, up to Rs. 75 lakh, no collateral or guarantor |
| Variants | **Term Loan** (fixed EMI) · **Flexi Term / Dropline** (withdraw and prepay freely within a limit; interest only on the amount used) · **Flexi Hybrid** (Flexi, with interest-only EMIs early in the tenure) |
| Price | Interest about 10%–31% p.a., set by the lender per customer; processing fee up to about 3.93% |
| Eligibility | Indian, age 21–80 at maturity, CIBIL usually 650+, salaried or self-employed, minimum income by city |
| Process | Online application, KYC and income documents, verification, sanction, disbursal |

Every figure lives in an editable knowledge base with its source and a `verified` flag (see `data/knowledge_base.json`).
Bajaj's website blocks automated access, so some figures come from aggregator sites; those are marked *indicative*
and the agent presents them that way ("up to", "the Key Fact Statement is final").

## 2. Target customer segments

| Segment | Typical need | What they care about |
|---|---|---|
| Salaried professionals, 25–40, metro and tier-2 cities | Wedding, travel, renovation, gadgets | Speed, EMI size, fully online process |
| Salaried, 35–55, family responsibilities | Medical emergency, children's education | Speed, certainty, low early EMIs |
| Self-employed / small business owners | Working capital, expansion, stock | Flexibility to withdraw and prepay (Flexi) |
| Customers carrying credit-card debt | Debt consolidation | Lower total interest, one EMI |
| Thin-file / low-CIBIL applicants | Any | Honest answer on eligibility; how to improve |

## 3. The current sales journey (typical NBFC personal-loan funnel)

```
Lead sources: website/app enquiry, ads, partner apps, referrals, pre-approved offers to existing customers
   -> first contact (tele-caller or DSA call)          <- leads go cold if this is slow
   -> needs discovery + eligibility questions
   -> offer: amount, rate band, tenure, variant, EMI
   -> objections (rate, fees, "let me think", competitor offer)
   -> application + KYC + income documents             <- drop-off: document hassle
   -> verification and credit decision (lender)
   -> sanction and disbursal
```

## 4. Pain points

| Pain point | Effect |
|---|---|
| **Slow first contact.** Enquiries arrive around the clock; callers work office hours | Interest cools; the customer applies elsewhere |
| **Expensive human effort.** Tele-callers spend most of their time on unqualified or unreachable leads | High cost per sanctioned loan |
| **Inconsistent product answers** | Mis-selling risk, complaints, compliance exposure |
| **Weak follow-up discipline.** Callbacks forgotten, too many or too few reminders | Lost sales; annoyed customers; consent breaches |
| **Mis-selling pressure.** Loans pushed to people who cannot repay | Future defaults, which is the problem CredResolve's clients face in collections |
| **No visibility into why sales are lost** | Managers can't fix the right thing |

## 5. Common objections

High interest rate · processing fee · "I need to think / ask family" · "another bank offered less" · "can you give a discount" ·
document hassle · "am I even eligible?" · data privacy and trust · "the amount offered is too low".

## 6. What counts as a conversion

- **Primary conversion: application created.** The customer passed the eligibility pre-screen, agreed to an
  amount, tenure and variant, and an application was opened with a document checklist. The agent cannot
  approve or disburse; that is the lender's credit decision.
- **Secondary outcomes** (tracked in the funnel): engaged (replied), qualified (eligible on pre-screen),
  callback scheduled, handed to a human specialist.
- **A good non-conversion is also an outcome:** an ineligible customer told honestly why, or a customer who
  opted out and was never contacted again.

## 7. Where AI creates measurable value

| Lever | How the agent does it | Metric it moves |
|---|---|---|
| Speed to lead | Replies in seconds, 24x7; first outreach scheduled as soon as a lead arrives (respecting quiet hours) | Contacted→engaged rate |
| Qualification at scale | Collects details conversationally, runs a deterministic eligibility and affordability check | Engaged→qualified rate; human time per sanction |
| Consistent, accurate answers | Facts come from the knowledge base and calculators; guardrails block invented rates, discounts and approval promises | Flagged-reply rate, knowledge accuracy |
| Objection handling | Playbook in the prompt; analytics show which objections lose deals | Qualified→application rate |
| Follow-up discipline | Engine decides who, when, which channel and when to stop; consent, opt-out and quiet hours enforced in code | Follow-up conversion; opt-out complaints = 0 |
| Human time on the right leads | High-value, angry, discount and stuck conversations go to humans with full context | Applications per human hour |
| Management visibility | Daily AI-written report with patterns, problems and recommended actions | Faster fixes to the funnel |
| Cost | Measured about Rs. 0.2 of model cost per conversation at list prices (zero on free tiers) vs roughly Rs. 28 per connected tele-caller conversation (assumed) | Cost per application (see [UNIT_ECONOMICS.md](UNIT_ECONOMICS.md)) |

## 8. Solution in one paragraph

Leads arrive from a web form, a webhook or a CSV upload. The AI agent ("Riya") starts the conversation,
understands the need, collects eligibility details, runs exact eligibility and EMI calculations through tools,
recommends a variant, handles objections and opens an application. When the customer needs time, it books a
callback. When it shouldn't continue alone, it hands off to a human. After each chat an analysis step records
the summary, intent, sentiment, objections, disposition and a lead score. An hourly follow-up engine contacts
the right leads on the right channel within consent rules. A daily report turns all of it into insights and
actions for the sales manager. Every step is logged as an audit trail.
