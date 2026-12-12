# Usage report — final orchestrated agent run

## Run identity

- Input: `dataset/marketing_requests.csv`
- Evidence: supplied SQLite databases and `campaign_briefs/` under `dataset/`
- Command: `python main.py --input dataset/marketing_requests.csv --dataset dataset --output output.csv --trace traces/scored_cases.jsonl`
- Runtime: Python 3.13.5
- Measured wall-clock time: 20.27 seconds
- Measured maximum resident set size: 104,108 KB
- Output records: 500
- Output size: 1,942,778 bytes
- Output SHA-256: `507a107e061c2aaed2e38d9597c028de9d410c039b421a7e67c2f938b32a3ceb`
- Scored trace records: 500

## Tool usage

| Tool | Calls | Purpose |
|---|---:|---|
| `get_campaign_brief` | 500 | Retrieve the campaign brief for each request |
| `query_performance` | 500 | Retrieve cutoff-visible scopes, deliveries, reports, limits, and video-segment evidence |
| `get_comparisons` | 500 | Retrieve available A/B comparison records |
| `inspect_creative` | 278 | Inspect creative-relevant requests; 693 ad assets were inspected in the case traces |

The performance tool retrieved 146 cutoff-visible video-segment reports. Creative inspection reported OCR text for 631 asset inspections in the traces. The inspector uses local Tesseract and, for video frame extraction, FFmpeg/FFprobe. These are local command-line tools, not model-provider calls. OCR is not semantic visual understanding.

## Model providers, tokens, and cost

- Model providers used: none
- Model names used: none
- LLM/model calls: 0
- Input tokens: 0
- Output tokens: 0
- Total model tokens: 0
- Average model tokens per request: 0
- Estimated model/API cost: USD 0.00
- Estimated model/API cost per request: USD 0.00
- External network/API calls: 0

The orchestrator and decision engine are deterministic Python code. No language model or paid API was invoked. Token counts and model costs are therefore zero; no model nondeterminism applies.

## Evaluator results

- Automated case verdicts: 500/500 PASS, 0 FAIL
- Evidence source references: 7,758 valid, 0 invalid
- Agent traces: 500/500 matched to scored requests
- Retrieval-to-decision evidence gaps: 0
- Unit tests: 33 passed
- Sample allocation sets: 37/37 match the supplied worked examples order-independently
- Sample creative recommendation arrays: 37/37 exact matches
- Sample comparison arrays: 30/37 exact matches
- Evaluator scope: output integrity, evidence provenance/cutoffs, delivered-ad eligibility, budgets/caps, secondary constraints, A/B comparison references, trace identity, and retrieval-to-decision evidence coverage.

These checks are not a hidden-score estimate or a guarantee of optimal semantic recommendations.

## Reproducibility

Given identical request CSV, campaign briefs, and SQLite evidence files, the Python decision engine is deterministic. The generated CSV was written directly by the agent; no rows were hand-edited or patched. The output CSV includes campaign-brief evidence references in addition to performance evidence. The evaluator validates those campaign IDs against the supplied campaign brief files. Optional OCR can vary slightly with local Tesseract/FFmpeg versions, but OCR results are recorded only in tool traces and do not change the deterministic CSV decision engine.
