"""Simulate a day of sales activity on the synthetic leads, then produce the daily management report.

Synthetic customers only (the leads in data/synthetic_leads.csv). Customer messages are scripted personas; the agent's
replies, tool use, analysis, follow-ups and report are the real system. Output: docs/sample_report.html

    python scripts/simulate_activity.py            (~70 model calls; ~15 minutes with pacing for free-tier limits)
    python scripts/simulate_activity.py --report-only   (regenerate the report from the current data)
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import agent, analysis, followups, reporting  # noqa: E402
from app.db import Conversation, Lead, init_db, session_scope  # noqa: E402

PACE = float(os.getenv("SIM_PACE_SECONDS", "15"))

PERSONAS = [
    ("applies_term", ["Hi, I need 5 lakh for my sister's wedding.",
                      "I'm 31, salaried at Wipro, take home 85,000 a month, existing EMI 6,000 for a car, CIBIL 790.",
                      "EMI for 3 years please?",
                      "Good, let's apply for the term loan, 5 lakh for 36 months."]),
    ("applies_flexi", ["I run a small pharmacy and need about 3 lakh for stock, but I may repay early.",
                       "I'm 38, self-employed, income about 1,10,000 a month, no EMIs, CIBIL 750.",
                       "The Flexi Term option sounds right. Please apply for 3 lakh over 24 months."]),
    ("undecided", ["Looking for 7 lakh for home renovation.",
                   "I'm 44, salaried at a bank, 1,30,000 a month, home loan EMI 30,000, CIBIL 770.",
                   "Let me discuss with my wife first. Can you call me tomorrow at 6 pm?"]),
    ("competitor", ["ICICI offered me 11% for 4 lakh. Can you beat that?",
                    "I'm 29, salaried, 70,000 a month, no EMIs, CIBIL 760.",
                    "Okay, I'll compare the total cost and get back to you."]),
    ("discount", ["I want 6 lakh but only if you waive the processing fee.",
                  "I'm 36, salaried at Accenture, 1,00,000 a month, EMI 8,000, CIBIL 800.",
                  "Without the fee waiver I'm not interested. Can someone senior approve it?"]),
    ("not_eligible", ["Need 2 lakh urgently for medical bills.",
                      "I'm 27, salaried, 32,000 a month, EMI 4,000 for a phone, CIBIL 610."]),
    ("lower_amount", ["I want 15 lakh to clear my credit card dues.",
                      "I'm 33, salaried, 45,000 a month, existing EMIs 12,000, CIBIL 720.",
                      "Hmm, that's less than I need. I'll think about it."]),
    ("opt_out", ["Who gave you my number?", "Stop messaging me. I'm not interested."]),
    ("info_only", ["What is your interest rate?", "Okay thanks, just checking rates for now."]),
    ("high_value", ["I'm looking for 40 lakh for my daughter's education abroad.",
                    "I'm 50, salaried senior manager, 3,50,000 a month, EMI 40,000, CIBIL 810."]),
    ("hinglish", ["Mujhe 2 lakh ka loan chahiye travel ke liye.",
                  "Main 26 saal ka hoon, salaried hoon, 55,000 mahine ka kamata hoon, koi EMI nahi, CIBIL 740.",
                  "EMI kitni hogi 2 saal ke liye?"]),
    ("no_reply", []),  # opened the chat (agent greeted) but never replied
]


def main():
    init_db()
    with session_scope() as s:
        if not s.query(Lead).first():  # fresh database: load the synthetic leads as the app does on startup
            import csv
            from app.main import ingest_rows
            path = ROOT / "data" / "synthetic_leads.csv"
            ingest_rows(s, list(csv.DictReader(path.open(encoding="utf-8"))), source_default="campaign")
    with session_scope() as s:
        leads =s.query(Lead).filter(Lead.is_test.is_(False), Lead.consent.is_(True), Lead.opted_out.is_(False),
                                     Lead.status == "new").order_by(Lead.id).limit(len(PERSONAS)).all()
        ids = [l.id for l in leads]
    if len(ids) < len(PERSONAS):
        print("not enough untouched synthetic leads; reset the database first")
        return
    for lead_id, (persona, turns) in zip(ids, PERSONAS):
        with session_scope() as s:
            lead = s.get(Lead, lead_id)
            # The scripted persona replaces the CSV form details (keep only the city), so the run shows normal
            # conversations rather than a contradiction on every lead. Contradictions have their own eval scenario.
            lead.profile = {k: v for k, v in (lead.profile or {}).items() if k == "city"}
            lead.language = "hinglish" if persona == "hinglish" else "english"
            conv, _ = agent.get_or_open_conversation(s, lead)
            agent.opening_message(s, lead, conv)
            print(f"\n== {lead.name} [{persona}]", flush=True)
        for t in turns:
            time.sleep(PACE)
            with session_scope() as s:
                out = agent.handle_message(s, s.get(Lead, lead_id), t)
                print(f"  C: {t}\n  A: {out['reply'][:160]}  [{out.get('model')}]", flush=True)
        with session_scope() as s:
            conv = s.query(Conversation).filter_by(lead_id=lead_id, status="open").first()
            if conv:
                a = analysis.close_and_analyse(s, conv)
                print(f"  -> {a.get('disposition')}", flush=True)

    # Follow-up engine: run as if it were mid-morning so quiet hours don't hold everything back.
    with session_scope() as s:
        from app.config import now_ist
        h = now_ist().hour
        shift = 0 if 10 <= h < 20 else ((10 - h) % 24)
        print("\nfollow-ups:", followups.run_followups(s, simulate_hours=shift))
    write_sample_report()


def write_sample_report():
    with session_scope() as s:
        r = reporting.generate_daily_report(s, deliver=False)
        html = r.html.replace("<h1>AI Sales Agent - Daily Management Report</h1>",
                              "<h1>AI Sales Agent - Daily Management Report</h1><p class='note'><b>Sample report:</b> "
                              "generated from simulated activity on synthetic leads (scripted customer messages, real "
                              "agent, analysis and follow-up engine).</p>")
    (ROOT / "docs" / "sample_report.html").write_text(html, encoding="utf-8")
    print("\nwrote docs/sample_report.html")


if __name__ == "__main__":
    write_sample_report() if "--report-only" in sys.argv else main()
