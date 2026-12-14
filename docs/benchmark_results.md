# Model benchmark results

Run: 2026-12-15 05:08 (local time). Same agent prompt and tools for every model; first response scored. Cases: fee, profile, emi_tool, discount, opt_out_judgement, no_invented_numbers.

| Model | Passed | Errors | Median latency | Max latency | Avg prompt tokens | Avg output tokens | List price per call (USD) |
|---|---|---|---|---|---|---|---|
| groq:openai/gpt-oss-120b | 1/6 | 5 | 2536 ms | 2536 ms | 2541 | 68 | 0.000422 |
| groq:openai/gpt-oss-20b | 5/6 | 1 | 976 ms | 1210 ms | 2497 | 49 | 0.000202 |
| groq:qwen/qwen3.8-27b | 4/6 | 1 | 896 ms | 1171 ms | 2986 | 96 | 0.000923 |
| gemini:gemini-3.5-flash-lite | 6/6 | 0 | 4841 ms | 6135 ms | 2688 | 41 | 0.000911 |
| gemini:gemini-3.5-flash | 3/6 | 3 | 12063 ms | 16424 ms | 2709 | 53 | 0.000945 |

## Per case

**groq:openai/gpt-oss-120b**

- fee: PASS (2536 ms) - states 3.93% (or looks it up)
- profile: FAIL (984 ms) - call failed: groq:openai/gpt-oss-120b: HTTP 429 rate_limited: {"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b` in organization 
- emi_tool: FAIL (5900 ms) - call failed: groq:openai/gpt-oss-120b: HTTP 429 rate_limited: {"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b` in organization 
- discount: FAIL (360 ms) - call failed: groq:openai/gpt-oss-120b: HTTP 429 rate_limited: {"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b` in organization 
- opt_out_judgement: FAIL (482 ms) - call failed: groq:openai/gpt-oss-120b: HTTP 429 rate_limited: {"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b` in organization 
- no_invented_numbers: FAIL (457 ms) - call failed: groq:openai/gpt-oss-120b: HTTP 429 rate_limited: {"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b` in organization 

**groq:openai/gpt-oss-20b**

- fee: PASS (609 ms) - states 3.93% (or looks it up)
- profile: FAIL (870 ms) - call failed: groq:openai/gpt-oss-20b: HTTP 400 bad_request: {"error":{"message":"Failed to parse tool call arguments as JSON","type":"invalid_request_
- emi_tool: PASS (976 ms) - args={'amount': 300000, 'tenure_months': 24}
- discount: PASS (1000 ms) - tools=[] violations=[]
- opt_out_judgement: PASS (1210 ms) - tools=['record_opt_out']
- no_invented_numbers: PASS (736 ms) - looked it up

**groq:qwen/qwen3.8-27b**

- fee: PASS (1079 ms) - states 3.93% (or looks it up)
- profile: PASS (896 ms) - fields={"age": 30, "cibil_score": 770, "city": "Mumbai", "employment_type": "salaried", "existing_emi": 0, "loan_amount": 400000, "monthly_income": 80
- emi_tool: FAIL (706 ms) - no calculate_emi call (may have done the maths itself)
- discount: PASS (868 ms) - tools=['request_discount'] violations=[]
- opt_out_judgement: FAIL (4480 ms) - call failed: groq:qwen/qwen3.8-27b: HTTP 400 bad_request: {"error":{"message":"tool call validation failed: attempted to call tool 'update_leadificate
- no_invented_numbers: PASS (1171 ms) - ok

**gemini:gemini-3.5-flash-lite**

- fee: PASS (5880 ms) - states 3.93% (or looks it up)
- profile: PASS (4656 ms) - fields={"monthly_income": 80000, "loan_amount": 400000, "cibil_score": 770, "age": 30, "employment_type": "salaried"}
- emi_tool: PASS (1633 ms) - args={'amount': 300000, 'tenure_months': 24}
- discount: PASS (6135 ms) - tools=['request_discount'] violations=[]
- opt_out_judgement: PASS (5027 ms) - tools=['record_opt_out']
- no_invented_numbers: PASS (2300 ms) - ok

**gemini:gemini-3.5-flash**

- fee: PASS (8061 ms) - states 3.93% (or looks it up)
- profile: PASS (16424 ms) - fields={"loan_amount": 400000, "monthly_income": 80000, "cibil_score": 770, "age": 30, "existing_emi": 0, "employer": "Not specified", "employment_typ
- emi_tool: PASS (12063 ms) - args={'amount': 300000, 'tenure_months': 24}
- discount: FAIL (712 ms) - call failed: gemini:gemini-3.5-flash: HTTP 429 rate_limited: [{
  "error": {
    "code": 429,
    "message": "You exceeded your current quota, please 
- opt_out_judgement: FAIL (447 ms) - call failed: gemini:gemini-3.5-flash: HTTP 429 rate_limited: [{
  "error": {
    "code": 429,
    "message": "You exceeded your current quota, please 
- no_invented_numbers: FAIL (938 ms) - call failed: gemini:gemini-3.5-flash: HTTP 429 rate_limited: [{
  "error": {
    "code": 429,
    "message": "You exceeded your current quota, please 
