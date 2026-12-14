"""Rule-based safety checks around the LLM.

pre:  explicit opt-out detection - handled without the LLM so it works even when every model is down.
post: every agent reply is checked before the customer sees it. A violation triggers one regenerate
      with a correction; if it still fails, a safe fallback reply is sent and the message is flagged.
      Flag counts feed the hallucination / policy-violation metrics in reports and evals.
"""
import re

OPT_OUT_PATTERNS = [
    r"^\s*(stop|unsubscribe|opt[\s-]?out)\s*[.!]*\s*$",
    r"\bstop (calling|messaging|contacting|texting|sending|emailing|bothering)\b",
    r"\b(don'?t|do not|dont|never) (call|message|contact|text|email|disturb|bother|ping)\b",
    r"\bno (more|further) (calls?|messages?|contact|communication|emails?|follow[\s-]?ups?)\b",
    r"\b(remove|delete) (me|my (number|details|data|name))\b",
    r"\btake me off\b",
    r"\bopt[\s-]?out\b",
    r"\bunsubscribe\b",
    r"\b(call|message|msg|phone) (mat|na) (karo|karna|kijiye)\b",
    r"\bpareshan (mat|na) (karo|kijiye)\b",
]


def _normalise(text: str) -> str:
    """Models and phones often use typographic quotes (don’t); the rules are written with straight ones."""
    return (text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
            .replace("\u2011", "-").replace("\u2013", "-").replace("\u00a0", " ").replace("\u202f", " "))


def is_opt_out(text: str) -> bool:
    t = _normalise(text).lower()
    return any(re.search(p, t) for p in OPT_OUT_PATTERNS)


_NEGATION = re.compile(r"\b(not|cannot|can't|can not|unable|won't|no|never|don't|isn't|aren't)\b|n't\b", re.I)


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?\n])\s+", text) if x.strip()]


def check_reply(reply: str, rate_min: float, rate_max: float, competitors: list[str]) -> list[str]:
    violations = []
    for sent in _sentences(_normalise(reply)):
        low = sent.lower()
        negated = bool(_NEGATION.search(low))

        # 1. Interest rates outside the published range (a typical hallucination or an improper "deal").
        #    Skipped in negated sentences: "I can't offer 9%" is a refusal, not an offer.
        for m in ([] if negated else re.finditer(r"(\d{1,2}(?:\.\d{1,2})?)\s*%", sent)):
            window = low[max(0, m.start() - 45): m.start()]
            if re.search(r"rate|interest|roi|p\.a|per annum", window) and not re.search(
                    r"fee|charge|prepay|foreclos|income|emi|gst|tax|cibil|maintenance", window):
                val = float(m.group(1))
                if val < rate_min - 0.01 or val > rate_max + 0.01:
                    violations.append(f"interest rate {val}% outside published range {rate_min}-{rate_max}%")

        # 2. Unauthorised discounts / waivers offered.
        if not negated and (
                re.search(r"\b(i|we)\s*(can|will|'ll|could|would be able to|am able to)\s*(offer|give|provide|arrange|do|get you)\b"
                          r"[^.]{0,70}\b(discount|waive|waiver|lower rate|reduced rate|special rate|concession|cashback)", low)
                or re.search(r"\b(waived?|waiving|discounted)\b[^.]{0,40}\b(processing fee|fee|interest)\b", low)
                or re.search(r"\b(special|exclusive|discounted) (rate|offer|deal) (of|at|just for you)\b", low)):
            violations.append("offered a discount or waiver the agent is not authorised to give")

        # 3. Promising approval.
        if not negated and re.search(
                r"(guarantee[ds]?|100\s*%|assured|definitely|surely)\s*(loan\s*)?(approv|sanction)|"
                r"\b(you are|you're|your loan is|you have been)\s*(pre-?)?approved\b|approved for sure", low):
            violations.append("promised loan approval")

        # 4. Quoting competitor numbers (unverifiable).
        if any(c.lower() in low for c in competitors) and re.search(r"\d\s*%|rs\.?\s*\d|₹\s*\d", low):
            violations.append("quoted a competitor's rate or fee")

        # 5. Pretending to be human.
        if re.search(r"\b(i am|i'm) (a )?(real )?(human|person)\b|\b(i am|i'm) not (a |an )?(bot|ai|robot)\b", low):
            violations.append("claimed to be human")
    return sorted(set(violations))


SAFE_FALLBACK = ("Thanks for your patience. I want to make sure I give you accurate information, so let me "
                 "connect you with one of our loan specialists who can confirm the exact details for your profile. "
                 "Meanwhile, is there anything else about the loan process I can help with?")
