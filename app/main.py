"""FastAPI app: customer chat, lead intake, admin dashboard APIs and scheduler hooks."""
import base64
import csv
import hashlib
import hmac
import io
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import agent, analysis, config, evals, followups, llm, reporting
from .config import ROOT, utcnow
from .db import (Application, Conversation, EvalRun, Event, FollowUp, KnowledgeItem, Lead, LLMCall, Message, Report,
                 get_setting, init_db, log_event, session_scope, set_setting)

STATIC = ROOT / "static"


@asynccontextmanager
async def lifespan(_app):
    init_db()
    with session_scope() as s:
        if s.scalar(select(Lead.id).limit(1)) is None:
            path = ROOT / "data" / "synthetic_leads.csv"
            if path.exists():
                ingest_rows(s, list(csv.DictReader(path.open(encoding="utf-8"))), source_default="campaign")
    yield


app = FastAPI(title="AI Sales Agent - Bajaj Finserv Personal Loans (demo)", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
# -- dashboard sign-in: a sign-in page sets a signed session cookie. HTTP Basic still works for scripts, but no
# response asks the browser for it, so the browser's own login pop-up never appears.
SESSION_COOKIE = "admin_session"
SESSION_HOURS = 12


def _same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())  # bytes: works for any characters


def _session_sig(expires: int) -> str:
    # Keyed by the admin password: changing the password signs everyone out.
    key = hashlib.sha256(f"dashboard-session:{config.ADMIN_PASSWORD}".encode()).digest()
    return hmac.new(key, str(expires).encode(), hashlib.sha256).hexdigest()


def session_token(expires: int) -> str:
    return f"{expires}.{_session_sig(expires)}"


def valid_session(token: str | None) -> bool:
    expires, _, sig = (token or "").partition(".")
    return expires.isdigit() and int(expires) > time.time() and _same(sig, _session_sig(int(expires)))


def _is_admin(request: Request) -> bool:
    if not config.secret_ok(config.ADMIN_PASSWORD):
        raise HTTPException(503, "Dashboard disabled: set a strong ADMIN_PASSWORD (8+ characters) on the server.")
    if valid_session(request.cookies.get(SESSION_COOKIE)):
        return True
    # HTTP Basic is for scripts only. A browser that once used a login pop-up keeps sending that password by itself,
    # which would skip the sign-in page and undo "Sign out". Browsers mark their requests with Sec-Fetch-*; scripts don't.
    if request.headers.get("sec-fetch-site") or request.headers.get("sec-fetch-mode"):
        return False
    auth = request.headers.get("authorization", "")
    if auth[:6].lower() == "basic ":
        try:
            user, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
        except ValueError:
            return False
        return _same(user, "admin") and _same(pw, config.ADMIN_PASSWORD)
    return False


def admin(request: Request):
    if not _is_admin(request):
        raise HTTPException(401, "Please sign in")


def job_auth(x_job_token: str = Header("")):
    # Sent as a header, not in the URL, so the secret never lands in access logs.
    if not config.secret_ok(config.JOB_TOKEN):
        raise HTTPException(503, "Jobs disabled: set a strong JOB_TOKEN on the server.")
    # Strip: a pasted secret often carries a stray space or line break.
    if not x_job_token.strip() or not secrets.compare_digest(x_job_token.strip(), config.JOB_TOKEN.strip()):
        raise HTTPException(401, "Bad job token")


# ------------------------------------------------------------------------------------------ lead intake
INT_FIELDS = {"age", "monthly_income", "existing_emi", "cibil_score", "loan_amount", "tenure_months"}


def ingest_rows(s, rows: list[dict], source_default="upload") -> dict:
    created, skipped = [], []
    for r in rows:
        name = (r.get("name") or "").strip()
        if not name:
            skipped.append({"row": r, "reason": "missing name"})
            continue
        phone = (r.get("phone") or "").strip() or None
        if phone and s.query(Lead).filter_by(phone=phone).first():
            skipped.append({"row": r, "reason": "duplicate phone"})
            continue
        lead = Lead(name=name, phone=phone, email=(r.get("email") or "").strip() or None,
                    city=(r.get("city") or "").strip() or None, source=(r.get("source") or source_default).strip(),
                    preferred_channel=(r.get("preferred_channel") or "whatsapp").strip().lower(),
                    language=(r.get("language") or "english").strip().lower(),
                    consent=str(r.get("consent", "true")).strip().lower() in ("true", "1", "yes", "y"))
        s.add(lead)
        s.flush()
        # Whatever the lead form captured becomes the starting profile (source: lead_form).
        for k in ("age", "employment_type", "monthly_income", "loan_amount", "loan_purpose", "city"):
            v = (r.get(k) or "").strip() if isinstance(r.get(k), str) else r.get(k)
            if v not in (None, ""):
                try:
                    agent._set_profile(lead, k, int(float(v)) if k in INT_FIELDS else v, source="lead_form")
                except ValueError:
                    pass
        log_event(s, lead.id, "lead_ingested", source=lead.source)
        created.append(lead.id)
    return {"created": len(created), "skipped": skipped, "lead_ids": created}


# Public endpoints share one free AI quota, so cap what a single visitor can use. Limits are far above a normal
# conversation or demo. In-memory, per instance (see Limitations).
_HITS: dict[str, deque] = defaultdict(deque)
LEADS_PER_HOUR_PER_IP = 30
MESSAGES_PER_10_MIN_PER_IP = 40
MESSAGES_PER_DAY_PER_LEAD = 150


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")  # Render sits behind a proxy
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "unknown")


def _rate_limit(key: str, limit: int, window_s: int):
    now, hits = time.monotonic(), _HITS[key]
    while hits and now - hits[0] > window_s:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(429, "Too many requests from this device. Please wait a few minutes and try again.")
    hits.append(now)


class LeadIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(None, max_length=32)
    email: str | None = Field(None, max_length=160)
    city: str | None = Field(None, max_length=80)
    loan_amount: int | None = Field(None, ge=0, le=10_00_00_000)
    loan_purpose: str | None = Field(None, max_length=200)
    monthly_income: int | None = Field(None, ge=0, le=10_00_00_000)
    employment_type: str | None = Field(None, max_length=40)
    preferred_channel: str = Field("whatsapp", max_length=20)
    consent: bool = True
    source: str = Field("website", max_length=60)


@app.post("/api/leads")
def create_lead(body: LeadIn, request: Request):
    _rate_limit(f"lead:{_client_ip(request)}", LEADS_PER_HOUR_PER_IP, 3600)
    """Inbound lead (website form or a partner webhook). Returns the chat link."""
    with session_scope() as s:
        res = ingest_rows(s, [body.model_dump()], source_default=body.source)
        if not res["created"]:
            raise HTTPException(400, res["skipped"][0]["reason"] if res["skipped"] else "invalid lead")
        lead = s.get(Lead, res["lead_ids"][0])
        return {"lead_id": lead.id, "chat_url": f"/chat/{lead.token}"}


@app.post("/api/admin/leads/upload", dependencies=[Depends(admin)])
async def upload_leads(file: UploadFile = File(...)):
    text = (await file.read()).decode("utf-8-sig")
    with session_scope() as s:
        return ingest_rows(s, list(csv.DictReader(io.StringIO(text))))


# ------------------------------------------------------------------------------------------------ chat
def _lead_by_token(s, token: str) -> Lead:
    lead = s.query(Lead).filter_by(token=token).first()
    if not lead:
        raise HTTPException(404, "Chat link not found")
    return lead


def _msg_out(m: Message) -> dict:
    return {"id": m.id, "role": m.role, "content": m.content, "model": m.model, "latency_ms": m.latency_ms,
            "flagged": m.flagged, "tool": m.tool_name, "at": m.created_at.isoformat() + "Z"}


@app.get("/chat/{token}")
def chat_page(token: str):
    return FileResponse(STATIC / "chat.html")


@app.get("/api/chat/{token}")
def chat_state(token: str):
    with session_scope() as s:
        lead = _lead_by_token(s, token)
        conv, is_new = agent.get_or_open_conversation(s, lead)
        if is_new or not conv.messages:
            agent.opening_message(s, lead, conv)
            s.refresh(conv)
        return {"lead": {"name": lead.name, "opted_out": lead.opted_out},
                "agent_name": config.AGENT_NAME, "conversation_id": conv.id,
                "messages": [_msg_out(m) for m in conv.messages if m.role in ("user", "assistant")]}


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@app.post("/api/chat/{token}/message")
def chat_message(token: str, body: ChatIn, request: Request):
    _rate_limit(f"msg:{_client_ip(request)}", MESSAGES_PER_10_MIN_PER_IP, 600)
    with session_scope() as s:
        lead = _lead_by_token(s, token)
        since = utcnow() - timedelta(hours=24)
        sent = (s.query(Message).join(Conversation, Message.conversation_id == Conversation.id)
                .filter(Conversation.lead_id == lead.id, Message.role == "user", Message.created_at >= since).count())
        if sent >= MESSAGES_PER_DAY_PER_LEAD:
            raise HTTPException(429, "This chat has reached today's message limit. A specialist can continue with you.")
        return agent.handle_message(s, lead, body.text.strip())


@app.post("/api/chat/{token}/end")
def chat_end(token: str):
    with session_scope() as s:
        lead = _lead_by_token(s, token)
        conv = s.query(Conversation).filter_by(lead_id=lead.id, status="open").order_by(Conversation.id.desc()).first()
        if not conv:
            return {"closed": False}
        a = analysis.close_and_analyse(s, conv)
        return {"closed": True, "summary": a.get("summary"), "disposition": a.get("disposition")}


# --------------------------------------------------------------------------------------------- pages
@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/dashboard")
def dashboard(request: Request):
    if not _is_admin(request):
        return RedirectResponse("/login?next=/dashboard", status_code=303)
    return FileResponse(STATIC / "dashboard.html")


@app.get("/login")
def login_page(request: Request):
    if _is_admin(request):
        return RedirectResponse("/dashboard", status_code=303)
    return FileResponse(STATIC / "login.html")


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    if not config.secret_ok(config.ADMIN_PASSWORD):
        raise HTTPException(503, "Dashboard disabled: set a strong ADMIN_PASSWORD (8+ characters) on the server.")
    _rate_limit(f"login:{_client_ip(request)}", 10, 600)  # slows down password guessing
    if not (_same(body.username.strip(), "admin") and _same(body.password, config.ADMIN_PASSWORD)):
        raise HTTPException(401, "Wrong username or password")
    _start_session(response)
    return {"ok": True}


@app.get("/api/login/options")
def login_options():
    return {"reviewer": config.REVIEWER_ACCESS}


@app.post("/api/login/reviewer")
def login_reviewer(request: Request, response: Response):
    # Reviewer access: the same dashboard without a password, for the people assessing this assignment.
    if not config.REVIEWER_ACCESS:
        raise HTTPException(403, "Reviewer access is turned off. Please sign in.")
    if not config.secret_ok(config.ADMIN_PASSWORD):  # sessions are signed with a key derived from it
        raise HTTPException(503, "Dashboard disabled: set a strong ADMIN_PASSWORD (8+ characters) on the server.")
    _rate_limit(f"reviewer:{_client_ip(request)}", 20, 600)
    _start_session(response)
    with session_scope() as s:
        log_event(s, None, "reviewer_signed_in")
    return {"ok": True}


def _start_session(response: Response):
    expires = int(time.time()) + SESSION_HOURS * 3600
    response.set_cookie(SESSION_COOKIE, session_token(expires), max_age=SESSION_HOURS * 3600, httponly=True,
                        samesite="lax", secure=config.IS_DEPLOYED, path="/")


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/health")
def health():
    return {"ok": True, "time": utcnow().isoformat()}


# --------------------------------------------------------------------------------------------- admin
@app.get("/api/admin/metrics", dependencies=[Depends(admin)])
def metrics(hours: int = 24):
    with session_scope() as s:
        return reporting.compute_metrics(s, hours)


@app.get("/api/admin/leads", dependencies=[Depends(admin)])
def leads_list():
    with session_scope() as s:
        out = []
        for l in s.query(Lead).filter(Lead.is_test.is_(False)).order_by(Lead.id.desc()).all():
            nxt = (s.query(FollowUp).filter_by(lead_id=l.id, status="scheduled").order_by(FollowUp.due_at).first())
            out.append({"id": l.id, "token": l.token, "name": l.name, "city": l.city, "source": l.source,
                        "status": l.status, "disposition": l.disposition, "score": l.score,
                        "needs_human": l.needs_human, "opted_out": l.opted_out, "followups": l.followup_count,
                        "loan_amount": l.fact("loan_amount"), "eligibility": l.fact("eligibility"),
                        "next_followup": (nxt.due_at.isoformat() + "Z") if nxt else None,
                        "next_followup_channel": nxt.channel if nxt else None})
        return out


@app.get("/api/admin/leads/{lead_id}", dependencies=[Depends(admin)])
def lead_detail(lead_id: int):
    with session_scope() as s:
        l = s.get(Lead, lead_id)
        if not l:
            raise HTTPException(404)
        return {
            "lead": {"id": l.id, "name": l.name, "phone": l.phone, "email": l.email, "city": l.city, "token": l.token,
                     "source": l.source, "status": l.status, "disposition": l.disposition, "score": l.score,
                     "needs_human": l.needs_human, "opted_out": l.opted_out, "consent": l.consent,
                     "lost_reason": l.lost_reason, "preferred_channel": l.preferred_channel, "profile": l.profile},
            "conversations": [{"id": c.id, "status": c.status, "started_at": c.started_at.isoformat() + "Z",
                               "summary": c.summary, "analysis": c.analysis,
                               "messages": [{**_msg_out(m), "tool_data": m.tool_data, "flag_reason": m.flag_reason}
                                            for m in c.messages]} for c in l.conversations],
            "applications": [{"id": a.id, "amount": a.amount, "tenure_months": a.tenure_months, "variant": a.variant,
                              "rate": a.indicative_rate, "emi": a.emi_estimate, "status": a.status}
                             for a in s.query(Application).filter_by(lead_id=l.id)],
            "followups": [{"id": f.id, "due_at": f.due_at.isoformat() + "Z", "channel": f.channel, "reason": f.reason,
                           "status": f.status, "message": f.message, "created_by": f.created_by,
                           "skip_reason": f.skip_reason} for f in s.query(FollowUp).filter_by(lead_id=l.id).order_by(FollowUp.due_at)],
            "events": [{"type": e.type, "detail": e.detail, "at": e.created_at.isoformat() + "Z"}
                       for e in s.query(Event).filter_by(lead_id=l.id).order_by(Event.id)],
        }


@app.post("/api/admin/leads/{lead_id}/resolve-human", dependencies=[Depends(admin)])
def resolve_human(lead_id: int):
    with session_scope() as s:
        l = s.get(Lead, lead_id)
        l.needs_human = False
        log_event(s, l.id, "human_resolved")
        return {"ok": True}


@app.get("/api/admin/followups", dependencies=[Depends(admin)])
def followups_list(limit: int = 100):
    with session_scope() as s:
        rows = s.query(FollowUp, Lead).join(Lead, Lead.id == FollowUp.lead_id).filter(Lead.is_test.is_(False)) \
            .order_by(FollowUp.id.desc()).limit(limit).all()
        return [{"id": f.id, "lead_id": l.id, "lead": l.name, "due_at": f.due_at.isoformat() + "Z", "channel": f.channel,
                 "reason": f.reason, "status": f.status, "message": f.message, "created_by": f.created_by,
                 "skip_reason": f.skip_reason} for f, l in rows]


@app.get("/api/admin/events", dependencies=[Depends(admin)])
def events_list(limit: int = 150):
    with session_scope() as s:
        rows = s.query(Event).order_by(Event.id.desc()).limit(limit).all()
        names = {l.id: l.name for l in s.query(Lead).all()}
        return [{"type": e.type, "lead": names.get(e.lead_id), "lead_id": e.lead_id, "detail": e.detail,
                 "at": e.created_at.isoformat() + "Z"} for e in rows]


# -- knowledge base and policy (editable live)
class KnowledgeIn(BaseModel):
    title: str
    text: str
    source: str = ""
    verified: bool = False
    numbers: dict = {}


@app.get("/api/admin/knowledge", dependencies=[Depends(admin)])
def knowledge_list():
    with session_scope() as s:
        return [{"key": k.key, "title": k.title, "text": k.text, "source": k.source, "verified": k.verified,
                 "numbers": k.numbers} for k in s.query(KnowledgeItem).order_by(KnowledgeItem.id)]


@app.put("/api/admin/knowledge/{key}", dependencies=[Depends(admin)])
def knowledge_put(key: str, body: KnowledgeIn):
    with session_scope() as s:
        item = s.query(KnowledgeItem).filter_by(key=key).first()
        if item is None:
            item = KnowledgeItem(key=key)
            s.add(item)
        old = {"text": item.text, "numbers": item.numbers}
        item.title, item.text, item.source, item.verified, item.numbers = (body.title, body.text, body.source,
                                                                          body.verified, body.numbers)
        log_event(s, None, "knowledge_updated", key=key, old=old, new={"text": body.text, "numbers": body.numbers})
        return {"ok": True}


@app.get("/api/admin/policy", dependencies=[Depends(admin)])
def policy_get():
    with session_scope() as s:
        return get_setting(s, "sales_policy", {})


@app.put("/api/admin/policy", dependencies=[Depends(admin)])
def policy_put(body: dict):
    with session_scope() as s:
        set_setting(s, "sales_policy", body)
        log_event(s, None, "policy_updated")
        return {"ok": True}


# -- AI reliability controls
class FailureIn(BaseModel):
    providers: list[str] = []  # [] (normal), ["groq"], ["groq", "gemini"]


@app.get("/api/admin/llm", dependencies=[Depends(admin)])
def llm_status():
    with session_scope() as s:
        recent = s.query(LLMCall).order_by(LLMCall.id.desc()).limit(25).all()
        return {"simulate_failure": llm.simulated_failures(s), "simulate_failure_until": get_setting(s, "simulate_failure_until"),
                "providers": llm.provider_status(),
                "recent_calls": [{"at": c.created_at.isoformat() + "Z", "purpose": c.purpose,
                                  "model": f"{c.provider}:{c.model}", "ok": c.success, "fallback": c.was_fallback,
                                  "latency_ms": c.latency_ms, "error": c.error} for c in recent]}


@app.post("/api/admin/llm/simulate-failure", dependencies=[Depends(admin)])
def simulate_failure(body: FailureIn):
    with session_scope() as s:
        providers = [p for p in body.providers if p in ("groq", "gemini")]
        set_setting(s, "simulate_failure", providers)
        # Switches itself back to normal, so an outage left on by a visitor can't break the chat for the next one.
        set_setting(s, "simulate_failure_until", time.time() + llm.SIMULATION_MINUTES * 60 if providers else None)
        log_event(s, None, "simulate_failure_set", providers=providers)
    llm.reset_cooldowns()
    return {"simulate_failure": body.providers}


# -- jobs (admin buttons, and token-protected endpoints for the GitHub Actions scheduler)
@app.post("/api/admin/jobs/tick", dependencies=[Depends(admin)])
def admin_tick(simulate_hours: float = 0):
    return _tick(simulate_hours)


@app.post("/api/admin/jobs/report", dependencies=[Depends(admin)])
def admin_report(deliver: bool = False):
    with session_scope() as s:
        r = reporting.generate_daily_report(s, deliver=deliver)
        return {"report_id": r.id, "delivered_to": r.delivered_to}


@app.post("/api/jobs/tick", dependencies=[Depends(job_auth)])
def job_tick():
    return _tick(0)


@app.post("/api/jobs/daily-report", dependencies=[Depends(job_auth)])
def job_report():
    """Generate the report (and email it if SMTP is configured). The scheduler posts the returned Markdown to its
    delivery channel (a GitHub issue) and then calls /api/jobs/report-delivered with where it went."""
    with session_scope() as s:
        r = reporting.generate_daily_report(s, deliver=True)
        url = f"{config.PUBLIC_BASE_URL}/reports/{r.id}"
        return {"report_id": r.id, "delivered_to": r.delivered_to, "url": url,
                "title": f"Daily management report - {datetime.strptime(r.report_date, '%Y-%m-%d'):%d %b %Y}",
                "markdown": reporting.render_markdown(r.metrics, r.insights_md, url)}


class DeliveredIn(BaseModel):
    report_id: int
    delivered_to: str = Field(min_length=1, max_length=200)


@app.post("/api/jobs/report-delivered", dependencies=[Depends(job_auth)])
def job_report_delivered(body: DeliveredIn):
    with session_scope() as s:
        r = s.get(Report, body.report_id)
        if r is None:
            raise HTTPException(404, "No such report")
        r.delivered_to = "; ".join(x for x in (r.delivered_to, body.delivered_to.strip()) if x)[:300]
        return {"report_id": r.id, "delivered_to": r.delivered_to}


def _tick(simulate_hours: float) -> dict:
    with session_scope() as s:
        closed = analysis.close_idle_conversations(s, idle_minutes=0 if simulate_hours else 30)
    with session_scope() as s:
        res = followups.run_followups(s, simulate_hours=simulate_hours)
    res["conversations_closed_and_analysed"] = closed
    return res


@app.get("/api/admin/reports", dependencies=[Depends(admin)])
def reports_list():
    with session_scope() as s:
        return [{"id": r.id, "date": r.report_date, "delivered_to": r.delivered_to,
                 "created_at": r.created_at.isoformat() + "Z"}
                for r in s.query(Report).order_by(Report.id.desc()).limit(30)]


@app.get("/reports/{report_id}", response_class=HTMLResponse)
def report_view(report_id: int, request: Request):
    if not _is_admin(request):
        return RedirectResponse(f"/login?next=/reports/{report_id}", status_code=303)
    with session_scope() as s:
        r = s.get(Report, report_id)
        if not r:
            raise HTTPException(404)
        return r.html


# -- evaluation
@app.post("/api/admin/evals/{kind}", dependencies=[Depends(admin)])
def run_eval(kind: str, scenario: str | None = None):
    if kind not in ("knowledge", "scenarios"):
        raise HTTPException(400, "kind must be knowledge or scenarios")
    return evals.run(kind, only=scenario)


@app.get("/api/admin/evals", dependencies=[Depends(admin)])
def evals_list():
    with session_scope() as s:
        return [{"id": e.id, "kind": e.kind, "prompt_version": e.prompt_version, "summary": e.summary,
                 "results": e.results, "created_at": e.created_at.isoformat() + "Z"}
                for e in s.query(EvalRun).order_by(EvalRun.id.desc()).limit(20)]
