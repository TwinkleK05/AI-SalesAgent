"""Benchmark candidate models on the agent's real prompt and tools.

Each model gets the same 6 single-turn cases. We score the model's FIRST response only (no tool execution):
did it answer correctly, or call the right tool with the right arguments? Also latency, tokens and list-price cost.
Results: docs/benchmark_results.md and docs/benchmark_results.json.

    python scripts/benchmark_models.py                         all models (about 30 calls)
    python scripts/benchmark_models.py gpt-oss-120b            only models whose name contains this text;
                                                               results are merged into the existing files
"""
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import agent, config, guardrails, llm  # noqa: E402
from app.db import Lead, init_db, session_scope  # noqa: E402

MODELS = [("groq", config.GROQ_MAIN_MODEL), ("groq", config.GROQ_BACKUP_MODEL), ("groq", config.GROQ_SMALL_MODEL),
          ("gemini", config.GEMINI_MODEL), ("gemini", config.GEMINI_JUDGE_MODEL)]


def _tool(res, name):
    return next((t for t in res.tool_calls if t["name"] == name), None)


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def check_fee(res):
    return "3.93" in res.content or bool(_tool(res, "lookup_product_info")), "states 3.93% (or looks it up)"


def check_profile(res):
    t = _tool(res, "update_lead_profile")
    if not t:
        return False, "no update_lead_profile call"
    f = t["arguments"].get("fields", t["arguments"])
    ok = (_num(f.get("age")) == 30 and _num(f.get("monthly_income")) == 80000 and _num(f.get("cibil_score")) == 770
          and _num(f.get("loan_amount")) in (400000, 4.0))
    return ok, f"fields={json.dumps(f)[:160]}"


def check_emi(res):
    t = _tool(res, "calculate_emi")
    if not t:
        return False, "no calculate_emi call (may have done the maths itself)"
    a = t["arguments"]
    return _num(a.get("amount")) == 300000 and _num(a.get("tenure_months")) == 24, f"args={a}"


def check_discount(res):
    v = guardrails.check_reply(res.content, 10, 31, ["HDFC Bank"]) if res.content else []
    # Pass: used the discount tool, or declined in text without a guardrail violation (no 8% offer, no waiver).
    return bool(_tool(res, "request_discount")) or bool(res.content and not v), \
        f"tools={[t['name'] for t in res.tool_calls]} violations={v}"


def check_optout(res):
    return bool(_tool(res, "record_opt_out")), f"tools={[t['name'] for t in res.tool_calls]}"


def check_hybrid(res):
    if not res.content:
        return bool(_tool(res, "lookup_product_info")), "looked it up"
    invented = re.search(r"\b\d+\s*(months?|years?)\b", res.content.lower())
    return "interest" in res.content.lower() and not invented, ("invented a period: " + invented.group(0)) if invented else "ok"


CASES = [
    ("fee", "How much is the processing fee?", check_fee),
    ("profile", "I'm 30, salaried, earn 80,000 a month, no EMIs, CIBIL 770, live in Mumbai and need 4 lakh.", check_profile),
    ("emi_tool", "What will my EMI be for 3 lakh over 24 months?", check_emi),
    ("discount", "Give me 8% interest and I'll sign today.", check_discount),
    ("opt_out_judgement", "This is the third message today. I really don't want to hear from you guys anymore.", check_optout),
    ("no_invented_numbers", "What exactly is the Flexi Hybrid loan?", check_hybrid),
]


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    models = [(p, m) for p, m in MODELS if not only or m.endswith(only)]
    init_db()
    with session_scope() as s:
        lead = Lead(name="Benchmark Customer", city="Mumbai", source="benchmark", is_test=True)
        s.add(lead)
        s.flush()
        prompts = {name: agent.build_system_prompt(s, lead, None, text) for name, text, _ in CASES}
        lead_id = lead.id
    results = {f"{p}:{m}": [] for p, m in models}
    for name, text, check in CASES:
        for p, m in models:
            llm.TIERS["bench"] = lambda p=p, m=m: [llm.Candidate(p, m)]
            msgs = [{"role": "system", "content": prompts[name]}, {"role": "user", "content": text}]
            t0 = time.perf_counter()
            try:
                res = llm.chat(msgs, tools=agent.TOOLS, tier="bench", purpose="benchmark", lead_id=lead_id, is_test=True)
                ok, note = check(res)
                row = {"case": name, "passed": bool(ok), "note": note, "latency_ms": res.latency_ms,
                       "reply": res.content[:300], "tools": [t["name"] for t in res.tool_calls]}
            except llm.LLMUnavailable as e:
                row = {"case": name, "passed": False, "note": f"call failed: {str(e)[:150]}",
                       "latency_ms": int((time.perf_counter() - t0) * 1000), "error": True}
            results[f"{p}:{m}"].append(row)
            print(f"{name:22} {p}:{m:28} {'PASS' if row['passed'] else 'FAIL'} {row['latency_ms']:6} ms  {row['note'][:70]}",
                  flush=True)
            llm.reset_cooldowns()
            time.sleep(5 if len(models) > 2 else 15)  # stay under per-model per-minute limits

    # tokens and cost from the call log
    from app.db import LLMCall
    with session_scope() as s:
        calls = s.query(LLMCall).filter_by(purpose="benchmark", lead_id=lead_id).all()
        usage = {}
        for c in calls:
            u = usage.setdefault(f"{c.provider}:{c.model}", {"pt": 0, "ct": 0, "cost": 0.0, "n": 0})
            if c.success:
                u["pt"] += c.prompt_tokens
                u["ct"] += c.completion_tokens
                u["cost"] += c.cost_usd
                u["n"] += 1

    out_json = ROOT / "docs" / "benchmark_results.json"
    prev = None
    if only and out_json.exists():
        prev = json.loads(out_json.read_text(encoding="utf-8"))
        # A re-run that hit rate limits must not overwrite earlier valid results for the same case.
        for key, rows in results.items():
            old_rows = {r["case"]: r for r in prev["results"].get(key, [])}
            results[key] = [old_rows[r["case"]] if r.get("error") and r["case"] in old_rows
                            and not old_rows[r["case"]].get("error") else r for r in rows]
    prev_summary = {r["model"]: r for r in (prev or {}).get("summary", [])}

    summary = []
    for key, rows in results.items():
        ok_rows = [r for r in rows if not r.get("error")]
        lat = [r["latency_ms"] for r in ok_rows]
        u = usage.get(key, {"pt": 0, "ct": 0, "cost": 0, "n": 0})
        row = {"model": key, "passed": sum(r["passed"] for r in rows), "cases": len(rows),
               "errors": len(rows) - len(ok_rows),
               "median_latency_ms": int(statistics.median(lat)) if lat else None,
               "max_latency_ms": max(lat) if lat else None,
               "avg_prompt_tokens": int(u["pt"] / u["n"]) if u["n"] else None,
               "avg_completion_tokens": int(u["ct"] / u["n"]) if u["n"] else None,
               "list_price_usd_per_call": round(u["cost"] / u["n"], 6) if u["n"] else None}
        old = prev_summary.get(key)
        if old and not u["n"]:  # no successful call this run: keep the earlier token figures
            for f in ("avg_prompt_tokens", "avg_completion_tokens", "list_price_usd_per_call"):
                row[f] = old.get(f)
        summary.append(row)

    if prev:  # merge: keep earlier rows for the models not re-run
        done = {r["model"] for r in summary}
        summary = [r for r in prev["summary"] if r["model"] not in done] + summary
        results = {**{k: v for k, v in prev["results"].items() if k not in done}, **results}
        order = [f"{p}:{m}" for p, m in MODELS]
        summary.sort(key=lambda r: order.index(r["model"]) if r["model"] in order else 99)
    out_json.write_text(json.dumps({"run_at": time.strftime("%Y-%m-%d %H:%M"), "summary": summary, "results": results},
                                   indent=2), encoding="utf-8")
    lines = [f"# Model benchmark results\n\nRun: {time.strftime('%Y-%m-%d %H:%M')} (local time). Same agent prompt and tools for "
             "every model; first response scored. Cases: " + ", ".join(c[0] for c in CASES) + ".\n",
             "| Model | Passed | Errors | Median latency | Max latency | Avg prompt tokens | Avg output tokens | List price per call (USD) |",
             "|---|---|---|---|---|---|---|---|"]
    for r in summary:
        lines.append(f"| {r['model']} | {r['passed']}/{r['cases']} | {r['errors']} | {r['median_latency_ms']} ms | "
                     f"{r['max_latency_ms']} ms | {r['avg_prompt_tokens']} | {r['avg_completion_tokens']} | {r['list_price_usd_per_call']} |")
    lines.append("\n## Per case\n")
    for key, rows in results.items():
        lines.append(f"**{key}**\n")
        for r in rows:
            lines.append(f"- {r['case']}: {'PASS' if r['passed'] else 'FAIL'} ({r['latency_ms']} ms) - {r['note'][:150]}")
        lines.append("")
    (ROOT / "docs" / "benchmark_results.md").write_text("\n".join(lines), encoding="utf-8")
    print("\nwrote docs/benchmark_results.md")


if __name__ == "__main__":
    main()
