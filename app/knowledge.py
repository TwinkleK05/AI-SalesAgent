"""Product knowledge retrieval (BM25 keyword ranking over the knowledge base table).

Why not embeddings: the knowledge base is ~13 short facts. Keyword ranking with a synonym list finds
the right fact reliably, costs nothing, adds no latency and has no API to fail. Embeddings become worth
it when the catalogue grows to hundreds of documents (see docs/MODEL_SELECTION.md).
"""
import math
import re

from .db import KnowledgeItem

SYNONYMS = {
    "rate": ["interest", "roi", "percent", "apr"], "interest": ["rate", "roi"], "roi": ["rate", "interest"],
    "fee": ["charges", "processing", "cost"], "fees": ["charges", "processing"], "charge": ["charges", "fee"],
    "charges": ["fee", "fees"], "cost": ["fee", "charges", "interest"],
    "prepay": ["part-prepayment", "prepayment", "part"], "prepayment": ["part-prepayment", "foreclosure"],
    "close": ["foreclosure"], "foreclose": ["foreclosure"], "preclose": ["foreclosure"], "preclosure": ["foreclosure"],
    "cibil": ["credit", "score", "eligibility"], "score": ["cibil", "credit"], "credit": ["cibil"],
    "eligible": ["eligibility"], "qualify": ["eligibility"], "age": ["eligibility"], "salary": ["income", "eligibility"],
    "income": ["eligibility", "salary"], "documents": ["documents", "kyc", "pan", "aadhaar"], "docs": ["documents"],
    "papers": ["documents"], "kyc": ["documents"], "tenure": ["months", "years", "duration"],
    "years": ["tenure"], "duration": ["tenure"], "emi": ["tenure", "variants", "rate"],
    "flexi": ["variants", "flexi"], "hybrid": ["variants", "flexi"], "dropline": ["variants", "flexi"],
    "amount": ["loan", "lakh"], "lakh": ["amount"], "much": ["amount"], "disbursal": ["process", "24"],
    "fast": ["process", "disbursal"], "quick": ["process"], "time": ["process"], "apply": ["process", "application"],
    "bounce": ["bounce", "penal"], "late": ["penal", "bounce"], "penalty": ["penal", "bounce"],
    "use": ["use_cases", "purpose"], "wedding": ["use_cases"], "medical": ["use_cases"],
}


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9\-]+", text.lower())


def search(s, query: str, k: int = 3) -> list[KnowledgeItem]:
    items = s.query(KnowledgeItem).all()
    if not items:
        return []
    docs = [_tokens(f"{i.key} {i.title} {i.title} {i.text}") for i in items]
    q = _tokens(query)
    q = q + [syn for t in q for syn in SYNONYMS.get(t, [])]
    n, avg = len(docs), sum(len(d) for d in docs) / len(docs)
    df = {}
    for d in docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    scored = []
    for item, d in zip(items, docs):
        score = 0.0
        for t in set(q):
            tf = d.count(t)
            if not tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / avg))
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: -x[0])
    return [i for _, i in scored[:k]]


def format_items(items: list[KnowledgeItem]) -> str:
    lines = []
    for i in items:
        tag = "" if i.verified else " [indicative - say 'up to' / 'around' and that the Key Fact Statement is final]"
        lines.append(f"- {i.title}: {i.text}{tag}")
    return "\n".join(lines)
