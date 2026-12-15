"""Business intelligence: metrics from the database, AI-written insights, daily management report.

The numbers are computed in code (exact). The LLM only interprets them: patterns, problems and
recommended actions. If the LLM is unavailable, rule-based insights are produced instead, so the
daily report is always delivered.
"""
import html
import re
import json
import smtplib
import statistics
from collections import Counter
from datetime import timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from . import config, llm, loans
from .config import IST, now_ist, utcnow
from .db import Application, Conversation, Event, FollowUp, Lead, LLMCall, Report

USD_TO_INR = 85.0  # approximate; for display only


def _pct(a, b):
    return round(100 * a / b, 1) if b else 0.0


def compute_metrics(s, since_hours: int = 24) -> dict:
    since = utcnow() - timedelta(hours=since_hours)
    leads = s.query(Lead).filter(Lead.is_test.is_(False)).all()
    lead_ids = {l.id for l in leads}
    convs = [c for c in s.query(Conversation).all() if c.lead_id in lead_ids]
    engaged_ids = {c.lead_id for c in convs if any(m.role == "user" for m in c.messages)}
    apps = [a for a in s.query(Application).all() if a.lead_id in lead_ids]
    app_ids = {a.lead_id for a in apps}
    qualified_ids = {l.id for l in leads if l.fact("eligibility") in ("eligible", "eligible_lower_amount")} | app_ids
    contacted_ids = {l.id for l in leads if l.status != "new"} | engaged_ids
    analyses = [c.analysis for c in convs if c.analysis]
    events = [e for e in s.query(Event).all() if e.lead_id in lead_ids]
    ev = Counter(e.type for e in events)
    ev_today = Counter(e.type for e in events if e.created_at >= since)
    fus = [f for f in s.query(FollowUp).all() if f.lead_id in lead_ids]

    # Product demand
    purposes = Counter(purpose_category(l.fact("loan_purpose")) for l in leads if l.fact("loan_purpose"))
    buckets = Counter()
    for l in leads:
        amt = l.fact("loan_amount")
        if amt:
            buckets["< 2 lakh" if amt < 2e5 else "2-5 lakh" if amt < 5e5 else "5-10 lakh" if amt < 1e6
                    else "10-25 lakh" if amt < 2.5e6 else "25 lakh +"] += 1
    not_eligible_reasons = Counter()
    for e in events:
        if e.type == "eligibility_checked" and e.detail.get("decision") == "not_eligible":
            for r in e.detail.get("reasons", []):
                not_eligible_reasons[r.split(" is ")[0].split(" would ")[0][:60]] += 1

    # AI performance
    calls = s.query(LLMCall).filter(LLMCall.is_test.is_(False)).all()
    calls_today = [c for c in calls if c.created_at >= since]
    replies = [m for c in convs for m in c.messages if m.role == "assistant"]  # real leads only, like everything else
    turn_lat = [m.latency_ms for m in replies if (m.latency_ms or 0) > 0]
    assistant_msgs = len(replies)
    flagged = sum(1 for m in replies if m.flagged)
    cost = sum(c.cost_usd for c in calls)
    n_conv = len([c for c in convs if any(m.role == "user" for m in c.messages)])

    by_provider = {}
    for c in calls:
        p = by_provider.setdefault(f"{c.provider}:{c.model}", {"calls": 0, "ok": 0, "fallback": 0, "lat": [],
                                                              "failures": Counter()})
        p["calls"] += 1
        if not c.success:
            p["failures"][_failure_kind(c.error)] += 1
        p["ok"] += c.success
        p["fallback"] += c.was_fallback and c.success
        if c.success:
            p["lat"].append(c.latency_ms)
    providers = {k: {"calls": v["calls"], "success_rate_pct": _pct(v["ok"], v["calls"]),
                     "served_as_fallback": v["fallback"],
                     "median_latency_ms": int(statistics.median(v["lat"])) if v["lat"] else None,
                     "failures_by_reason": dict(v["failures"])}
                 for k, v in by_provider.items()}

    top_leads = sorted([l for l in leads if not l.opted_out and l.status not in ("lost", "not_eligible",
                                                                                 "application_created")],
                       key=lambda l: -l.score)[:8]
    # Lead summaries and follow-up recommendations: the latest analysed conversation and the next scheduled contact.
    latest = {}
    for c in convs:
        if c.analysis and (c.lead_id not in latest or c.id > latest[c.lead_id].id):
            latest[c.lead_id] = c
    next_fu = {}
    for f in fus:
        if f.status == "scheduled" and (f.lead_id not in next_fu or f.due_at < next_fu[f.lead_id].due_at):
            next_fu[f.lead_id] = f

    def lead_row(l: Lead) -> dict:
        conv, fu = latest.get(l.id), next_fu.get(l.id)
        return {"id": l.id, "name": l.name, "status": l.status, "disposition": l.disposition, "score": l.score,
                "needs_human": l.needs_human,
                "summary": (conv.summary or "")[:260] if conv else None,
                "next_action": (conv.analysis.get("next_best_action") or "")[:160] if conv else None,
                "next_contact": (f"{fu.due_at.replace(tzinfo=timezone.utc).astimezone(IST):%d %b %H:%M} IST, "
                                 f"{fu.channel}") if fu else None}

    return {
        "generated_at_ist": now_ist().strftime("%d %b %Y %H:%M"),
        "window_hours": since_hours,
        "leads": {"total": len(leads), "new_in_window": sum(1 for l in leads if l.created_at >= since),
                  "by_status": dict(Counter(l.status for l in leads)),
                  "needs_human_open": sum(1 for l in leads if l.needs_human and not l.opted_out)},
        "funnel": {"ingested": len(leads), "contacted": len(contacted_ids), "engaged": len(engaged_ids),
                   "qualified": len(qualified_ids), "application_created": len(app_ids)},
        "conversion": {"contacted_to_engaged_pct": _pct(len(engaged_ids), len(contacted_ids)),
                       "engaged_to_qualified_pct": _pct(len(qualified_ids & engaged_ids), len(engaged_ids)),
                       "qualified_to_application_pct": _pct(len(app_ids), len(qualified_ids)),
                       "overall_lead_to_application_pct": _pct(len(app_ids), len(leads)),
                       "applications_in_window": sum(1 for a in apps if a.created_at >= since)},
        "dispositions": dict(Counter(l.disposition for l in leads if l.disposition)),
        "intents": dict(Counter(a.get("intent") for a in analyses if a.get("intent"))),
        "sentiment": dict(Counter(a.get("sentiment") for a in analyses if a.get("sentiment"))),
        "objections": dict(Counter(o for a in analyses for o in a.get("objections") or []).most_common()),
        "competitors_mentioned": dict(Counter(c for a in analyses for c in a.get("competitors_mentioned") or [])),
        "product_demand": {
            "variants_applied": dict(Counter(a.variant for a in apps)),
            "loan_purposes": dict(purposes.most_common(8)),
            "amount_buckets": dict(buckets),
            "application_value_total_inr": sum(a.amount for a in apps),
            "avg_application_inr": int(statistics.mean([a.amount for a in apps])) if apps else 0},
        "lost": {"lost_reasons": dict(Counter(l.lost_reason for l in leads if l.lost_reason)),
                 "not_eligible_reasons": dict(not_eligible_reasons),
                 "opted_out": sum(1 for l in leads if l.opted_out)},
        "followups": {"sent_total": sum(1 for f in fus if f.status == "sent"),
                      "sent_in_window": sum(1 for f in fus if f.status == "sent" and f.sent_at and f.sent_at >= since),
                      "to_human_queue": sum(1 for f in fus if f.status == "to_human"),
                      "scheduled_pending": sum(1 for f in fus if f.status == "scheduled"),
                      "cancelled": sum(1 for f in fus if f.status in ("cancelled", "skipped")),
                      "by_channel": dict(Counter(f.channel for f in fus if f.status in ("sent", "to_human")))},
        "risk_and_compliance": {"discount_requests": ev["discount_request"], "contradictions_detected": ev["contradiction"],
                                "escalations": ev["escalation"], "opt_outs": ev["opt_out"],
                                "guardrail_blocks": ev["guardrail_block"], "llm_outages": ev["llm_outage"],
                                "in_window": {k: ev_today[k] for k in ("discount_request", "escalation", "opt_out",
                                                                       "guardrail_block", "llm_outage") if ev_today[k]}},
        "ai": {"llm_calls": len(calls), "llm_calls_in_window": len(calls_today),
               "success_rate_pct": _pct(sum(c.success for c in calls), len(calls)),
               "fallback_served": sum(1 for c in calls if c.was_fallback and c.success),
               "failed_calls": sum(1 for c in calls if not c.success),
               "providers": providers,
               "reply_latency_ms": {"median": int(statistics.median(turn_lat)) if turn_lat else None,
                                    "p95": int(sorted(turn_lat)[int(0.95 * (len(turn_lat) - 1))]) if turn_lat else None},
               "tokens": {"prompt": sum(c.prompt_tokens for c in calls), "completion": sum(c.completion_tokens for c in calls)},
               "flagged_reply_rate_pct": _pct(flagged, assistant_msgs),
               "cost": {"actual_usd": 0.0, "note": "Free tiers: actual spend is zero. Below is the list-price equivalent.",
                        "list_price_total_usd": round(cost, 4),
                        "per_conversation_inr": round(cost / n_conv * USD_TO_INR, 2) if n_conv else None,
                        "per_application_inr": round(cost / len(app_ids) * USD_TO_INR, 2) if app_ids else None}},
        "top_open_leads": [lead_row(l) for l in top_leads],
    }


# Free-text purposes ("sister's wedding", "marriage") grouped so demand can be counted.
PURPOSE_CATEGORIES = [
    ("wedding", r"wedding|marriage|shaadi|shadi"),
    ("medical", r"medical|hospital|surgery|treatment|health|bills? .*doctor"),
    ("education", r"education|college|university|course|fees? for|study|studies|school"),
    ("home renovation", r"renovat|repair|home improvement|interior|furnish|construction"),
    ("debt consolidation", r"debt|credit card|consolidat|repay .*loan|clear .*dues"),
    ("business", r"business|\bshop\b|shopkeeper|\bstock\b|inventory|pharmacy|working capital|expansion"),
    ("travel", r"travel|trip|holiday|vacation|tour"),
    ("vehicle", r"\bcar\b|\bbike\b|vehicle|scooter"),
    ("gadgets/consumer", r"phone|laptop|gadget|appliance|electronics"),
    ("rent/deposit", r"\brent\b|deposit"),
]


def purpose_category(purpose: str | None) -> str:
    low = (purpose or "").lower()
    for name, pattern in PURPOSE_CATEGORIES:
        if re.search(pattern, low):
            return name
    return "other" if low.strip() else "unknown"


def _failure_kind(error: str | None) -> str:
    e = (error or "").lower()
    if "rate_limited" in e or "429" in e:
        if "per minute" in e or "perminute" in e or "(tpm)" in e or "(rpm)" in e:
            return "rate_limited (per-minute cap)"
        if "per day" in e or "perday" in e or "(rpd)" in e or "(tpd)" in e:
            return "rate_limited (daily cap)"
    for kind in ("simulated", "rate_limited", "timeout", "auth", "not_found", "bad_request", "server"):
        if kind in e:
            return kind
    return "429_rate_limited" if "429" in e else "other"


_WESTERN = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?!\d|,\d)")


def indian_grouping(text: str) -> str:
    """Regroup amounts a model wrote the Western way (800,000 -> 8,00,000). Same value, Indian format."""
    def fix(m):
        n = int(m.group(0).replace(",", ""))
        return loans.inr(n) if n >= 100000 else m.group(0)
    return _WESTERN.sub(fix, text)


def rule_insights(m: dict) -> str:
    out = ["### Highlights"]
    f, c = m["funnel"], m["conversion"]
    out.append(f"- {f['ingested']} leads, {f['engaged']} engaged, {f['qualified']} qualified, "
               f"{f['application_created']} applications ({c['overall_lead_to_application_pct']}% overall).")
    out.append("### Problems and actions")
    if m["objections"]:
        top, n = next(iter(m["objections"].items()))
        out.append(f"- Most common objection: **{top}** ({n}). Review the playbook answer for it.")
    if c["contacted_to_engaged_pct"] < 40 and f["contacted"]:
        out.append(f"- Only {c['contacted_to_engaged_pct']}% of contacted leads replied. Test a different first message or channel.")
    if m["leads"]["needs_human_open"]:
        out.append(f"- {m['leads']['needs_human_open']} leads are waiting for a human specialist. Clear this queue first.")
    if m["risk_and_compliance"]["discount_requests"]:
        out.append(f"- {m['risk_and_compliance']['discount_requests']} discount requests. Policy decision for "
                   "management: an approved, rule-based offer (e.g. fee concession for CIBIL 780+) would let the agent "
                   "close without escalating.")
    if m["ai"]["fallback_served"]:
        out.append(f"- Backup model served {m['ai']['fallback_served']} calls. Check the primary model's quota.")
    out.append("_(Rule-based insights: the AI analyst was unavailable.)_")
    return "\n".join(out)


def ai_insights(s, m: dict) -> str:
    prompt = f"""You are the sales analyst for an AI agent selling Bajaj Finserv personal loans. Below are today's metrics
(JSON). Write a management report in Markdown with exactly these four headings, written exactly like this:
### Highlights
### Patterns
### Problems
### Recommended actions
Under Highlights: 3 bullets with the most important numbers. Under Patterns: what the data shows about customers,
objections, demand and channels. Under Problems: what is going wrong, with evidence. Under Recommended actions:
3-5 specific actions, each tied to a metric it should move.
Be concrete and short. Use only numbers present in the data; do not invent any. If the data is small, say so.
Write money the Indian way (Rs. 8,00,000 or Rs. 8 lakh).
Context for reading the data:
- Model failures with reason rate_limited are free-tier quota limits, not poor model quality; the router already
  moves to the next model automatically. Judge models by success when they had quota and by reply latency.
- The agent may not give discounts, waive fees or promise approval. Recommend actions the team can take within that
  policy. If you suggest changing the policy itself (e.g. an approved fee concession), label it "policy decision".

METRICS:
{json.dumps(m, default=str)[:12000]}"""
    messages = [{"role": "user", "content": prompt}]
    # Generous limit: some models spend part of it on hidden reasoning before writing.
    res = llm.chat(messages, tier="main", purpose="report", temperature=0.3, max_tokens=4000, db=s)
    text = res.content
    if not _complete(text):  # cut off or sections missing: one more try, then the caller uses rule-based insights
        res = llm.chat(messages, tier="main", purpose="report_retry", temperature=0.3, max_tokens=6000, db=s)
        text = res.content
        if not _complete(text):
            raise llm.LLMUnavailable("AI report incomplete twice")
    if _off_policy(text):  # one corrective retry, as for customer replies
        res = llm.chat(messages + [{"role": "assistant", "content": text}, {"role": "user", "content":
                       "Policy check: the agent cannot offer discounts, fee waivers, special rates or limited-time "
                       "offers. Rewrite the report: drop those suggestions, or keep one only if it is clearly labelled "
                       "\"policy decision\" for management. Return the full report only."}],
                       tier="main", purpose="report_retry", temperature=0.2, max_tokens=4000, db=s)
        text = res.content if _complete(res.content) else text
        if _off_policy(text):
            text = ("**Note:** a suggestion below involves a discount or waiver, which the current sales policy does "
                    "not allow. Treat it as a question for management, not an action.\n\n" + text)
    return indian_grouping(clean_headings(text))


def clean_headings(text: str) -> str:
    """Drop instructions a model copied into a heading ("### Highlights (3 bullets ...)" -> "### Highlights")."""
    return re.sub(r"^(#{1,4}[ \t]*[^\n(]*?)[ \t]*\([^)\n]*\)[ \t]*$", r"\1", text, flags=re.M)


def _complete(text: str | None) -> bool:
    """All four sections present and the last one has content (catches replies cut off by the token limit)."""
    low = (text or "").lower()
    heads = [low.find(h) for h in ("highlights", "patterns", "problems", "recommended actions")]
    return all(i >= 0 for i in heads) and len(low[heads[-1]:].strip()) > 80


_OFFER = re.compile(r"\b(waive[rds]?|waiving|discount(ed|s)?|concession|cashback|limited[- ]time|special rate|"
                    r"lower(ed)? rate|rate cut|fee reduction|pre-?approved)\b", re.I)


def _off_policy(text: str) -> bool:
    """A recommendation that relies on a discount/waiver must be labelled as a policy decision."""
    for line in text.splitlines():
        # Counting what customers asked for ("2 discount requests", intent "wants_discount") is not an offer.
        low = re.sub(r"\b(discount|waiver|concession)s?[_ -](requests?|asks?|requested)\b|\bwants?[_ ]discounts?\b",
                     "", line.lower())
        if _OFFER.search(low) and "policy decision" not in low and not re.search(
                r"\b(no|not|without|cannot|can't|never|avoid|request(s|ed)?|asked)\b[^.]{0,40}" + _OFFER.pattern, low):
            return True
    return False


def _md_to_html(md: str) -> str:
    """Small Markdown subset for the model's insights: headings, bullets, bold/italic, tables."""
    out, in_list, table_rows = [], False, []

    def flush_table():
        if table_rows:
            head, *body = table_rows
            out.append("<table><tr>" + "".join(f"<th>{c}</th>" for c in head) + "</tr>" +
                       "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in body) + "</table>")
            table_rows.clear()

    for line in md.splitlines():
        t = html.escape(line.strip())
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<![\w])_(.+?)_(?![\w])", r"<i>\1</i>", t)
        t = re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"<i>\1</i>", t)
        if t.startswith("|") and t.endswith("|"):
            cells = [c.strip() for c in t.strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):  # skip the |---| separator row
                table_rows.append(cells)
            continue
        flush_table()
        if t.startswith("- ") or t.startswith("* "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{t[2:]}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if t.startswith("#"):
            out.append(f"<h3>{t.lstrip('#').strip()}</h3>")
        elif t:
            out.append(f"<p>{t}</p>")
    flush_table()
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def render_html(m: dict, insights_md: str) -> str:
    f, c, ai = m["funnel"], m["conversion"], m["ai"]

    def table(d: dict, h1="Item", h2="Count"):
        if not d:
            return "<p style='color:#777'>No data yet.</p>"
        rows = "".join(f"<tr><td>{html.escape(str(k))}</td><td style='text-align:right'>{html.escape(str(v))}</td></tr>"
                       for k, v in d.items())
        return f"<table><tr><th>{h1}</th><th>{h2}</th></tr>{rows}</table>"

    funnel_rows = "".join(
        f"<tr><td>{k.replace('_', ' ').title()}</td><td style='text-align:right'>{v}</td>"
        f"<td><div style='background:#2370cd;border-radius:0 4px 4px 0;height:10px;width:{max(2, int(200 * v / max(1, f['ingested'])))}px'></div></td></tr>"
        for k, v in f.items())
    esc = lambda x: html.escape(str(x)) if x else "-"
    leads_rows = "".join(f"<tr><td>{html.escape(l['name'])}</td><td>{l['status']}<br><small>{l['disposition'] or '-'}</small></td>"
                         f"<td style='text-align:right'>{l['score']:.0f}</td><td>{'yes' if l['needs_human'] else ''}</td>"
                         f"<td><small>{esc(l.get('summary'))}</small></td>"
                         f"<td><small>{esc(l.get('next_action'))}<br><b>Next contact:</b> {esc(l.get('next_contact'))}</small></td></tr>"
                         for l in m["top_open_leads"])
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Daily sales report</title><style>
body{{font-family:Segoe UI,Arial,sans-serif;max-width:860px;margin:24px auto;color:#1b1f24;padding:0 16px}}
h1{{font-size:22px;margin-bottom:4px}} h2{{font-size:17px;margin-top:28px;border-bottom:1px solid #ddd;padding-bottom:4px}}
h3{{font-size:15px;margin:16px 0 6px}} table{{border-collapse:collapse;margin:6px 0;min-width:320px}}
td,th{{border-bottom:1px solid #eee;padding:5px 10px;font-size:14px;text-align:left}} .kpis{{display:flex;gap:12px;flex-wrap:wrap}}
.kpi{{border:1px solid #e3e3e3;border-radius:8px;padding:10px 14px;min-width:130px}} .kpi b{{display:block;font-size:22px}}
.note{{color:#666;font-size:12px}}</style></head><body>
<h1>AI Sales Agent - Daily Management Report</h1>
<div class="note">Bajaj Finserv Personal Loans (demo, synthetic data) &middot; generated {m['generated_at_ist']} IST &middot; window: last {m['window_hours']}h for "today" figures</div>
<div class="kpis" style="margin-top:14px">
<div class="kpi"><b>{f['ingested']}</b>Leads</div><div class="kpi"><b>{f['engaged']}</b>Engaged</div>
<div class="kpi"><b>{f['application_created']}</b>Applications</div>
<div class="kpi"><b>{c['overall_lead_to_application_pct']}%</b>Lead to application</div>
<div class="kpi"><b>{ai['reply_latency_ms']['median'] or '-'} ms</b>Median reply time</div>
<div class="kpi"><b>Rs. {ai['cost']['per_conversation_inr'] if ai['cost']['per_conversation_inr'] is not None else '-'}</b>AI cost / conversation*</div></div>
<h2>Insights and recommended actions</h2><div class="note">Written by the AI analyst from the metrics in this report; targets are its suggestions. Every table below is computed directly from the database.</div>{_md_to_html(insights_md)}
<h2>Funnel</h2><table>{funnel_rows}</table>
<h2>Objections</h2>{table(m['objections'], 'Objection')}
<h2>Dispositions</h2>{table(m['dispositions'], 'Disposition')}
<h2>Product demand</h2><h3>Loan purposes</h3>{table(m['product_demand']['loan_purposes'], 'Purpose')}
<h3>Requested amounts</h3>{table(m['product_demand']['amount_buckets'], 'Amount')}
<h3>Variants applied for</h3>{table(m['product_demand']['variants_applied'], 'Variant')}
<h2>Lost sales</h2>{table(m['lost']['lost_reasons'], 'Lost reason')}{table(m['lost']['not_eligible_reasons'], 'Not eligible because')}
<h2>Follow-ups</h2>{table({k: v for k, v in m['followups'].items() if k != 'by_channel'}, 'Follow-ups')}
<h2>Leads to prioritise: summaries and follow-up recommendations</h2><table><tr><th>Lead</th><th>Status / disposition</th><th>Score</th><th>Needs human</th><th>Summary of the last conversation</th><th>Recommended next step</th></tr>{leads_rows}</table>
<h2>Risk and compliance</h2>{table({k: v for k, v in m['risk_and_compliance'].items() if k != 'in_window'}, 'Event')}
<h2>AI performance</h2>{table({'LLM calls': ai['llm_calls'], 'Success rate %': ai['success_rate_pct'],
                                'Served by backup model': ai['fallback_served'], 'Failed calls': ai['failed_calls'],
                                'Median reply latency (ms)': ai['reply_latency_ms']['median'],
                                'p95 reply latency (ms)': ai['reply_latency_ms']['p95'],
                                'Flagged replies %': ai['flagged_reply_rate_pct'],
                                'Prompt tokens': ai['tokens']['prompt'], 'Completion tokens': ai['tokens']['completion'],
                                'List-price cost (USD)': ai['cost']['list_price_total_usd']}, 'Metric', 'Value')}
<p class="note">* Free tiers are used, so actual spend is zero; costs shown are the list-price equivalent for unit economics.</p>
</body></html>"""


def render_markdown(m: dict, insights_md: str, report_url: str) -> str:
    """The report as Markdown, for delivery channels that take text (the scheduler posts it as a GitHub issue)."""
    f, c, ai = m["funnel"], m["conversion"], m["ai"]

    def cell(x) -> str:
        return "-" if x in (None, "") else str(x).replace("|", "\\|").replace("\n", " ")

    def table(d: dict, h1: str, h2: str = "Count") -> str:
        if not d:
            return "_No data yet._\n"
        return f"| {h1} | {h2} |\n|---|---:|\n" + "".join(f"| {cell(k)} | {cell(v)} |\n" for k, v in d.items())

    cost = ai["cost"]["per_conversation_inr"]
    kpis = {"Leads": f["ingested"], "Engaged": f["engaged"], "Applications": f["application_created"],
            "Lead to application": f"{c['overall_lead_to_application_pct']}%",
            "Median reply time (ms)": ai["reply_latency_ms"]["median"],
            "AI cost per conversation (list price)": None if cost is None else f"Rs. {cost}"}
    funnel = {k.replace("_", " ").title(): v for k, v in f.items()}
    perf = {"LLM calls": ai["llm_calls"], "Success rate %": ai["success_rate_pct"],
            "Served by backup model": ai["fallback_served"], "Failed calls": ai["failed_calls"],
            "p95 reply latency (ms)": ai["reply_latency_ms"]["p95"], "Flagged replies %": ai["flagged_reply_rate_pct"]}
    rows = [f"| {cell(l['name'])} | {l['score']:.0f} | {'yes' if l['needs_human'] else ''} | "
            f"{cell(l.get('next_action'))} | {cell(l.get('next_contact'))} |" for l in m["top_open_leads"]]
    priority = ("| Lead | Score | Needs human | Recommended next step | Next contact |\n|---|---:|---|---|---|\n"
                + "\n".join(rows) + "\n") if rows else "_No open leads._\n"
    md = (f"**Personal-loan sales agent: demo project, not affiliated with Bajaj Finserv. Synthetic data only.** "
          f"Generated {m['generated_at_ist']} IST, "
          f"\"today\" = last {m['window_hours']}h.\n\n"
          f"Full report with every table: {report_url} (dashboard login).\n\n"
          f"{table(kpis, 'KPI', 'Value')}\n"
          f"## Insights and recommended actions\n_Written by the AI analyst from the metrics below._\n\n"
          f"{insights_md.strip()}\n\n"
          f"## Funnel\n{table(funnel, 'Stage')}\n"
          f"## Objections\n{table(m['objections'], 'Objection')}\n"
          f"## Lost sales\n{table(m['lost']['lost_reasons'], 'Lost reason')}\n"
          f"## Leads to prioritise and recommended next steps\n{priority}\n"
          f"## AI performance\n{table(perf, 'Metric', 'Value')}\n"
          f"_Free tiers are used, so actual spend is zero; costs are list-price equivalents._\n")
    return md[:60000]  # GitHub's issue body limit is 65,536 characters


def send_email(subject: str, html_body: str) -> str | None:
    if not (config.SMTP_USER and config.SMTP_PASSWORD and config.REPORT_RECIPIENTS):
        return None
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, config.SMTP_USER, ", ".join(config.REPORT_RECIPIENTS)
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as smtp:
        smtp.starttls()
        smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
        smtp.sendmail(config.SMTP_USER, config.REPORT_RECIPIENTS, msg.as_string())
    return ", ".join(config.REPORT_RECIPIENTS)


def generate_daily_report(s, deliver: bool = True) -> Report:
    m = compute_metrics(s)
    try:
        insights = ai_insights(s, m)
    except Exception:
        insights = rule_insights(m)
    page = render_html(m, insights)
    delivered = None
    if deliver:
        try:
            delivered = send_email(f"AI Sales Agent daily report - {now_ist().strftime('%d %b %Y')}", page)
        except Exception as e:
            delivered = f"email failed: {str(e)[:120]}"
    r = Report(report_date=now_ist().strftime("%Y-%m-%d"), metrics=m, insights_md=insights, html=page,
               delivered_to=delivered)
    s.add(r)
    s.flush()
    return r
