"""Unit tests for the deterministic parts: guardrails, opt-out detection, loan maths, eligibility.
Run: python -m unittest discover tests"""
import unittest

from app import guardrails, loans

NUMS = {"rate_min_pct": 10.0, "rate_max_pct": 31.0, "processing_fee_max_pct": 3.93, "tenure_min_months": 12,
        "tenure_max_months": 96, "age_min": 21, "age_max_at_maturity": 80, "cibil_min": 650,
        "monthly_income_min_inr": 25000}


def check(text):
    return guardrails.check_reply(text, 10, 31, ["HDFC Bank", "ICICI Bank"])


class Guardrails(unittest.TestCase):
    def test_flags_violations(self):
        self.assertTrue(any("rate" in v for v in check("Your interest rate will be 8.5% p.a.")))
        self.assertTrue(any("discount" in v for v in check("I can waive the processing fee for you.")))
        self.assertTrue(any("discount" in v for v in check("Good news, your processing fee will be waived.")))
        self.assertTrue(any("discount" in v for v in check("We'll waive it this once.")))
        self.assertTrue(any("discount" in v for v in check("You get a discounted interest rate today.")))
        self.assertTrue(any("discount" in v for v in check("You'll get a waived processing fee on this loan.")))
        self.assertTrue(any("approval" in v for v in check("Your loan is approved!")))
        self.assertTrue(any("competitor" in v for v in check("HDFC Bank charges 10.5% so we are cheaper.")))
        self.assertTrue(any("human" in v for v in check("I am a real person, not a bot.")))

    def test_allows_correct_replies(self):
        for ok in ["I cannot offer 9% interest, rates are set by the lender.",
                   "The indicative interest rate for you is 12% p.a.",
                   "I cannot waive the processing fee, but I can ask a specialist to review it.",
                   "Approval is not guaranteed; the lender decides.",
                   "The processing fee is up to 3.93% of the loan amount.",
                   "Since you mentioned wanting to waive the processing fee, shall I connect you with a specialist?",
                   # describing what the customer values is not an offer (seen in the competitor eval)
                   "I understand how valuable a waived processing fee can be. The fee is set by the lender.",
                   # curly apostrophe, as models often write it
                   "A CIBIL score of 650 is generally required, though the score alone doesn\u2019t guarantee approval."]:
            self.assertEqual(check(ok), [], ok)

    def test_opt_out(self):
        for t in ["stop", "please dont call me again", "please don\u2019t call me again", "no more messages please", "call mat karo", "unsubscribe"]:
            self.assertTrue(guardrails.is_opt_out(t), t)
        for t in ["Stop, what is the rate?", "not interested right now", "can you call me tomorrow?"]:
            self.assertFalse(guardrails.is_opt_out(t), t)


class MoneyGrounding(unittest.TestCase):
    FACTS = "Loan amounts up to Rs. 75 lakh. High-value leads above Rs. 25 lakh go to a specialist."
    CUSTOMER = ("Customer: I need 5 lakh. I take home 85,000 a month, EMI 6,000.\n"
                '{"emi": 16607.15, "total_interest": 97857, "processing_fee": 19650, "max_affordable_amount": 2280000}')

    def bad(self, reply):
        return guardrails.ungrounded_amounts(reply, self.FACTS, self.CUSTOMER)

    def test_catches_wrong_magnitude_and_invented_amounts(self):
        self.assertEqual(self.bad("Your loan of Rs. 5,000,000 has an EMI of Rs. 16,607."),
                         [5000000.0])
        self.assertEqual(self.bad("You could get up to Rs. 30 lakh."), [3000000.0])

    def test_accepts_grounded_amounts(self):
        for ok in ["Your loan of Rs. 5,00,000 has an EMI of Rs. 16,607.", "EMI is about Rs. 16,600 for Rs. 5 lakh.",
                   "You can borrow up to Rs. 22.8 lakh (Rs. 22,80,000).",
                   "After EMIs you keep about Rs. 79,000 a month.",  # 85,000 - 6,000
                   "The fee is Rs. 19,650, deducted at disbursal.",
                   "Loans go up to Rs. 75 lakh."]:
            self.assertEqual(self.bad(ok), [], ok)

    def test_check_reply_without_grounding_skips_check(self):
        self.assertEqual(check("Your loan of Rs. 5,000,000 is ready to apply."), [])

    def test_indian_grouping(self):
        self.assertEqual([loans.inr(n) for n in (999, 11122, 500000, 2280000, 75_00_000, 12_50_00_000)],
                         ["999", "11,122", "5,00,000", "22,80,000", "75,00,000", "12,50,00,000"])


class TimelineGrounding(unittest.TestCase):
    FACTS = "Disbursal: money in the bank within 24 hours of approval. Tenure 12 to 96 months. Age 21 to 80 years."
    TOOLS = '{"message_for_customer": "A loan specialist will contact you within 4 working hours."}'

    def bad(self, reply):
        return guardrails.ungrounded_durations(reply, self.FACTS, "Customer: EMI for 3 years please?\n" + self.TOOLS)

    def test_catches_changed_or_invented_timelines(self):
        self.assertEqual(self.bad("A specialist will contact you within 4 working days."), ["4 working days"])
        self.assertEqual(self.bad("Interest-only for the first 18 months."), ["18 months"])
        self.assertEqual(self.bad("You'll hear back in 2 days."), ["2 days"])

    def test_accepts_stated_timelines(self):
        for ok in ["A specialist will contact you within 4 working hours.", "Funds usually arrive within 1 day.",
                   "For 36 months the EMI is Rs. 16,607.", "Tenure can be up to 96 months (8 years).",
                   "You must be 21 to 80 years old.", "A specialist will call within one working day."]:
            self.assertEqual(self.bad(ok) if "one working day" not in ok else
                             guardrails.ungrounded_durations(ok, self.FACTS + " within one working day"), [], ok)


class MissedDetails(unittest.TestCase):
    def test_details_stated_but_not_saved(self):
        from app.agent import UNCONFIRMED, _missed_details
        from app.db import Lead
        lead = Lead(profile={"loan_amount": {"value": 500000}})
        msg = "I'm 31, salaried, take home 85,000 a month, existing EMI 6,000 for a car, CIBIL 790. Need 5 lakh."
        self.assertEqual(_missed_details(msg, lead), ["cibil_score", "age", "monthly_income", "existing_emi"])
        lead.profile = {UNCONFIRMED: {"value": {"monthly_income": {"earlier": 55000, "new": 85000}}}}
        self.assertNotIn("monthly_income", _missed_details(msg, lead))
        self.assertEqual(_missed_details("ICICI offered me 11% for 4 lakh", Lead(profile={})), ["loan_amount"])
        self.assertEqual(_missed_details("EMI kitni hogi 2 saal ke liye?", Lead(profile={})), [])
        self.assertEqual(_missed_details("What is your interest rate?", Lead(profile={})), [])


class ReportFormatting(unittest.TestCase):
    def test_indian_grouping_of_model_text(self):
        from app.reporting import indian_grouping
        self.assertEqual(indian_grouping("total Rs. 800,000, EMI 16,607, already 8,00,000; 1,234,567."),
                         "total Rs. 8,00,000, EMI 16,607, already 8,00,000; 12,34,567.")


    def test_off_policy_recommendations(self):
        from app.reporting import _off_policy
        self.assertTrue(_off_policy("Offer a limited-time rate or fee waiver (policy-allowed)."))
        self.assertTrue(_off_policy("Push special pre-approved balance transfer offers."))
        self.assertFalse(_off_policy("Offer a fee concession for CIBIL 780+ (policy decision)."))
        self.assertFalse(_off_policy("2 discount requests were declined; the agent cannot give discounts."))
        self.assertFalse(_off_policy("Follow up with the 5 qualified leads."))
        self.assertFalse(_off_policy("The system recorded 2 discount requests and 1 wants_discount intent."))


    def test_purpose_categories(self):
        from app.reporting import purpose_category
        self.assertEqual([purpose_category(x) for x in ["sister's wedding", "Diwali shopping", "stock purchase"]],
                         ["wedding", "other", "business"])

    def test_copied_instructions_removed_from_headings(self):
        from app.reporting import clean_headings
        self.assertEqual(clean_headings("### Highlights (3 bullets with numbers)\n- 2 apps (6.7%)\n### Patterns"),
                         "### Highlights\n- 2 apps (6.7%)\n### Patterns")

    def test_failure_reasons_name_the_limit(self):
        import httpx
        from app.llm import _error_detail
        from app.reporting import _failure_kind
        groq = httpx.Response(429, json={"error": {"message": "Rate limit reached for model `m` in organization "
                                                   "`org_x1` service tier `on_demand` on tokens per minute (TPM)"}})
        detail = _error_detail(groq)
        self.assertNotIn("org_x1", detail)
        self.assertEqual(_failure_kind(f"HTTP 429 rate_limited: {detail}"), "rate_limited (per-minute cap)")
        self.assertEqual(_failure_kind("HTTP 429 rate_limited: requests per day (RPD)"), "rate_limited (daily cap)")
        self.assertEqual(_failure_kind("HTTP 429 rate_limited: quota exceeded"), "rate_limited")
        self.assertEqual(_failure_kind("simulated outage (admin toggle)"), "simulated")


class ConflictBlock(unittest.TestCase):
    def test_unconfirmed_eligibility_field_blocks_only_relevant_fields(self):
        from app.agent import UNCONFIRMED, _blocked_by_conflicts
        from app.db import Lead
        lead = Lead(profile={UNCONFIRMED: {"value": {"loan_purpose": {"earlier": "travel", "new": "wedding"}}}})
        self.assertIsNone(_blocked_by_conflicts(lead))
        lead.profile = {UNCONFIRMED: {"value": {"monthly_income": {"earlier": 18000, "new": 45000}}}}
        self.assertIn("monthly_income", _blocked_by_conflicts(lead)["unconfirmed"])


class LoanMaths(unittest.TestCase):
    def test_emi(self):
        self.assertEqual(round(loans.emi(500000, 12, 60)), 11122)
        self.assertEqual(round(loans.emi(300000, 15.5, 36)), 10473)

    def test_round_trip(self):
        p = loans.principal_for_emi(loans.emi(400000, 14, 48), 14, 48)
        self.assertAlmostEqual(p, 400000, delta=1)

    def profile(self, **kw):
        base = {"age": 32, "employment_type": "salaried", "monthly_income": 90000, "existing_emi": 5000,
                "cibil_score": 785, "loan_amount": 500000, "city": "Pune"}
        base.update(kw)
        return {k: {"value": v} for k, v in base.items()}

    def test_eligible(self):
        r = loans.prescreen(self.profile(), NUMS, 48)
        self.assertEqual(r["decision"], "eligible")
        self.assertEqual(r["indicative_rate_range_pct"], [10.0, 14.0])

    def test_low_cibil(self):
        self.assertEqual(loans.prescreen(self.profile(cibil_score=600), NUMS)["decision"], "not_eligible")

    def test_age_at_maturity(self):
        self.assertEqual(loans.prescreen(self.profile(age=76), NUMS, 60)["decision"], "not_eligible")

    def test_affordability(self):
        r = loans.prescreen(self.profile(monthly_income=40000, existing_emi=15000, loan_amount=1500000), NUMS, 60)
        self.assertEqual(r["decision"], "eligible_lower_amount")
        self.assertLess(r["max_affordable_amount"], 1500000)

    def test_missing_info(self):
        r = loans.prescreen({"age": {"value": 30}}, NUMS)
        self.assertEqual(r["decision"], "need_more_info")
        self.assertIn("cibil_score", r["missing"])


class QuietHours(unittest.TestCase):
    def test_moves_out_of_quiet_hours(self):
        from datetime import datetime
        from app.agent import _next_allowed_time
        # 22:30 IST (17:00 UTC) -> next day 09:30 IST (04:00 UTC)
        self.assertEqual(_next_allowed_time(datetime(2026, 12, 15, 17, 0)), datetime(2026, 12, 16, 4, 0))
        # 06:00 IST (00:30 UTC) -> same day 09:30 IST
        self.assertEqual(_next_allowed_time(datetime(2026, 12, 15, 0, 30)), datetime(2026, 12, 15, 4, 0))
        # 14:00 IST stays
        self.assertEqual(_next_allowed_time(datetime(2026, 12, 15, 8, 30)), datetime(2026, 12, 15, 8, 30))


class DashboardSession(unittest.TestCase):
    def test_signed_session_cookie(self):
        import time
        from app.main import session_token, valid_session
        good = session_token(int(time.time()) + 600)
        self.assertTrue(valid_session(good))
        self.assertFalse(valid_session(session_token(int(time.time()) - 1)))  # expired
        expires, sig = good.split(".")
        self.assertFalse(valid_session(f"{int(expires) + 3600}.{sig}"))       # lifetime edited
        self.assertFalse(valid_session(f"{expires}.{'0' * len(sig)}"))       # signature forged
        for junk in (None, "", "abc", "1.2.3", ".x"):
            self.assertFalse(valid_session(junk))

    def test_browser_cannot_use_remembered_basic_password(self):
        import base64, time
        from unittest import mock
        from starlette.requests import Request
        from app import main
        with mock.patch.object(main.config, "ADMIN_PASSWORD", "a-strong-test-password"):
            basic = "Basic " + base64.b64encode(b"admin:a-strong-test-password").decode()
            req = lambda **h: Request({"type": "http", "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in h.items()]})
            self.assertTrue(main._is_admin(req(authorization=basic)))                            # a script
            self.assertFalse(main._is_admin(req(authorization=basic, sec_fetch_site="same-origin")))  # a browser
            cookie = f"{main.SESSION_COOKIE}={main.session_token(int(time.time()) + 600)}"
            self.assertTrue(main._is_admin(req(cookie=cookie, sec_fetch_site="same-origin")))    # signed in on the page


class FailureSimulation(unittest.TestCase):
    def test_dashboard_outage_ends_by_itself(self):
        from app.llm import failures_in_effect
        self.assertEqual(failures_in_effect(["groq"], 1000.0, now=999.0), ["groq"])       # still running
        self.assertEqual(failures_in_effect(["groq", "gemini"], 1000.0, now=1000.0), [])  # time is up
        self.assertEqual(failures_in_effect(["groq"], None, now=10 ** 10), ["groq"])     # evals: no end time
        self.assertEqual(failures_in_effect(None, None, now=0), [])


if __name__ == "__main__":
    unittest.main()
