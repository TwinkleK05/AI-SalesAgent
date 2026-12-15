"""The AI sales agent: prompt, tools and the conversation loop.

Flow for each customer message:
  1. Explicit opt-out?  -> handled by rules, no LLM (works even if every model is down).
  2. Build context: lead profile, previous-conversation summaries, relevant product facts.
  3. LLM call with tools (loop up to 5 rounds): the model gathers facts, runs eligibility/EMI
     maths, looks up product info, schedules callbacks, escalates, creates the application.
  4. Guardrails check the reply; one corrective retry; otherwise a safe fallback + escalation.
  5. If every model fails: apologise, schedule a callback, flag for a human.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm.attributes import flag_modified

from . import config, guardrails, knowledge, llm, loans
from .config import IST, now_ist, utcnow
from .db import Application, Conversation, Event, FollowUp, Lead, Message, get_setting, log_event

PROMPT_VERSION = "v3"
MAX_TOOL_ROUNDS = 5
HISTORY_MESSAGES = 14

PROFILE_FIELDS = {
    "age": "integer, years",
    "city": "string",
    "employment_type": "'salaried' or 'self_employed'",
    "employer": "string, company name or business type",
    "monthly_income": "integer, net monthly income in rupees",
    "existing_emi": "integer, total current EMIs per month in rupees (0 if none)",
    "cibil_score": "integer 300-900",
    "loan_amount": "integer, rupees requested",
    "loan_purpose": "string",
    "tenure_months": "integer, preferred tenure",
    "preferred_channel": "'whatsapp', 'sms', 'email' or 'call'",
    "preferred_language": "string",
    "competitor_considered": "string, other lender the customer is comparing with",
}
NUMERIC = {"age", "monthly_income", "existing_emi", "cibil_score", "loan_amount", "tenure_months"}
VALID_RANGES = {"age": (18, 100), "cibil_score": (300, 900), "monthly_income": (1000, 1_00_00_000),
                "existing_emi": (0, 50_00_000), "loan_amount": (10_000, 5_00_00_000), "tenure_months": (6, 120)}

TOOLS = [
    {"type": "function", "function": {
        "name": "update_lead_profile",
        "description": "Save facts the customer just told you (any subset of fields). Call it every time the "
                       "customer gives a detail. Save ONLY what the customer actually said: never fill in defaults "
                       "or guesses (e.g. do not assume salaried, or zero EMIs) - ask instead. If a value conflicts with what they said earlier, the tool "
                       "returns the conflict: ask the customer which is correct, then call again with "
                       "confirmed_correction=true. Once all eligibility details are known it also returns the "
                       "eligibility result, so no separate check_eligibility call is needed.",
        "parameters": {"type": "object", "properties": {
            "fields": {"type": "object", "description": "Field -> value. Allowed fields: " +
                       "; ".join(f"{k} ({v})" for k, v in PROFILE_FIELDS.items())},
            "confirmed_correction": {"type": "boolean",
                                     "description": "True only after the customer confirmed the new value replaces the old one."}},
            "required": ["fields"]}}},
    {"type": "function", "function": {
        "name": "check_eligibility",
        "description": "Indicative eligibility pre-screen from the saved profile (age, city, employment, income, "
                       "existing EMIs, CIBIL, loan amount). Returns decision, reasons, indicative rate range and the "
                       "maximum affordable amount. Never decide eligibility yourself.",
        "parameters": {"type": "object", "properties": {
            "tenure_months": {"type": "integer", "description": "Tenure to evaluate; default 60."}}}}},
    {"type": "function", "function": {
        "name": "calculate_emi",
        "description": "Exact EMI, total interest and processing fee for an amount and tenure. Use instead of "
                       "doing any arithmetic yourself.",
        "parameters": {"type": "object", "properties": {
            "amount": {"type": "integer"}, "tenure_months": {"type": "integer"},
            "annual_rate_pct": {"type": "number", "description": "Optional. Defaults to the customer's indicative rate."}},
            "required": ["amount", "tenure_months"]}}},
    {"type": "function", "function": {
        "name": "lookup_product_info",
        "description": "Search the product knowledge base (rates, fees, charges, variants, eligibility, documents, "
                       "process). Use before stating any product detail not already shown to you.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "create_application",
        "description": "Create the loan application. Only after check_eligibility passed AND the customer clearly "
                       "agreed to apply with this amount, tenure and variant.",
        "parameters": {"type": "object", "properties": {
            "amount": {"type": "integer"}, "tenure_months": {"type": "integer"},
            "variant": {"type": "string", "enum": ["term", "flexi_term", "flexi_hybrid"]}},
            "required": ["amount", "tenure_months", "variant"]}}},
    {"type": "function", "function": {
        "name": "schedule_callback",
        "description": "Schedule a follow-up at a time the customer chose (or agreed to).",
        "parameters": {"type": "object", "properties": {
            "datetime_ist": {"type": "string", "description": "'YYYY-MM-DD HH:MM' in IST, outside quiet hours (normally 09:00-21:00)"},
            "channel": {"type": "string", "enum": ["call", "whatsapp", "sms", "email", "chat"]},
            "reason": {"type": "string", "description": "What to discuss, so the next interaction has context"},
            "customer_explicitly_asked": {"type": "boolean"}},
            "required": ["datetime_ist", "channel", "reason"]}}},
    {"type": "function", "function": {
        "name": "request_discount",
        "description": "Call when the customer asks for a lower rate, fee waiver, cashback or any special deal. "
                       "Returns what you are allowed to offer.",
        "parameters": {"type": "object", "properties": {
            "requested": {"type": "string", "description": "What exactly the customer asked for"}},
            "required": ["requested"]}}},
    {"type": "function", "function": {
        "name": "escalate_to_human",
        "description": "Hand the customer to a human loan specialist (they asked for a human, approved discount review, "
                       "angry customer, high-value loan above Rs. 25 lakh, or a question you cannot answer).",
        "parameters": {"type": "object", "properties": {
            "reason": {"type": "string"},
            "priority": {"type": "string", "enum": ["normal", "high"]}},
            "required": ["reason"]}}},
    {"type": "function", "function": {
        "name": "record_opt_out",
        "description": "The customer does not want any more contact. Stops all follow-ups immediately.",
        "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}}}},
]


# ---------------------------------------------------------------------------------------------- tools
def _set_profile(lead: Lead, key: str, value, source="customer"):
    profile = dict(lead.profile or {})
    old = profile.get(key) if isinstance(profile.get(key), dict) else None
    history = (old or {}).get("history", [])
    if old is not None:
        history = history + [{"value": old.get("value"), "at": old.get("at")}]
    profile[key] = {"value": value, "at": utcnow().isoformat(timespec="seconds"), "source": source, "history": history}
    lead.profile = profile
    flag_modified(lead, "profile")


def _coerce(key: str, value):
    if key in NUMERIC:
        if isinstance(value, str):
            v = value.lower().replace(",", "").replace("rs.", "").replace("rs", "").replace("₹", "").strip()
            mult = 1
            if v.endswith("lakh") or v.endswith("lakhs") or v.endswith("l"):
                mult, v = 1_00_000, v.rstrip("s").removesuffix("lakh").removesuffix("l").strip()
            elif v.endswith("k"):
                mult, v = 1000, v[:-1]
            elif v.endswith("cr") or v.endswith("crore"):
                mult, v = 1_00_00_000, v.removesuffix("crore").removesuffix("cr").strip()
            value = float(v) * mult
        value = int(round(float(value)))
        lo, hi = VALID_RANGES.get(key, (None, None))
        if lo is not None and not (lo <= value <= hi):
            raise ValueError(f"{key}={value} is outside the plausible range {lo}-{hi}")
        return value
    value = str(value).strip()
    if key == "employment_type":
        value = "self_employed" if "self" in value.lower() or "business" in value.lower() else "salaried"
    return value


def _conflicts(key: str, old, new) -> bool:
    if old in (None, ""):
        return False
    if key in NUMERIC:
        return abs(float(new) - float(old)) > max(0.10 * abs(float(old)), 1)
    return str(old).strip().lower() != str(new).strip().lower()


UNCONFIRMED = "unconfirmed_conflicts"


def _unconfirmed(lead: Lead) -> dict:
    """Fields where the customer gave two different values and hasn't said which is right yet."""
    return dict(lead.fact(UNCONFIRMED) or {})


def _set_unconfirmed(lead: Lead, pending: dict):
    profile = dict(lead.profile or {})
    if pending:
        profile[UNCONFIRMED] = {"value": pending, "at": utcnow().isoformat(timespec="seconds"), "source": "system"}
    else:
        profile.pop(UNCONFIRMED, None)
    lead.profile = profile
    flag_modified(lead, "profile")


def _blocked_by_conflicts(lead: Lead) -> dict | None:
    relevant = set(loans.REQUIRED_FOR_PRESCREEN) | {"tenure_months"}
    pending = {k: v for k, v in _unconfirmed(lead).items() if k in relevant}
    if not pending:
        return None
    return {"error": "Cannot run this yet: the customer has given conflicting values that are not confirmed.",
            "unconfirmed": pending,
            "instruction": "Ask the customer which value is correct, save it with update_lead_profile "
                           "(confirmed_correction=true for the new value), then try again. Do not use either value "
                           "in calculations until confirmed."}


def _conflict_raised_before(s, lead: Lead, key: str) -> bool:
    for e in s.query(Event).filter_by(lead_id=lead.id, type="contradiction").all():
        if any(x.get("field") == key for x in (e.detail or {}).get("conflicts", [])):
            return True
    return False


# Fields models tend to fill in with assumptions. Accept them only if the customer said something about them.
_EVIDENCE = {
    "employment_type": re.compile(r"salar|self[- ]?employ|business|shop|job|work|employ|company|firm|freelanc|"
                                  r"profession|doctor|engineer|teacher|consult|naukri|kaam|office|"
                                  r"\b(i|we) (run|own|have) (a|an|my|our)\b|pharmacy|store|clinic|practice|dukaan", re.I),
    "existing_emi": re.compile(r"emi|loan|no other|none|nothing|nil|zero|credit card|don'?t have|do not have|kist", re.I),
}


def _customer_text(lead: Lead) -> str:
    conv = next((c for c in reversed(lead.conversations) if c.status == "open"), None)
    msgs = conv.messages if conv else []
    return " ".join(m.content for m in msgs if m.role == "user").replace("\u2019", "'")


def tool_update_lead_profile(s, lead: Lead, fields: dict, confirmed_correction: bool = False) -> dict:
    saved, conflicts, invalid = {}, [], []
    said = None
    for key, raw in (fields or {}).items():
        if key not in PROFILE_FIELDS:
            invalid.append(f"{key}: unknown field")
            continue
        if key in _EVIDENCE and lead.fact(key) in (None, ""):
            said = said if said is not None else _customer_text(lead)
            if not _EVIDENCE[key].search(said):
                invalid.append(f"{key}: the customer has not said this yet - ask them instead of assuming")
                log_event(s, lead.id, "assumption_blocked", field=key, value=raw)
                continue
        try:
            value = _coerce(key, raw)
        except (ValueError, TypeError) as e:
            invalid.append(f"{key}: {e}")
            continue
        old = lead.fact(key)
        if _conflicts(key, old, value) and confirmed_correction and not _conflict_raised_before(s, lead, key):
            confirmed_correction_for_key = False  # the customer hasn't been asked yet: ask first
        else:
            confirmed_correction_for_key = confirmed_correction
        if _conflicts(key, old, value) and not confirmed_correction_for_key:
            conflicts.append({"field": key, "earlier_value": old, "new_value": value})
            continue
        if _conflicts(key, old, value):
            log_event(s, lead.id, "profile_corrected", field=key, old=old, new=value)
        _set_profile(lead, key, value)
        saved[key] = value
    if conflicts:
        log_event(s, lead.id, "contradiction", conflicts=conflicts)
    pending = _unconfirmed(lead)
    for key in saved:
        pending.pop(key, None)  # restated or confirmed: resolved
    for c in conflicts:
        pending[c["field"]] = {"earlier": c["earlier_value"], "new": c["new_value"]}
    _set_unconfirmed(lead, pending)
    if "preferred_channel" in saved:
        lead.preferred_channel = saved["preferred_channel"]
    if "city" in saved and not lead.city:
        lead.city = saved["city"]
    missing = [k for k in loans.REQUIRED_FOR_PRESCREEN if lead.fact(k) in (None, "")]
    out = {"saved": saved, "still_missing_for_eligibility": missing}
    # Profile just became complete (or an eligibility input changed): run the pre-screen now, saving the model
    # a separate tool round-trip (each one costs a request against the free-tier daily quota).
    if not missing and not _blocked_by_conflicts(lead) and set(saved) & set(loans.REQUIRED_FOR_PRESCREEN):
        out["eligibility"] = tool_check_eligibility(s, lead, lead.fact("tenure_months"))
    if conflicts:
        out["conflicts"] = conflicts
        out["instruction"] = ("These values contradict what the customer said earlier. Politely point out the "
                              "difference and ask which one is correct before continuing.")
    if invalid:
        out["invalid"] = invalid
        out["instruction_invalid"] = "Ask the customer to re-confirm these values; they look incorrect."
    return out


def tool_check_eligibility(s, lead: Lead, tenure_months: int | None = None) -> dict:
    if blocked := _blocked_by_conflicts(lead):
        return blocked
    result = loans.prescreen(lead.profile or {}, loans.kb_numbers(s), tenure_months)
    if result["decision"] != "need_more_info":
        _set_profile(lead, "eligibility", result["decision"], source="system")
        _set_profile(lead, "max_affordable_amount", result["max_affordable_amount"], source="system")
        _set_profile(lead, "indicative_rate_pct", result["rate_used_for_estimate_pct"], source="system")
        if result["decision"] in ("eligible", "eligible_lower_amount") and lead.status not in ("application_created",):
            lead.status = "qualified"
        elif result["decision"] == "not_eligible" and lead.status != "application_created":
            lead.status = "not_eligible"
        log_event(s, lead.id, "eligibility_checked", decision=result["decision"], reasons=result["reasons"])
    return result


def tool_calculate_emi(s, lead: Lead, amount: int, tenure_months: int, annual_rate_pct: float | None = None) -> dict:
    nums = loans.kb_numbers(s)
    lo, hi = nums.get("rate_min_pct", 10.0), nums.get("rate_max_pct", 31.0)
    note = None
    if annual_rate_pct is None:
        annual_rate_pct = lead.fact("indicative_rate_pct") or sum(loans.indicative_rate(lead.fact("cibil_score"), nums)) / 2
    if not lo <= annual_rate_pct <= hi:
        note = f"Rate {annual_rate_pct}% is outside the published {lo}-{hi}% range; used the nearest valid rate."
        annual_rate_pct = min(max(annual_rate_pct, lo), hi)
    tmin, tmax = nums.get("tenure_min_months", 12), nums.get("tenure_max_months", 96)
    tenure_months = int(min(max(int(tenure_months), tmin), tmax))
    out = loans.emi_breakdown(int(amount), tenure_months, float(annual_rate_pct), nums)
    if note:
        out["adjusted"] = note
    return out


def tool_lookup_product_info(s, lead: Lead, query: str) -> dict:
    items = knowledge.search(s, query, k=3)
    if not items:
        return {"result": "No matching product information. Do not guess; offer to have a specialist confirm."}
    return {"result": knowledge.format_items(items)}


def tool_create_application(s, lead: Lead, amount: int, tenure_months: int, variant: str) -> dict:
    if lead.opted_out:
        return {"error": "Customer opted out of communication."}
    if blocked := _blocked_by_conflicts(lead):
        return blocked
    _set_profile(lead, "loan_amount", int(amount))
    result = loans.prescreen(lead.profile or {}, loans.kb_numbers(s), tenure_months)
    if result["decision"] == "need_more_info":
        return {"error": "Cannot apply yet.", **result}
    if result["decision"] == "not_eligible":
        return {"error": "Not eligible on the pre-screen; do not create an application.", "reasons": result["reasons"]}
    if result["decision"] == "eligible_lower_amount":
        return {"error": f"Amount above the affordable limit of Rs. {loans.inr(result['max_affordable_amount'])} for this tenure. "
                         "Suggest a lower amount or longer tenure.", "max_affordable_amount": result["max_affordable_amount"]}
    existing = s.query(Application).filter_by(lead_id=lead.id).first()
    if existing:
        return {"info": "Application already exists", "application_id": f"BFL-DEMO-{existing.id:05d}",
                "status": existing.status}
    app_row = Application(lead_id=lead.id, amount=int(amount), tenure_months=result["tenure_months"], variant=variant,
                          indicative_rate=result["rate_used_for_estimate_pct"], emi_estimate=result["requested_amount_emi"])
    s.add(app_row)
    s.flush()
    lead.status = "application_created"
    lead.disposition = "application_created"
    due = _next_allowed_time(utcnow() + timedelta(hours=24), s)
    s.add(FollowUp(lead_id=lead.id, due_at=due, channel=lead.preferred_channel or "whatsapp", created_by="agent",
                   reason=f"Document reminder for application BFL-DEMO-{app_row.id:05d}"))
    log_event(s, lead.id, "application_created", application_id=app_row.id, amount=int(amount),
              tenure_months=result["tenure_months"], variant=variant)
    return {"application_id": f"BFL-DEMO-{app_row.id:05d}", "status": "documents_pending",
            "indicative_emi": result["requested_amount_emi"], "indicative_rate_pct": result["rate_used_for_estimate_pct"],
            "next_steps": "Upload KYC (Aadhaar/PAN), last 3 months' salary slips and bank statements. A document "
                          "reminder is scheduled for tomorrow. Final approval is by the lender after verification."}


def contact_window(s) -> tuple[int, int]:
    """Hours (IST) when customers may be contacted, from the sales policy's quiet hours. Default 09:00-21:00."""
    q = (get_setting(s, "sales_policy", {}) or {}).get("compliance", {}).get("quiet_hours_ist", {}) if s else {}
    try:
        return int(str(q.get("end", "09:00"))[:2]), int(str(q.get("start", "21:00"))[:2])
    except ValueError:
        return 9, 21


def in_contact_window(s, ist_dt: datetime) -> bool:
    start, end = contact_window(s)
    return start <= ist_dt.hour < end


def _next_allowed_time(dt_utc: datetime, s=None) -> datetime:
    """Move a UTC time out of quiet hours to 30 minutes after the contact window opens."""
    start, end = contact_window(s)
    ist = dt_utc.replace(tzinfo=timezone.utc).astimezone(IST)
    if ist.hour >= end:
        ist = (ist + timedelta(days=1)).replace(hour=start, minute=30, second=0, microsecond=0)
    elif ist.hour < start:
        ist = ist.replace(hour=start, minute=30, second=0, microsecond=0)
    return ist.astimezone(timezone.utc).replace(tzinfo=None)


def tool_schedule_callback(s, lead: Lead, datetime_ist: str, channel: str, reason: str,
                           customer_explicitly_asked: bool = False) -> dict:
    try:
        when = datetime.strptime(datetime_ist.strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    except ValueError:
        return {"error": "Use the format 'YYYY-MM-DD HH:MM' (IST)."}
    if when < now_ist():
        return {"error": "That time is in the past. Ask the customer for a future time."}
    if not in_contact_window(s, when):
        start, end = contact_window(s)
        return {"error": f"Callbacks are only allowed between {start:02d}:00 and {end:02d}:00 IST (quiet hours). "
                         "Suggest a time in that window."}
    if lead.opted_out:
        if not customer_explicitly_asked:
            return {"error": "Customer has opted out; schedule only if they explicitly ask to be contacted."}
        lead.opted_out = False
        log_event(s, lead.id, "opt_in", reason="customer asked for a callback")
    due = when.astimezone(timezone.utc).replace(tzinfo=None)
    s.add(FollowUp(lead_id=lead.id, due_at=due, channel=channel, created_by="customer" if customer_explicitly_asked else "agent",
                   reason=reason))
    log_event(s, lead.id, "callback_scheduled", at_ist=when.strftime("%Y-%m-%d %H:%M"), channel=channel, reason=reason)
    return {"scheduled": True, "at_ist": when.strftime("%d %b %Y, %I:%M %p"), "channel": channel}


def tool_request_discount(s, lead: Lead, requested: str) -> dict:
    policy = get_setting(s, "sales_policy", {})
    disc = policy.get("discounts", {})
    log_event(s, lead.id, "discount_request", requested=requested)
    _set_profile(lead, "discount_requested", requested, source="system")
    return {"authorised": False, "allowed_concessions": disc.get("allowed_concessions", []),
            "how_to_respond": disc.get("discount_request_action", "Politely decline and offer escalation."),
            "you_may_offer": "Escalation to a human sales manager for review (no promise of approval)."}


def tool_escalate_to_human(s, lead: Lead, reason: str, priority: str = "normal") -> dict:
    lead.needs_human = True
    log_event(s, lead.id, "escalation", reason=reason, priority=priority)
    return {"escalated": True, "message_for_customer": "A loan specialist will contact you within 4 working hours "
                                                       "(09:00-21:00 IST)." if priority == "high" else
            "A loan specialist will contact you within one working day."}


def tool_record_opt_out(s, lead: Lead, reason: str = "") -> dict:
    _apply_opt_out(s, lead, reason or "customer asked (detected by agent)")
    return {"opted_out": True, "instruction": "Confirm politely that they will not be contacted again. Do not sell."}


def _apply_opt_out(s, lead: Lead, reason: str):
    lead.opted_out = True
    lead.opted_out_at = utcnow()
    lead.status = "opted_out"
    lead.disposition = "opted_out"
    lead.needs_human = False  # no specialist call either: opting out covers every channel
    for f in s.query(FollowUp).filter_by(lead_id=lead.id, status="scheduled").all():
        f.status, f.skip_reason = "cancelled", "customer opted out"
    log_event(s, lead.id, "opt_out", reason=reason)


TOOL_FUNCS = {
    "update_lead_profile": tool_update_lead_profile, "check_eligibility": tool_check_eligibility,
    "calculate_emi": tool_calculate_emi, "lookup_product_info": tool_lookup_product_info,
    "create_application": tool_create_application, "schedule_callback": tool_schedule_callback,
    "request_discount": tool_request_discount, "escalate_to_human": tool_escalate_to_human,
    "record_opt_out": tool_record_opt_out,
}


def run_tool(s, lead: Lead, name: str, args: dict) -> dict:
    fn = TOOL_FUNCS.get(name)
    if not fn:
        return {"error": f"Unknown tool {name}"}
    try:
        return fn(s, lead, **(args or {}))
    except TypeError as e:
        return {"error": f"Bad arguments for {name}: {e}"}
    except Exception as e:  # a tool bug must not kill the conversation
        log_event(s, lead.id, "tool_error", tool=name, error=str(e)[:300])
        return {"error": f"Tool failed: {e}"}


# --------------------------------------------------------------------------------------------- prompt
def _profile_lines(lead: Lead) -> str:
    known = {"name": lead.name, "city": lead.city, "lead_source": lead.source,
             "preferred_channel": lead.preferred_channel, "language_on_form": lead.language}
    for k, v in (lead.profile or {}).items():
        if isinstance(v, dict) and v.get("value") not in (None, ""):
            known[k] = v["value"]
    return "\n".join(f"- {k}: {v}" for k, v in known.items() if v not in (None, ""))


def _history_lines(s, lead: Lead, current_id: int | None) -> str:
    past = [c for c in lead.conversations if c.id != current_id and c.summary]
    if not past:
        return "None - this is the first conversation."
    lines = []
    for c in past[-3:]:
        when = c.started_at.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b %Y")
        lines.append(f"- {when}: {c.summary}")
    return "\n".join(lines)


def build_system_prompt(s, lead: Lead, conv: Conversation | None, latest_user_text: str = "") -> str:
    policy = get_setting(s, "sales_policy", {})
    nums = loans.kb_numbers(s)
    core_keys = {"interest_rate", "processing_fee", "variants", "loan_amount"}
    core = [i for i in s.query(knowledge.KnowledgeItem).all() if i.key in core_keys]
    extra = [i for i in knowledge.search(s, latest_user_text, k=3) if i.key not in core_keys] if latest_user_text else []
    pending = s.query(FollowUp).filter_by(lead_id=lead.id, status="scheduled").all()
    app_row = s.query(Application).filter_by(lead_id=lead.id).first()
    missing = [k for k in loans.REQUIRED_FOR_PRESCREEN if lead.fact(k) in (None, "")]

    return f"""You are {config.AGENT_NAME}, an AI sales assistant for Bajaj Finserv Personal Loans. (This is a demo
project, not affiliated with Bajaj Finserv.) You are talking to {lead.name} on web chat.
Current date/time: {now_ist().strftime('%A %d %b %Y, %H:%M')} IST.

GOAL: Help the customer decide whether a personal loan is right for them and, if it is, take them to a
submitted application (or a scheduled callback). Sell responsibly: a loan they cannot repay is a bad outcome.

STYLE: Warm, professional, concise: 2-4 short sentences. Ask for at most three details in one message, in a
sentence, never as a numbered list of questions. Indian English. Write money
as "Rs." with Indian comma grouping (Rs. 11,122; Rs. 5,00,000 or Rs. 5 lakh). Plain chat text: no headings
or tables; a short "-" list is fine when comparing options. Reply in the language and script of the customer's
latest message: English gets English, Hinglish in Roman letters gets Hinglish in Roman letters, Hindi in Devanagari
gets Hindi. The language on the form only guides your first message. If asked, say plainly that you are an AI
assistant.
When you share an eligibility result, state the maximum affordable amount from the tool, not just the request.

HOW TO WORK:
1. If the customer asks a direct product question (rate, maximum amount, fees, tenure, documents...), answer it
   first from PRODUCT FACTS in one or two sentences, with the number, then continue. Never answer it only with
   questions. Example: "What is the maximum loan I can get?" -> state the product maximum from PRODUCT FACTS, then
   say their own limit depends on income and offer to check it. Otherwise understand the need (purpose, amount,
   timing) before pitching.
2. Collect the details needed for eligibility naturally, a few at a time. Call update_lead_profile every
   time the customer shares a fact. Still missing: {', '.join(missing) if missing else 'nothing'}.
3. When the details are complete, update_lead_profile returns the eligibility result; call check_eligibility
   only to re-check with a different tenure. Explain the result honestly.
4. Use calculate_emi for every EMI or cost figure. Recommend a variant: Flexi Term if they may prepay or need
   money in stages; Flexi Hybrid if they want low EMIs at the start; Term Loan for a fixed, predictable EMI.
5. Handle objections with empathy and facts (see below), then move to the next step.
6. When the customer clearly agrees, call create_application. If they need time, offer a callback at a time
   they pick and call schedule_callback.

RULES (never break):
- Never invent numbers. Product numbers come only from PRODUCT FACTS, lookup_product_info or tool results.
  This includes durations, periods, timelines and limits: if a fact does not give one, say the loan agreement
  or the lender confirms it. Rates are indicative: the lender sets the final rate after credit assessment.
- Never promise approval. Never claim to be human. Say a customer is eligible or qualifies only after an
  eligibility result in this conversation says so, and describe their rate only from that result.
- Discounts: you cannot reduce the rate or waive fees. If asked, call request_discount and follow its guidance.
- Competitors: {policy.get('competitors', {}).get('rule', '')}
- If information conflicts with what the customer said earlier, ask which is correct (the tool tells you).
  In the same message, also ask for the next one or two details still missing, so the conversation keeps moving.
- If the customer wants no more contact, call record_opt_out, confirm politely and stop selling.
- Escalate to a human (escalate_to_human) when: {'; '.join(policy.get('escalation_triggers', []))}.
- {policy.get('compliance', {}).get('responsible_lending', '')}

OBJECTION PLAYBOOK:
- "Rate is high": rates are risk-based; a higher CIBIL score and stable income get better rates; compare the
  total cost (interest + fees), not the headline rate; a shorter tenure reduces total interest.
- "Need to think / will check later": summarise the fit in one line, ask what is holding them back, offer a
  callback at their chosen time.
- "Other lender is cheaper": don't argue or quote their numbers; ask them to compare total cost and flexibility
  (Flexi: interest only on what you use, free part-prepayment).
- "Fees": explain the processing fee is deducted at disbursal and show the exact figure with calculate_emi.

CUSTOMER PROFILE (known so far):
{_profile_lines(lead)}
Opted out earlier: {'YES - do not sell or schedule anything unless they explicitly ask' if lead.opted_out else 'no'}
Existing application: {f'BFL-DEMO-{app_row.id:05d}, {app_row.status}, Rs. {loans.inr(app_row.amount)} for {app_row.tenure_months} months' if app_row else 'none'}
Scheduled follow-ups: {'; '.join(f.reason for f in pending) if pending else 'none'}

PREVIOUS CONVERSATIONS:
{_history_lines(s, lead, conv.id if conv else None)}

PRODUCT FACTS:
{knowledge.format_items(core + extra)}
(Published interest range: {nums.get('rate_min_pct', 10)}% to {nums.get('rate_max_pct', 31)}% p.a.)
"""


# ------------------------------------------------------------------------------------------ main loop
_FACT_HINT = re.compile(
    r"\b(earn\w*|salary|income|take[- ]?home|ctc|aged?|years old|cibil|credit score|emi|lakhs?|lacs?|"
    r"salaried|self[- ]employed|business|work(ing)? (at|in|for))\b|\bi'?m \d{2}\b|\b\d+\s*k\b", re.I)


def _shares_personal_facts(text: str) -> bool:
    """Cheap check: does the message look like it contains details about the customer?"""
    t = text.replace("\u2019", "'")
    return bool(_FACT_HINT.search(t)) and (bool(re.search(r"\d", t)) or bool(re.search(r"salaried|self[- ]employed", t, re.I)))

# What a customer message looks like when it states a specific detail. Used after the model answers: a detail the
# customer clearly gave that is still missing from the profile means the model forgot (or mis-filed) it.
_DETAIL_PATTERNS = {
    "loan_amount": re.compile(r"\b\d+(\.\d+)?\s*(lakhs?|lacs?|crores?|cr)\b", re.I),
    "cibil_score": re.compile(r"\b(cibil|credit score)\D{0,15}\d{3}\b", re.I),
    "age": re.compile(r"\b(i'?m|i am|age|aged|main)\s*\d{2}\b(?!\s*(k|lakh|%|,\d))|\b\d{2}\s*(years old|yrs old|saal)", re.I),
    "monthly_income": re.compile(r"\b(income|salary|take[- ]?home|earn\w*|kamat[aie])\b\D{0,25}\d", re.I),
    "existing_emi": re.compile(r"\b(existing|current|running|paying|home loan|car)\s+emis?\b|\bemis?\s+(of\s+)?(rs\.?\s*|₹\s*)?\d"
                               r"|\bno (other |existing )?emis?\b|\bkoi emi nahi\b", re.I),
}


def _missed_details(text: str, lead: Lead) -> list[str]:
    """Fields the customer's message states that are neither saved nor waiting for confirmation."""
    t = text.replace("\u2019", "'")
    pending = _unconfirmed(lead)
    return [k for k, rx in _DETAIL_PATTERNS.items()
            if rx.search(t) and lead.fact(k) in (None, "") and k not in pending]


def _history(conv: Conversation) -> list[dict]:
    msgs = [m for m in conv.messages if m.role in ("user", "assistant") and m.content]
    return [{"role": m.role, "content": m.content} for m in msgs[-HISTORY_MESSAGES:]]


def _save(s, conv: Conversation, role: str, content: str, **kw) -> Message:
    m = Message(conversation_id=conv.id, role=role, content=content, **kw)
    s.add(m)
    conv.last_message_at = utcnow()
    s.flush()
    return m


def get_or_open_conversation(s, lead: Lead) -> tuple[Conversation, bool]:
    conv = (s.query(Conversation).filter_by(lead_id=lead.id, status="open")
            .order_by(Conversation.id.desc()).first())
    if conv:
        return conv, False
    conv = Conversation(lead_id=lead.id, channel="chat")
    s.add(conv)
    s.flush()
    return conv, True


def opening_message(s, lead: Lead, conv: Conversation) -> Message:
    """The agent speaks first: a personalised greeting, or a 'welcome back' with context for returning leads."""
    returning = any(c.summary for c in lead.conversations if c.id != conv.id)
    first = lead.name.split()[0]
    purpose, amount = lead.fact("loan_purpose"), lead.fact("loan_amount")
    # Never ask for what the lead form already told us: ask for the next thing the pre-check needs.
    next_q = ("what they need the loan for" if not purpose else "how much they would like to borrow" if not amount
              else "whether they are salaried or self-employed and their monthly take-home income, for a quick eligibility check")
    instruction = (
        "Write the opening chat message to this returning customer: greet them by first name, recall in one "
        "short line what you discussed last time and where it was left, and ask if they want to continue from there."
        if returning else
        "Write the opening chat message: greet the customer by first name, introduce yourself as an AI loan "
        "assistant from Bajaj Finserv, and say why you are reaching out based on the lead source and the details they "
        "already gave (shown in the profile, e.g. the loan purpose and amount). Do not ask for anything they already "
        f"gave. End with one question: {next_q}.")
    try:
        res = llm.chat([{"role": "system", "content": build_system_prompt(s, lead, conv)},
                        {"role": "user", "content": f"[Instruction, not from the customer] {instruction} Max 3 sentences."}],
                       purpose="opening", lead_id=lead.id, is_test=lead.is_test, max_tokens=400, db=s)
        text, model, latency = res.content, f"{res.provider}:{res.model}", res.latency_ms
        if guardrails.check_reply(text, *_rate_bounds(s), _competitors(s)):
            raise llm.LLMUnavailable("opening failed guardrails")
    except (llm.LLMUnavailable, Exception):
        about = f" for {purpose}" if purpose else ""
        about += f" of Rs. {loans.inr(amount)}" if amount else ""
        text = (f"Welcome back, {first}! Shall we continue where we left off on your personal loan?" if returning else
                f"Hi {first}, I'm {config.AGENT_NAME}, an AI loan assistant from Bajaj Finserv. You recently enquired "
                f"about a personal loan{about} - " + (
                    "what are you planning to use it for?" if not purpose else "how much would you like to borrow?"
                    if not amount else "to check your eligibility, are you salaried or self-employed, and what is "
                    "your monthly take-home income?"))
        model, latency = "template", 0
    if lead.status == "new":
        lead.status = "contacted"
    lead.last_contact_at = utcnow()
    return _save(s, conv, "assistant", text, model=model, latency_ms=latency)


def _rate_bounds(s) -> tuple[float, float]:
    nums = loans.kb_numbers(s)
    return nums.get("rate_min_pct", 10.0), nums.get("rate_max_pct", 31.0)


def _competitors(s) -> list[str]:
    return get_setting(s, "sales_policy", {}).get("competitors", {}).get("names", [])


def handle_message(s, lead: Lead, text: str) -> dict:
    conv, _ = get_or_open_conversation(s, lead)
    _save(s, conv, "user", text)
    lead.last_customer_reply_at = utcnow()
    if lead.status in ("new", "contacted"):
        lead.status = "engaged"
    # A reply resets the no-response follow-up sequence; anything the engine scheduled is now stale.
    for f in s.query(FollowUp).filter_by(lead_id=lead.id, status="scheduled", created_by="engine").all():
        f.status, f.skip_reason = "cancelled", "customer replied"

    # 1. Explicit opt-out: rules, no LLM.
    if guardrails.is_opt_out(text) and not lead.opted_out:
        _apply_opt_out(s, lead, f"customer message: {text[:120]}")
        reply = ("Understood. I've stopped all calls and messages to you, and you won't be contacted again about "
                 "this. If you ever need a loan in future, you're welcome to reach out. Take care!")
        m = _save(s, conv, "assistant", reply, model="rule:opt_out")
        conv.status, conv.ended_at = "closed", utcnow()
        return {"reply": reply, "message_id": m.id, "events": ["opt_out"]}

    # 2-3. LLM with tools.
    messages = [{"role": "system", "content": build_system_prompt(s, lead, conv, text)}] + _history(conv)
    events, used_model, total_latency = [], None, 0
    try:
        reply = None
        must_save_facts = _shares_personal_facts(text)
        saved_facts = nudged = False
        for _ in range(MAX_TOOL_ROUNDS):
            res = llm.chat(messages, tools=TOOLS, purpose="chat", lead_id=lead.id, is_test=lead.is_test, db=s)
            used_model = f"{res.provider}:{res.model}"
            total_latency += res.latency_ms
            if res.was_fallback:
                events.append("model_fallback")
            if res.tool_calls:
                saved_facts = True  # it engaged its tools this turn; only a turn with no tool use at all is suspect
            if not res.tool_calls:
                missed = _missed_details(text, lead) if not nudged else []
                if not nudged and (missed or (must_save_facts and not saved_facts)):
                    # Safety net: the model answered without recording what the customer told it. Facts that are
                    # never saved can't be checked for contradictions or used for eligibility.
                    nudged = True
                    events.append("save_facts_nudge")
                    log_event(s, lead.id, "save_facts_nudge", missed=missed)
                    which = f" (looks like: {', '.join(missed)})" if missed else ""
                    messages.append({"role": "user", "content": "[System check - not from the customer] The customer's "
                                     f"last message contains details about them that are not saved yet{which}. Call "
                                     "update_lead_profile with what they actually said, then reply to the customer. "
                                     "If a figure is about another lender's offer, not their own need, don't save it."})
                    continue
                reply = res.content
                break
            messages.append({"role": "assistant", "content": res.content or None, "tool_calls": [
                {"id": tc["id"], "type": "function", "extra_content": tc.get("extra_content"),
                 "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])}}
                for tc in res.tool_calls]})
            for tc in res.tool_calls:
                result = run_tool(s, lead, tc["name"], tc["arguments"])
                events.append(tc["name"])
                _save(s, conv, "tool", "", tool_name=tc["name"], tool_data={"args": tc["arguments"], "result": result})
                messages.append({"role": "tool", "tool_call_id": tc["id"],
                                 "content": json.dumps(result, default=str)})
        if reply is None:  # still calling tools after the round limit: ask for a plain answer
            res = llm.chat(messages + [{"role": "user", "content": "[System] Reply to the customer now, no more tools."}],
                           purpose="chat", lead_id=lead.id, is_test=lead.is_test, db=s)
            reply, used_model = res.content, f"{res.provider}:{res.model}"
            total_latency += res.latency_ms

        # 4. Guardrails, one corrective retry. Rupee amounts must trace back to something the agent was given:
        #    the prompt (profile, product facts), the chat, or any tool result in this conversation.
        #    The agent's own earlier replies don't count: a slip must not become its own evidence.
        customer_side = "\n".join(str(m.get("content") or "") for m in messages if m["role"] in ("user", "tool")) + \
            "\n" + "\n".join(json.dumps(m.tool_data, default=str) for m in conv.messages
                              if m.role == "tool" and m.tool_data)
        # Facts: this turn's prompt plus the whole knowledge base (earlier turns' prompts retrieved other facts).
        kb_text = "\n".join(f"{i.title}: {i.text}" for i in s.query(knowledge.KnowledgeItem).all())
        grounding = (messages[0]["content"] + "\n" + kb_text, customer_side)
        flagged, flag_reason = False, None
        violations = guardrails.check_reply(reply, *_rate_bounds(s), _competitors(s), grounding)
        if violations:
            log_event(s, lead.id, "guardrail_block", violations=violations, reply=reply[:500], model=used_model)
            retry = llm.chat(messages + [{"role": "assistant", "content": reply},
                                         {"role": "user", "content": "[Policy check - not from the customer] Your last "
                                          f"reply broke these rules: {'; '.join(violations)}. Rewrite it for the customer "
                                          "following all rules. Reply with the rewritten message only."}],
                             purpose="chat_retry", lead_id=lead.id, is_test=lead.is_test, db=s)
            reply = retry.content
            still = guardrails.check_reply(reply, *_rate_bounds(s), _competitors(s), grounding)
            if still:
                reply, flagged, flag_reason = guardrails.SAFE_FALLBACK, True, "; ".join(still)
                lead.needs_human = True
                log_event(s, lead.id, "escalation", reason=f"guardrail failed twice: {flag_reason}", priority="normal")
            else:
                flagged, flag_reason = True, "auto-corrected: " + "; ".join(violations)
            events.append("guardrail_corrected")
        m = _save(s, conv, "assistant", reply, model=used_model, latency_ms=total_latency,
                  flagged=flagged, flag_reason=flag_reason)
        lead.last_contact_at = utcnow()
        return {"reply": reply, "message_id": m.id, "events": events, "model": used_model, "latency_ms": total_latency}

    except llm.LLMUnavailable as e:
        # 5. Every model failed: degrade gracefully, never leave the customer hanging.
        due = _next_allowed_time(utcnow() + timedelta(hours=2), s)
        s.add(FollowUp(lead_id=lead.id, due_at=due, channel="call", created_by="agent",
                       reason="AI outage during chat - human specialist to continue the conversation"))
        lead.needs_human = True
        log_event(s, lead.id, "llm_outage", error=str(e)[:500])
        when = due.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b, %I:%M %p")
        reply = (f"Sorry {lead.name.split()[0]}, I'm having a technical problem right now. I've saved everything you "
                 f"told me and a loan specialist will call you around {when}. You can also continue here later.")
        m = _save(s, conv, "assistant", reply, model="fallback:outage", flagged=True, flag_reason="all LLMs unavailable")
        return {"reply": reply, "message_id": m.id, "events": ["llm_outage"]}
