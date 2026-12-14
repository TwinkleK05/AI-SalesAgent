"""Autonomous follow-up engine. Runs every hour from the scheduler (GitHub Actions) or from the admin page.

It decides:
  - WHO needs a follow-up: new leads never contacted, due callbacks, engaged leads that went quiet.
  - WHEN: callbacks at the customer's chosen time; otherwise a back-off (1 day, 3 days, 7 days).
  - WHICH CHANNEL: the customer's stated preference; a human call for high-value leads or escalations.
  - WHAT CONTEXT: the last conversation summary, objections and open items go into the message.
  - WHEN TO STOP: opt-out (immediately), after 4 unanswered follow-ups (lead marked lost), not eligible.
  - WHEN A HUMAN IS NEEDED: escalated leads and 'call' follow-ups go to the human call queue instead.
It always respects consent, opt-outs and quiet hours (from the sales policy; default no contact 21:00-09:00 IST).

Messages are delivered to a simulated outbox (shown on the dashboard): the assignment forbids contacting
real people, and all leads are synthetic.
"""
from datetime import timedelta, timezone

from . import config, llm
from .config import IST, utcnow
from .db import Conversation, FollowUp, Lead, get_setting, log_event

BACKOFF_HOURS = [24, 72, 168]
HIGH_VALUE = 25_00_000


def _in_quiet_hours(s, now_utc) -> bool:
    from .agent import in_contact_window
    return not in_contact_window(s, now_utc.replace(tzinfo=timezone.utc).astimezone(IST))


def choose_channel(lead: Lead, suggested: str | None) -> str:
    amount = lead.fact("loan_amount") or 0
    if lead.needs_human or amount > HIGH_VALUE:
        return "call"  # a human relationship manager
    explicit = lead.fact("preferred_channel")
    return explicit or suggested or lead.preferred_channel or "whatsapp"


def _last_summary(lead: Lead) -> tuple[str, list]:
    convs = [c for c in lead.conversations if c.summary]
    if not convs:
        return "", []
    c = convs[-1]
    return c.summary, (c.analysis or {}).get("objections", [])


def compose_message(s, lead: Lead, f: FollowUp) -> tuple[str, str]:
    link = f"{config.PUBLIC_BASE_URL}/chat/{lead.token}"
    summary, objections = _last_summary(lead)
    first = lead.name.split()[0]
    prompt = f"""Write a short {f.channel} follow-up message (max 3 sentences, no emojis overload, no pressure tactics)
from {config.AGENT_NAME}, an AI loan assistant at Bajaj Finserv, to {first}.
Reason for this follow-up: {f.reason}
Previous conversation summary: {summary or 'No conversation yet - this is the first contact after they enquired about a personal loan.'}
Objections raised before: {', '.join(objections) or 'none'}
Address the open point or objection briefly, give them a clear next step, and end with this link: {link}
Do not state any interest rate, fee or number. Do not promise approval or discounts.
Reply with the message text only."""
    try:
        res = llm.chat([{"role": "user", "content": prompt}], tier="small", purpose="followup", temperature=0.5,
                       max_tokens=250, lead_id=lead.id, is_test=lead.is_test, db=s)
        text = res.content.strip().strip('"')
        if link not in text:
            text += f" {link}"
        return text, f"{res.provider}:{res.model}"
    except Exception:
        opener = (f"Hi {first}, this is {config.AGENT_NAME} from Bajaj Finserv. "
                  + ("Following up on our chat about your personal loan. " if summary else
                     "You recently enquired about a personal loan. "))
        return opener + f"Continue whenever it suits you: {link} (Reply STOP to opt out.)", "template"


def run_followups(s, simulate_hours: float = 0) -> dict:
    now = utcnow() + timedelta(hours=simulate_hours)
    policy = get_setting(s, "sales_policy", {}).get("compliance", {})
    max_followups = int(policy.get("max_followups_per_lead", 4))
    min_gap = timedelta(hours=float(policy.get("min_hours_between_followups", 20)))
    report = {"first_contacts_scheduled": 0, "sent": 0, "to_human_queue": 0, "cancelled": 0,
              "deferred_quiet_hours": 0, "deferred_min_gap": 0, "leads_marked_lost": 0, "nudges_scheduled": 0,
              "simulated_now_ist": now.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b %H:%M")}

    # 1. New leads nobody has contacted yet -> first outreach now (if they consented on the lead form).
    for lead in s.query(Lead).filter(Lead.status == "new", Lead.opted_out.is_(False), Lead.is_test.is_(False)).all():
        if not lead.consent:
            continue
        if s.query(FollowUp).filter_by(lead_id=lead.id).count() or s.query(Conversation).filter_by(lead_id=lead.id).count():
            continue
        s.add(FollowUp(lead_id=lead.id, due_at=now, channel=choose_channel(lead, None), created_by="engine",
                       reason="First contact after the customer's personal loan enquiry"))
        report["first_contacts_scheduled"] += 1
    s.flush()

    # 2. Process everything that is due.
    due = s.query(FollowUp).filter(FollowUp.status == "scheduled", FollowUp.due_at <= now).order_by(FollowUp.due_at).all()
    for f in due:
        lead = s.get(Lead, f.lead_id)
        if lead.opted_out:
            f.status, f.skip_reason = "cancelled", "customer opted out"
            report["cancelled"] += 1
            continue
        if not lead.consent:
            f.status, f.skip_reason = "skipped", "no contact consent"
            report["cancelled"] += 1
            continue
        if lead.status in ("lost", "not_eligible") and "Document reminder" not in f.reason and f.created_by == "engine":
            f.status, f.skip_reason = "cancelled", f"lead is {lead.status}"
            report["cancelled"] += 1
            continue
        if _in_quiet_hours(s, now):
            report["deferred_quiet_hours"] += 1
            continue
        if f.created_by == "engine":
            if lead.last_contact_at and now - lead.last_contact_at < min_gap and lead.status != "new":
                report["deferred_min_gap"] += 1
                continue
            if lead.followup_count >= max_followups:
                f.status, f.skip_reason = "cancelled", f"{max_followups} follow-ups without a reply"
                lead.status, lead.lost_reason = "lost", f"No response after {max_followups} follow-ups"
                log_event(s, lead.id, "lead_lost", reason=lead.lost_reason)
                report["leads_marked_lost"] += 1
                continue

        f.channel = choose_channel(lead, f.channel) if f.created_by == "engine" else f.channel
        if f.channel == "call":
            # Calls go to a human specialist's queue, with the context they need.
            summary, _ = _last_summary(lead)
            f.message = f"[Human call queue] {f.reason}. Context: {summary or 'new lead, no conversation yet'}"
            f.status, f.sent_at = "to_human", now
            lead.needs_human = True
            report["to_human_queue"] += 1
            log_event(s, lead.id, "followup_to_human", reason=f.reason)
        else:
            f.message, model = compose_message(s, lead, f)
            f.status, f.sent_at = "sent", now
            report["sent"] += 1
            log_event(s, lead.id, "followup_sent", channel=f.channel, reason=f.reason, model=model)
        lead.followup_count += 1
        lead.last_contact_at = now
        if lead.status == "new":
            lead.status = "contacted"

        # If they don't reply, try again later with a back-off. A reply cancels this (see agent.handle_message).
        if f.created_by == "engine" and lead.followup_count < max_followups and lead.status not in ("application_created",):
            from .agent import _next_allowed_time
            gap = BACKOFF_HOURS[min(lead.followup_count - 1, len(BACKOFF_HOURS) - 1)]
            s.add(FollowUp(lead_id=lead.id, due_at=_next_allowed_time(now + timedelta(hours=gap), s),
                           channel=f.channel, created_by="engine",
                           reason=f"No reply to follow-up #{lead.followup_count}; gentle reminder"))

    # 3. Engaged/qualified leads that went quiet with nothing scheduled -> nudge.
    quiet_cutoff = now - timedelta(hours=48)
    for lead in s.query(Lead).filter(Lead.status.in_(["contacted", "engaged", "qualified"]), Lead.opted_out.is_(False),
                                     Lead.is_test.is_(False)).all():
        if s.query(FollowUp).filter_by(lead_id=lead.id, status="scheduled").count():
            continue
        last = max([d for d in (lead.last_contact_at, lead.last_customer_reply_at) if d] or [lead.created_at])
        if last < quiet_cutoff and lead.followup_count < max_followups and lead.consent:
            from .agent import _next_allowed_time
            s.add(FollowUp(lead_id=lead.id, due_at=_next_allowed_time(now, s), channel=choose_channel(lead, None),
                           created_by="engine", reason="Lead went quiet for 48 hours; re-engage"))
            report["nudges_scheduled"] += 1
    return report
