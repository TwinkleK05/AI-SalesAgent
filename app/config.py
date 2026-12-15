"""Settings read from environment variables (.env locally, Render dashboard in production)."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


def utcnow() -> datetime:
    """Naive UTC timestamp, used for every column in the database."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _db_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{ROOT / 'local.db'}"
    # Neon/Render give postgres:// or postgresql:// - SQLAlchemy needs the psycopg driver name.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _db_url()

# --- LLM providers (both free tiers). Model ids are settings so they can change without code edits.
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"

# Main conversation model, a second Groq model (separate per-model quota), then Gemini.
# Checked 2026-12-15 on the free tiers: each Groq model allows 100 requests/day and 8,000 tokens/minute;
# llama-3.1-8b-instant and gemini-2.5-flash are no longer offered; gemini-flash-latest timed out.
GROQ_MAIN_MODEL = os.getenv("GROQ_MAIN_MODEL", "openai/gpt-oss-120b")
GROQ_BACKUP_MODEL = os.getenv("GROQ_BACKUP_MODEL", "openai/gpt-oss-20b")
GROQ_SMALL_MODEL = os.getenv("GROQ_SMALL_MODEL", "qwen/qwen3.8-27b")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")      # ~1.5 s: fast enough as a live fallback
# Free-tier limits are per model, so a second Gemini model adds a separate daily quota.
GEMINI_BACKUP_MODEL = os.getenv("GEMINI_BACKUP_MODEL", "gemini-3.1-flash-lite")
GEMINI_JUDGE_MODEL = os.getenv("GEMINI_JUDGE_MODEL", "gemini-3.5-flash")  # ~9 s, stronger; free tier only 20 requests/day

LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "25"))

# List prices (USD per 1M tokens: input, output) used to estimate what the traffic would cost on a
# paid plan. The free tiers cost nothing; these numbers drive the unit-economics report only.
# Update them from the providers' pricing pages if they change.
PRICE_PER_M_TOKENS = {
    "openai/gpt-oss-120b": (0.15, 0.60),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "qwen/qwen3.8-27b": (0.29, 0.59),
    "gemini": (0.30, 2.50),
}

# --- Access control
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin")  # dashboard / admin APIs (sign-in page; HTTP Basic for scripts)
# One-click "Continue as reviewer" on the sign-in page, so the assignment reviewers need no password.
# Set REVIEWER_ACCESS=off once the review is over.
REVIEWER_ACCESS = os.getenv("REVIEWER_ACCESS", "on").strip().lower() not in ("off", "0", "false", "no")
JOB_TOKEN = os.getenv("JOB_TOKEN", "local-job-token")  # used by the GitHub Actions scheduler
# Deployed (Postgres) means reachable from the internet: default or placeholder secrets are refused there.
IS_DEPLOYED = not DATABASE_URL.startswith("sqlite")
_PLACEHOLDERS = {"", "admin", "password", "change-me", "change-me-too", "local-job-token", "changeme"}


def secret_ok(value: str) -> bool:
    return not IS_DEPLOYED or (value.strip().lower() not in _PLACEHOLDERS and len(value.strip()) >= 8)

# --- Report email (Gmail app password). Optional: without it reports are stored and shown, not emailed.
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
REPORT_RECIPIENTS = [r.strip() for r in os.getenv("REPORT_RECIPIENTS", "").split(",") if r.strip()]

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
AGENT_NAME = os.getenv("AGENT_NAME", "Riya")
