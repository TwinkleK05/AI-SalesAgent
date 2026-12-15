"""Deterministic loan maths: EMI, indicative rate, eligibility pre-screen.

The LLM never does arithmetic or decides eligibility itself - it calls these functions as tools.
Thresholds come from the knowledge base (editable), so a change in product rules applies at once.
Assumptions that are ours (not published by Bajaj) are marked ASSUMPTION and documented.
"""
from .db import KnowledgeItem

MAX_LOAN = 75_00_000
FOIR_LIMIT = 0.50  # ASSUMPTION: total EMIs (existing + new) should stay within 50% of monthly income.

# ASSUMPTION: indicative rate bands by CIBIL score, clamped to the published 10%-31% range.
RATE_BANDS = [(780, 10.0, 14.0), (740, 13.0, 18.0), (700, 16.0, 22.0), (650, 20.0, 31.0)]


def inr(n) -> str:
    """Indian digit grouping: 2280000 -> '22,80,000'. Tool text uses this so models copy the right format."""
    n = int(round(float(n)))
    sign, d = ("-" if n < 0 else ""), str(abs(n))
    if len(d) <= 3:
        return sign + d
    head, tail = d[:-3], d[-3:]
    head = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1])
    return f"{sign}{head},{tail}"


def kb_numbers(s) -> dict:
    nums = {}
    for item in s.query(KnowledgeItem).all():
        nums.update(item.numbers or {})
    return nums


def emi(principal: float, annual_rate_pct: float, months: int) -> float:
    r = annual_rate_pct / 1200
    if r == 0:
        return principal / months
    f = (1 + r) ** months
    return principal * r * f / (f - 1)


def principal_for_emi(max_emi: float, annual_rate_pct: float, months: int) -> float:
    r = annual_rate_pct / 1200
    f = (1 + r) ** months
    return max_emi * (f - 1) / (r * f)


def indicative_rate(cibil: int | None, nums: dict) -> tuple[float, float]:
    lo_cap, hi_cap = nums.get("rate_min_pct", 10.0), nums.get("rate_max_pct", 31.0)
    if not cibil:
        return lo_cap, hi_cap
    for floor, lo, hi in RATE_BANDS:
        if cibil >= floor:
            return max(lo, lo_cap), min(hi, hi_cap)
    return hi_cap, hi_cap


def emi_breakdown(amount: int, months: int, rate: float, nums: dict) -> dict:
    m = emi(amount, rate, months)
    fee_pct = nums.get("processing_fee_max_pct", 3.93)
    return {
        "loan_amount": int(amount),
        "tenure_months": int(months),
        "annual_rate_pct": round(rate, 2),
        "term_loan_emi": round(m),
        "total_interest": round(m * months - amount),
        "total_repayment": round(m * months),
        "flexi_hybrid_initial_interest_only_emi": round(amount * rate / 1200),
        "max_processing_fee": round(amount * fee_pct / 100),
        "note": "Indicative only. Final rate, fees and EMI are set by the lender after credit assessment.",
    }


REQUIRED_FOR_PRESCREEN = ["age", "employment_type", "monthly_income", "existing_emi", "cibil_score",
                          "loan_amount", "city"]


def prescreen(profile: dict, nums: dict, tenure_months: int | None = None) -> dict:
    """Indicative eligibility check. Returns a decision plus the reasons, so the agent can explain it."""
    val = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in profile.items()}
    missing = [k for k in REQUIRED_FOR_PRESCREEN if val.get(k) in (None, "")]
    if "existing_emi" in missing and val.get("monthly_income"):
        missing.remove("existing_emi")  # treat unknown existing EMI as 0 only if income known; agent should still ask
        val["existing_emi"] = 0
    if missing:
        return {"decision": "need_more_info", "missing": missing,
                "message": "Collect these details before checking eligibility: " + ", ".join(missing)}

    tenure = int(tenure_months or val.get("tenure_months") or 60)
    tenure = max(nums.get("tenure_min_months", 12), min(tenure, nums.get("tenure_max_months", 96)))
    age, income = float(val["age"]), float(val["monthly_income"])
    existing, cibil, amount = float(val["existing_emi"] or 0), int(val["cibil_score"]), float(val["loan_amount"])
    reasons, hard_fail = [], False

    if age < nums.get("age_min", 21):
        reasons.append(f"Minimum age is {nums.get('age_min', 21)}.")
        hard_fail = True
    max_age = nums.get("age_max_at_maturity", 80)
    if age + tenure / 12 > max_age:
        reasons.append(f"Age at loan maturity would exceed {max_age}; a shorter tenure is needed.")
        hard_fail = True
    if cibil < nums.get("cibil_min", 650):
        reasons.append(f"CIBIL score {cibil} is below the usual minimum of {nums.get('cibil_min', 650)}.")
        hard_fail = True
    if income < nums.get("monthly_income_min_inr", 25000):
        reasons.append(f"Monthly income is below the commonly required Rs. {inr(nums.get('monthly_income_min_inr', 25000))}.")
        hard_fail = True

    lo, hi = indicative_rate(cibil, nums)
    rate = round((lo + hi) / 2, 2)
    max_emi_capacity = FOIR_LIMIT * income - existing
    max_amount = 0 if max_emi_capacity <= 0 else min(MAX_LOAN, principal_for_emi(max_emi_capacity, rate, tenure))
    max_amount = int(max_amount // 10_000 * 10_000)
    requested_emi = emi(min(amount, MAX_LOAN), rate, tenure)

    if hard_fail:
        decision = "not_eligible"
    elif max_amount <= 0:
        decision = "not_eligible"
        reasons.append("Existing EMIs already use more than 50% of income, so a new EMI is not affordable.")
    elif amount > max_amount:
        decision = "eligible_lower_amount"
        reasons.append(f"Requested Rs. {inr(amount)} needs an EMI of about Rs. {inr(requested_emi)}, "
                       f"which takes total EMIs above 50% of income. Affordable amount over {tenure} months "
                       f"is about Rs. {inr(max_amount)}.")
    else:
        decision = "eligible"
        reasons.append("Meets age, CIBIL, income and affordability checks (indicative).")

    return {
        "decision": decision,
        "reasons": reasons,
        "indicative_rate_range_pct": [lo, hi],
        "rate_used_for_estimate_pct": rate,
        "tenure_months": tenure,
        "requested_amount": int(amount),
        "requested_amount_emi": round(requested_emi),
        "max_affordable_amount": max_amount,
        "emi_to_income_after_loan_pct": round(100 * (existing + requested_emi) / income, 1),
        "note": "Indicative pre-screen only, not an approval. The lender makes the final credit decision.",
    }
