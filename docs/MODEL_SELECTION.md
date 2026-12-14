# Model selection

Constraint set by the project: **everything on free tiers** (no card). That limits the candidates to Groq's and
Google's free APIs. Within that, choices were made on accuracy, latency, reliability and cost, and measured.
Measured results: [benchmark_results.md](benchmark_results.md).

Free-tier facts checked on 2026-12-15 from the providers' own responses:
- Groq: **100 requests/day and 8,000 tokens/minute per model** (from `x-ratelimit-*` headers). Limits are per
  model, so using several models multiplies the daily capacity. `llama-3.1-8b-instant` is no longer offered.
- Gemini: `gemini-2.5-flash` is "no longer available to new users"; `gemini-flash-latest` timed out (>30 s);
  `gemini-3.5-flash-lite` answered in ~1.5 s and `gemini-3.5-flash` in ~9 s.

## Choices by job

| Job | Model | Why | Alternatives considered | Trade-off accepted |
|---|---|---|---|---|
| **Conversation + tool calling** | Groq `openai/gpt-oss-120b` (reasoning effort *low*) | Reliable tool calling (see benchmark), ~1–2 s replies on Groq hardware; 12/12 on the knowledge eval with prompt v2 | `gpt-oss-20b` (faster, weaker at multi-step tool use); `qwen3.8-27b`; Gemini 3.5 flash (strong but ~9 s); paid GPT/Claude models (excluded by the free constraint) | 100 requests/day at 2–3 calls per customer turn is roughly 35–50 turns a day on this model; heavier traffic flows to the backups |
| **First fallback** | Groq `openai/gpt-oss-20b` | Same family and prompt behaviour as the main model, separate quota, same provider SDK format | Going straight to Gemini | Same provider: a Groq-wide outage takes out both, which is why the third option is a different company |
| **Second fallback** | Gemini `gemini-3.5-flash-lite` | Different provider (independent failure), ~1.5 s, supports the same OpenAI-style tool calls | `gemini-3.5-flash` (better, but too slow for live chat) | Slightly different tone; key scenarios are tested on it |
| **Summaries, analysis, follow-up text** | Groq `qwen/qwen3.8-27b` | Separate quota from the conversation model; the JSON it returns is validated against fixed lists (unknown labels are dropped); `<think>` blocks are stripped | Main model (would burn its quota) | Analysis quality slightly below the main model; facts in the database override the model's reading |
| **Evaluation judge** | Gemini `gemini-3.5-flash` | A different model family from the agent avoids grading its own work; latency doesn't matter for grading | Same model as the agent (biased) | ~9 s per grade |
| **Retrieval** | BM25 keyword ranking + synonyms (no model) | 13 short facts: keyword ranking finds the right one, with zero latency, cost or failure modes. Core facts are also always in the prompt | Embeddings (Gemini embedding API): worth it at hundreds of documents; adds a network call per turn | Misses paraphrases with no shared words (mitigated by the synonym list and core facts in the prompt) |
| **Intent / sentiment** | Extracted by the analysis model once per conversation | Free-tier quota: one call instead of one per message | Dedicated classifier per message | No real-time sentiment routing (anger is still caught by the agent's escalation rules) |
| **Lead qualification / conversion prediction** | Deterministic eligibility rules + transparent scoring heuristic | Eligibility must be exact and explainable; no labelled outcome data exists to train a model | Logistic regression / gradient boosting on historical outcomes | Weights are a starting point to calibrate on real data |
| **Speech-to-text / text-to-speech** | Browser Web Speech API (en-IN) | Free, no keys, zero latency to set up; enough to show the voice path | Deepgram / Whisper / ElevenLabs / Sarvam (Indian languages); telephony via Twilio/Vapi | Chrome/Edge only; English (India); not telephony |

## Why tools instead of letting the model answer

The model never does arithmetic or decides eligibility: `calculate_emi` and the eligibility pre-screen are code.
Language models are not reliable at exact compound-interest arithmetic, and a sales conversation that quotes a
wrong EMI is a compliance problem. Tools also make every number auditable: the transcript stores the tool call
and its result.

## Cost view (list prices, if the free tiers were paid)

Prices used (USD per 1M tokens, input/output; update in `app/config.py`): gpt-oss-120b 0.15/0.60,
gpt-oss-20b 0.075/0.30, qwen3.8-27b 0.29/0.59, Gemini flash ~0.30/2.50. Per-conversation numbers are in
[UNIT_ECONOMICS.md](UNIT_ECONOMICS.md).
