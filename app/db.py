"""Database models. SQLite locally, Postgres (Neon) in production - same code."""
import json
import secrets
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
                        create_engine, event, select)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import DATABASE_URL, ROOT, utcnow

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def _fit_lengths(_mapper, _conn, target):
    """Trim text to its column's length before saving. SQLite ignores VARCHAR limits but Postgres rejects the
    whole write, so a long model-written reason or flag would otherwise fail a chat turn in production."""
    for col in target.__table__.columns:
        if isinstance(col.type, String) and col.type.length:
            value = getattr(target, col.key, None)
            if isinstance(value, str) and len(value) > col.type.length:
                setattr(target, col.key, value[: col.type.length - 1] + "\u2026")


event.listen(Base, "before_insert", _fit_lengths, propagate=True)
event.listen(Base, "before_update", _fit_lengths, propagate=True)


def _token() -> str:
    return secrets.token_urlsafe(9)


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(32), unique=True, index=True, default=_token)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(160))
    city: Mapped[str | None] = mapped_column(String(80))
    source: Mapped[str] = mapped_column(String(60), default="website")  # website form, partner, campaign...
    preferred_channel: Mapped[str] = mapped_column(String(20), default="whatsapp")  # whatsapp, sms, email, call
    language: Mapped[str] = mapped_column(String(20), default="english")
    consent: Mapped[bool] = mapped_column(Boolean, default=True)  # consent to be contacted (from the lead form)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Facts gathered about the customer: {"monthly_income": {"value": 60000, "at": "...", "history": [...]}}
    profile: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(30), default="new", index=True)
    disposition: Mapped[str | None] = mapped_column(String(40))
    lost_reason: Mapped[str | None] = mapped_column(String(200))
    score: Mapped[float] = mapped_column(Float, default=0.0)
    needs_human: Mapped[bool] = mapped_column(Boolean, default=False)
    followup_count: Mapped[int] = mapped_column(Integer, default=0)
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_customer_reply_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)  # evaluation leads, excluded from reports
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    conversations: Mapped[list["Conversation"]] = relationship(back_populates="lead", order_by="Conversation.id")

    def fact(self, key: str):
        item = (self.profile or {}).get(key)
        return item.get("value") if isinstance(item, dict) else None


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="chat")
    status: Mapped[str] = mapped_column(String(20), default="open")  # open / closed
    summary: Mapped[str | None] = mapped_column(Text)
    analysis: Mapped[dict | None] = mapped_column(JSON)  # intent, sentiment, objections, disposition...
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_message_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)

    lead: Mapped[Lead] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", order_by="Message.id")


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[str] = mapped_column(String(20))  # user / assistant / tool
    content: Mapped[str] = mapped_column(Text, default="")
    tool_name: Mapped[str | None] = mapped_column(String(60))
    tool_data: Mapped[dict | None] = mapped_column(JSON)
    model: Mapped[str | None] = mapped_column(String(80))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    flag_reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Event(Base):
    """Audit trail: every important action the system takes, with who/what/why."""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id"), index=True)
    type: Mapped[str] = mapped_column(String(40), index=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Application(Base):
    __tablename__ = "applications"
    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    tenure_months: Mapped[int] = mapped_column(Integer)
    variant: Mapped[str] = mapped_column(String(30))
    indicative_rate: Mapped[float] = mapped_column(Float)
    emi_estimate: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="documents_pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FollowUp(Base):
    """Scheduled and sent follow-ups. 'Sent' messages are the simulated outbox (no real customers)."""
    __tablename__ = "followups"
    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    channel: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(300))
    created_by: Mapped[str] = mapped_column(String(20), default="engine")  # agent / engine / customer
    status: Mapped[str] = mapped_column(String(20), default="scheduled", index=True)  # scheduled/sent/cancelled/skipped
    message: Mapped[str | None] = mapped_column(Text)
    skip_reason: Mapped[str | None] = mapped_column(String(200))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LLMCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(Integer, index=True)
    purpose: Mapped[str] = mapped_column(String(40))  # chat, analysis, followup, report, eval...
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(80))
    success: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String(300))
    was_fallback: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class KnowledgeItem(Base):
    __tablename__ = "knowledge"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(60), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(300), default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    numbers: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict | list | str | None] = mapped_column(JSON)


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    report_date: Mapped[str] = mapped_column(String(10), index=True)
    metrics: Mapped[dict] = mapped_column(JSON)
    insights_md: Mapped[str] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text)
    delivered_to: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvalRun(Base):
    __tablename__ = "eval_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))  # knowledge / scenarios / benchmark
    prompt_version: Mapped[str] = mapped_column(String(20))
    summary: Mapped[dict] = mapped_column(JSON)
    results: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


@contextmanager
def session_scope():
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def log_event(s, lead_id: int | None, type_: str, **detail) -> None:
    s.add(Event(lead_id=lead_id, type=type_, detail=detail))


def get_setting(s, key: str, default=None):
    row = s.get(Setting, key)
    return row.value if row is not None else default


def set_setting(s, key: str, value) -> None:
    row = s.get(Setting, key)
    if row is None:
        s.add(Setting(key=key, value=value))
    else:
        row.value = value


def init_db() -> None:
    """Create tables and seed the knowledge base and sales policy on first run."""
    Base.metadata.create_all(engine)
    with session_scope() as s:
        if s.scalar(select(KnowledgeItem.id).limit(1)) is None:
            kb = json.loads((ROOT / "data" / "knowledge_base.json").read_text(encoding="utf-8"))
            for f in kb["facts"]:
                s.add(KnowledgeItem(key=f["id"], title=f["title"], text=f["text"], source=f.get("source", ""),
                                    verified=f.get("verified", False), numbers=f.get("numbers", {})))
        if s.get(Setting, "sales_policy") is None:
            policy = json.loads((ROOT / "data" / "sales_policy.json").read_text(encoding="utf-8"))
            s.add(Setting(key="sales_policy", value=policy))
        if s.get(Setting, "simulate_failure") is None:
            s.add(Setting(key="simulate_failure", value=[]))  # e.g. ["groq"] or ["groq", "gemini"]
