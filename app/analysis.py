"""Post-conversation analysis: summary, intent, sentiment, objections, disposition, lead score.

Runs when a chat ends (customer clicks End, or the scheduler closes chats idle for 30 minutes).
One LLM call per conversation (cheaper than classifying every message, which matters on free-tier
quotas). If the LLM is down, a rule-based analysis from the logged events is used instead.
"""
from datetime import timedelta

from . import llm
from .config import utcnow
from .db import Application, Conversation, Event, FollowUp, Lead, log_event

DISPOSITIONS = ["application_created", "interested_undecided", "callback_scheduled", "comparing_competitors",
                "discount_requested", "not_eligible", "not_interested", "needs_human", "opted_out",
                "incomplete_info", "information_only"]
OBJECTIONS = ["high_interest_rate", "processing_fee", "need_time_to_think", "comparing_competitor", "wants_discount",
              "documentation_hassle", "eligibility_concern", "trust_or_data_privacy", "amount_too_low",
              "not_needed_now", "other"]
INTENTS = ["loan_enquiry", "eligibility_check", "rate_shopping", "ready_to_apply", "information_only",
           "complaint", "not_interested", "opt_out"]


def transcript(conv: Conversation, max_chars: int = 9000) -> str:
    lines = []
    for m in conv.messages:
        if m.role == "user":
            lines.append(f"CUSTOMER: {m.content}")
        elif m.role == "assistant":
            lines.append(f"AGENT: {m.content}")
        elif m.role == "tool":
            res = (m.tool_data or {}).get("result", {})
            short = {k: res[k] for k in list(res)[:4]} if isinstance(res, dict) else res
            lines.append(f"[tool {m.tool_name}: {str(short)[:200]}]")
    text = "\n".join(lines)
    return text[-max_chars:]


def _llm_analysis(s, conv: Conversation, lead: Lead) -> dict:
    prompt = f"""Analyse this sales conversation between an AI loan assistant and a customer about a Bajaj Finserv
personal loan. Return ONLY a JSON object with these keys:
"summary": 2-3 sentences: what the customer wants, key facts, what was agreed, what is still open,
"intent": one of {INTENTS},
"sentiment": "positive" | "neutral" | "negative",
"interest_level": "high" | "medium" | "low" | "none",
"objections": list, each one of {OBJECTIONS} (empty if none),
"competitors_mentioned": list of lender names,
"disposition": one of {DISPOSITIONS}. Pick the one that best describes where the conversation ended:
  information_only = only asked general questions (rates, fees, documents), no personal need shared, not deciding yet;
  comparing_competitors = named another lender or said they will compare lenders' offers;
  interested_undecided = shared a need or details and is considering, with no callback booked;
  callback_scheduled = a callback or follow-up time was agreed; discount_requested = still wants a discount/waiver;
  incomplete_info = stopped before giving the details needed to check eligibility;
  needs_human = a human must act next (escalation, complaint, high value); not_interested = declined.
"lost_reason": short reason if the customer will not convert, else null,
"next_best_action": one sentence, what the sales team or agent should do next,
"followup_in_hours": integer hours until the next contact, or null if no follow-up should happen,
"followup_channel": "whatsapp" | "sms" | "email" | "call" | null,
"needs_human": true if a human should step in.

TRANSCRIPT:
{transcript(conv)}"""
    data = llm.chat_json([{"role": "user", "content": prompt}], tier="small", purpose="analysis",
                         temperature=0.1, max_tokens=2000, lead_id=lead.id, is_test=lead.is_test, db=s)
    data["objections"] = [o for o in data.get("objections") or [] if o in OBJECTIONS]
    if data.get("disposition") not in DISPOSITIONS:
        data["disposition"] = "interested_undecided"
    data["source"] = "llm"
    return data


def _rule_analysis(s, conv: Conversation, lead: Lead) -> dict:
    types = {e.type for e in s.query(Event).filter(Event.lead_id == lead.id, Event.created_at >= conv.started_at)}
    n_user = sum(1 for m in conv.messages if m.role == "user")
    disp = ("opted_out" if lead.opted_out else "application_created" if "application_created" in types
            else "not_eligible" if lead.status == "not_eligible" else "callback_scheduled" if "callback_scheduled" in types
            else "discount_requested" if "discount_request" in types else "needs_human" if lead.needs_human
            else "incomplete_info" if "contradiction" in types else "interested_undecided" if n_user else "information_only")
    return {"summary": f"Chat with {n_user} customer messages. Actions: {', '.join(sorted(types)) or 'none'}. "
                       "(Automatic rule-based summary - AI analysis was unavailable.)",
            "intent": "loan_enquiry", "sentiment": "neutral", "interest_level": "medium" if n_user > 2 else "low",
            "objections": ["wants_discount"] if "discount_request" in types else [], "competitors_mentioned": [],
            "disposition": disp, "lost_reason": None, "next_best_action": "Follow up to continue the conversation.",
            "followup_in_hours": None if disp in ("opted_out", "not_eligible") else 24, "followup_channel": None,
            "needs_human": lead.needs_human, "source": "rules"}


def score_lead(lead: Lead, a: dict, n_user_msgs: int, has_callback: bool) -> float:
    """Conversion-propensity heuristic (0-100). A trained model needs labelled historical outcomes, which a
    new deployment does not have; these weights are a transparent starting point to calibrate later."""
    if lead.opted_out:
        return 0.0
    if lead.status == "application_created":
        return 100.0
    elig = lead.fact("eligibility")
    if elig == "not_eligible":
        return 5.0
    score = {"eligible": 30, "eligible_lower_amount": 15}.get(elig, 8)
    score += {"high": 25, "medium": 12, "low": 3}.get(a.get("interest_level"), 0)
    score += {"positive": 10, "neutral": 5}.get(a.get("sentiment"), 0)
    score += min(n_user_msgs, 10) * 1.5
    score -= min(len(a.get("objections") or []), 3) * 4
    score += 10 if has_callback else 0
    return float(max(0, min(99, round(score))))


def close_and_analyse(s, conv: Conversation) -> dict:
    lead = conv.lead
    n_user = sum(1 for m in conv.messages if m.role == "user")
    if n_user == 0:
        conv.status, conv.ended_at = "closed", utcnow()
        conv.summary = None
        return {"skipped": "no customer messages"}
    try:
        a = _llm_analysis(s, conv, lead)
    except Exception as e:  # LLM down or bad JSON -> rules
        a = _rule_analysis(s, conv, lead)
        a["llm_error"] = str(e)[:200]

    # Facts in the database beat the model's reading of the transcript.
    if lead.opted_out:
        a["disposition"], a["followup_in_hours"], a["needs_human"] = "opted_out", None, False
    elif s.query(Application).filter_by(lead_id=lead.id).first():
        a["disposition"] = "application_created"
    elif lead.status == "not_eligible":
        a["disposition"] = "not_eligible"

    conv.summary, conv.analysis = a.get("summary"), a
    conv.status, conv.ended_at = "closed", utcnow()
    lead.disposition = a["disposition"]
    if a.get("needs_human"):
        lead.needs_human = True
    has_callback = s.query(FollowUp).filter_by(lead_id=lead.id, status="scheduled").count() > 0
    lead.score = score_lead(lead, a, n_user, has_callback)

    if a["disposition"] == "not_interested" and a.get("interest_level") in ("none", "low") and not has_callback:
        lead.status, lead.lost_reason = "lost", a.get("lost_reason") or "Not interested"
        log_event(s, lead.id, "lead_lost", reason=lead.lost_reason)
    elif a["disposition"] == "not_eligible":
        lead.lost_reason = a.get("lost_reason") or "Not eligible on pre-screen"

    # Schedule the follow-up the analysis recommends, unless one already exists or contact is not allowed.
    if (not has_callback and not lead.opted_out and lead.status not in ("lost",) and a.get("followup_in_hours")
            and lead.consent):
        from .agent import _next_allowed_time
        hours = max(2, min(int(a["followup_in_hours"]), 24 * 14))
        s.add(FollowUp(lead_id=lead.id, due_at=_next_allowed_time(utcnow() + timedelta(hours=hours), s),
                       channel=a.get("followup_channel") or lead.preferred_channel or "whatsapp", created_by="engine",
                       reason=a.get("next_best_action") or "Continue the conversation"))
    log_event(s, lead.id, "conversation_analysed", disposition=a["disposition"], score=lead.score, source=a["source"])
    return a


def close_idle_conversations(s, idle_minutes: int = 30) -> int:
    cutoff = utcnow() - timedelta(minutes=idle_minutes)
    convs = s.query(Conversation).filter(Conversation.status == "open", Conversation.last_message_at < cutoff).all()
    for c in convs:
        close_and_analyse(s, c)
    return len(convs)
