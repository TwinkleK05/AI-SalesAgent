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


_MULT = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7, "k": 1e3}
_MONEY = re.compile(r"(?:\brs\.?|₹|\binr)\s*(\d[\d,]*(?:\.\d+)?)\s*(lakhs?|lacs?|crores?|cr\b|k\b)?"
                    r"|\b(\d+(?:\.\d+)?)\s*(lakhs?|lacs?|crores?)\b", re.I)
_NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(lakhs?|lacs?|crores?|cr\b|k\b)?", re.I)


def _to_float(digits: str, unit: str | None) -> float:
    return float(digits.replace(",", "")) * _MULT.get((unit or "").lower(), 1)


def money_amounts(text: str) -> list[float]:
    """Rupee amounts in a reply: 'Rs. 5,00,000', '₹11,122', 'Rs 5 lakh', '22.8 lakh'."""
    out = []
    for m in _MONEY.finditer(_normalise(text)):
        digits, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        try:
            out.append(_to_float(digits, unit))
        except ValueError:
            pass
    return out


def known_numbers(text: str) -> set[float]:
    """Every number in the grounding text, read both as written and with its lakh/crore/k unit."""
    nums = set()
    for m in _NUMBER.finditer(_normalise(text)):
        try:
            nums.add(_to_float(m.group(1), None))
            if m.group(2):
                nums.add(_to_float(m.group(1), m.group(2)))
        except ValueError:
            pass
    return nums


def ungrounded_amounts(reply: str, facts: str, customer: str = "") -> list[float]:
    """Rupee amounts in the reply that match nothing the agent was given (within 1%).
    facts: everything the agent may quote (prompt with product facts and profile, chat, tool results).
    customer: the customer's own figures and tool results; a sum or difference of two of these is also accepted
    (e.g. income minus EMIs). Product limits are not combined: 75 lakh minus 25 lakh means nothing.
    Catches invented figures and slips like 'Rs. 5,000,000' (50 lakh) written for a 5 lakh loan."""
    known = sorted(n for n in known_numbers(facts + "\n" + customer) if n >= 100)
    pool = sorted(n for n in known_numbers(customer) if n >= 100)

    def near(a: float, b: float) -> bool:
        return abs(a - b) <= max(2.0, 0.01 * b)

    bad = []
    for a in money_amounts(reply):
        if a < 1000 or any(near(a, k) for k in known):
            continue
        if len(pool) <= 300 and any(near(a, x + y) or near(a, y - x)
                                    for i, x in enumerate(pool) for y in pool[i + 1:]):
            continue
        bad.append(a)
    return bad


_WORD_NUMS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "twelve": 12, "fifteen": 15, "twenty-four": 24, "twenty four": 24, "forty-eight": 48}
_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to)?\s*(?:working |business |calendar )?"
                       r"(hours?|hrs?|days?|weeks?|months?|years?|yrs?)\b", re.I)
_TO_HOURS = {"h": 1, "d": 24, "w": 168}


def _words_to_digits(text: str) -> str:
    low = _normalise(text).lower()
    for w, n in sorted(_WORD_NUMS.items(), key=lambda x: -len(x[0])):
        low = re.sub(rf"\b{w}\b", str(n), low)
    return low


def _durations(text: str) -> list[tuple[float, str, str]]:
    """(value, family, as written): family 'short' = hours/days/weeks in hours; 'long' = months/years in months."""
    out = []
    for m in _DURATION.finditer(_words_to_digits(text)):
        n, unit = float(m.group(1)), m.group(2)[0]
        if unit in "hdw":
            out.append((n * _TO_HOURS[unit], "short", m.group(0)))
        else:
            out.append((n * (12 if unit == "y" else 1), "long", m.group(0)))
    return out


def ungrounded_durations(reply: str, facts: str, customer: str = "") -> list[str]:
    """Timelines in the reply ('within 4 working days', 'disbursal in 2 days') that no tool result, product fact or
    customer message states. Hours/days/weeks must match a stated timeline (24 hours = 1 day). Months/years
    (tenures, ages) only need the number to be known, since tenures come from the customer and tools."""
    source = facts + "\n" + customer
    stated_short = {v for v, fam, _ in _durations(source) if fam == "short"}
    numbers = known_numbers(_words_to_digits(source))
    bad = []
    for value, fam, written in _durations(reply):
        if fam == "short":
            if not any(abs(value - s) < 0.01 for s in stated_short):
                bad.append(written)
        else:
            raw = float(re.match(r"[\d.]+", written).group(0))
            if not ({raw, value, value / 12} & numbers):
                bad.append(written)
    return bad


def check_reply(reply: str, rate_min: float, rate_max: float, competitors: list[str],
                grounding: tuple[str, str] | None = None) -> list[str]:
    """grounding: (facts, customer) for the amount check, see ungrounded_amounts; None skips it."""
    violations = []
    if grounding is not None:
        for a in ungrounded_amounts(reply, *grounding):
            violations.append(f"amount Rs. {a:,.0f} does not match any tool result, product fact or customer detail "
                              "(use the exact tool figure, written with Indian grouping such as Rs. 5,00,000)")
        for d in ungrounded_durations(reply, *grounding):
            violations.append(f"timeline '{d}' is not stated in any tool result or product fact (only quote timelines "
                              "given there; otherwise say the lender or specialist will confirm)")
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
                # "your fee will be waived", "a waived processing fee", "we'll waive it" - but not the customer's
                # own request described back ("you mentioned wanting to waive the fee").
                or re.search(r"\b(processing fee|fees?|interest)\b[^.]{0,25}\b(is|are|will be|has been|have been|can be|gets?|stands?)\s+(waived|discounted|reduced)", low)
                or re.search(r"\byou('ll| will)? (get|receive|enjoy) (a |an )?(waived|discounted|reduced|special)\b", low)
                or re.search(r"\b(i|we)\s*('ll|will|can|could|shall)?\s*(waive|discount)\b", low)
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
