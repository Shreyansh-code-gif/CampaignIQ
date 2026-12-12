# CampaignIQ — HackerRank Orchestrate December 2026

**A tool-using campaign decision agent with a deterministic evidence and allocation engine.**

CampaignIQ helps a marketing agency decide which ads to fund, where to run them, and how to use each client's remaining budget. It retrieves campaign briefs and cutoff-visible performance evidence, checks available A/B comparisons, inspects relevant creative metadata and readable on-asset text, then produces a structured campaign plan.

> The orchestrator is deterministic and makes no LLM/API calls. This keeps the run reproducible and free of model-token costs. It is an agent workflow with explicit tools, not a hosted autonomous LLM agent.

## Architecture

```text
Marketing request
       |
       v
Campaign Orchestrator Agent
       |
       +---- get_campaign_brief
       |
       +---- query_performance (as_of cutoff)
       |
       +---- get_comparisons
       |
       +---- inspect_creative (when relevant)
       |
       v
Existing campaign decision engine
       |
       +---- evidence selection and metric aggregation
       +---- objective-aware allocation and constraint checks
       +---- comparison findings / proposed tests
       +---- creative recommendations
       |
       v
output.csv + per-case JSONL traces
       |
       v
Evidence-aware evaluator
```

The agent uses one orchestrator rather than multiple separately deployed agents. This avoids unnecessary coordination and preserves the tested Python decision engine. Required tool failures stop the case before a decision is made; the evaluator verifies that every final evidence reference is covered by the recorded retrieval trace or the originating request ID.

## Tool surface

- `get_campaign_brief` — retrieves the matching campaign brief by `campaign_id`.
- `query_performance` — retrieves case scopes, cutoff-visible deliveries, outcome and secondary reports, effective ad limits, and video-segment reports.
- `get_comparisons` — retrieves cutoff-visible A/B test arms for the case's deliveries.
- `inspect_creative` — retrieves ad copy, CTA, media paths, and local OCR from image assets or sampled video frames when `tesseract` and (for video) `ffmpeg` are installed.

The creative inspector is intentionally conservative: OCR and file metadata do not establish object identity, scene meaning, brand safety, or visual approval. If the local OCR tools are unavailable, it falls back to metadata and ad copy. The deterministic decision engine continues to use the supplied creative metadata and video-segment metrics for its existing supported recommendations.

## What the decision engine does

- Selects outcome evidence using event definitions, reporting dates, settlement dates, and evidence authority.
- Keeps confirmed zero, pending, unavailable, and partial-window states distinct.
- Calculates cost per outcome, net value, and confirmed outcome counts.
- Enforces eligible scopes, shared spend caps, ad-specific USD caps, zero remaining capacity, and secondary-metric limits.
- Handles signed indivisible booking blocks and full-budget alternatives where the request and account records support them.
- Summarizes completed A/B comparisons and proposes a follow-up test when the request calls for one.
- Emits evidence source IDs and a concise rationale.

## Requirements

- Python 3.10+
- Runtime: Python standard library only
- Tests: `python -m pip install -r requirements-dev.txt`
- Optional local creative OCR: `tesseract`; video frame extraction additionally uses `ffmpeg` and `ffprobe`.

## Run the agent

From the challenge repository root, with the supplied `dataset/` directory beside `code/`:

```bash
python main.py --input dataset/marketing_requests.csv --dataset dataset --output output.csv --trace traces/scored_cases.jsonl
```

The agent writes one output row and one JSONL trace per request. The CSV is generated directly by the engine; do not hand-edit or post-process rows.

## Evaluate the run

```bash
python evaluation/evaluate.py --input dataset/marketing_requests.csv --dataset dataset --output output.csv --traces traces/scored_cases.jsonl --report evaluation/evaluation.md
```

The evaluator checks:

1. Exact output header, row count, and case coverage.
2. JSON-array structure for all five JSON columns.
3. Budget reconciliation and positive finite allocations.
4. Eligible scopes and ads with cutoff-visible deliveries.
5. Shared scope caps, ad-specific USD caps, and zero remaining capacity.
6. Confirmed passing secondary metrics for funded candidates.
7. Evidence source IDs, report dates, settlement states, and `as_of` cutoffs.
8. Completed A/B comparison IDs and arms against the SQLite records.
9. Per-case agent tool traces, case/campaign/cutoff identity, successful required tool calls, and linkage between trace summaries and output rows.
10. Evidence handoff coverage: every output source ID must appear in the retrieved tool evidence IDs or the originating request ID.

A PASS is an automated integrity/evidence/policy result. It is not a hidden-score estimate or a guarantee that every campaign recommendation is optimal.

## Tests

```bash
python -m pytest -q
```

## Prepared run results

- Scored requests processed: 500
- Automated evaluator: 500/500 PASS
- Evidence references checked: 7,758 valid; 0 invalid
- Agent traces: 500/500 matched
- Retrieval coverage gaps: 0 across all 500 cases
- Video-segment reports retrieved: 146
- Sample allocation sets: 37/37 match the supplied worked examples order-independently
- Sample creative recommendation arrays: 37/37 exact matches
- Sample comparison arrays: 30/37 exact matches
- Unit tests: 33 passed
- LLM/model calls: 0; model tokens: 0; model/API cost: USD 0.00

These results describe the prepared run and the supplied inputs. They do not establish a hidden HackerRank score.

## Limitations

- No LLM is used; language-heavy requests outside the implemented rules may need further reasoning coverage.
- OCR only extracts readable text. It does not perform semantic visual understanding or independently verify product identity, placement suitability, or visual compliance.
- The evaluator checks evidence provenance, cutoffs, output integrity, policy constraints, and trace-to-output evidence coverage; it does not independently prove statistical significance or judge every narrative claim.
- The original challenge dataset is intentionally not included in `code.zip`; provide the authorized kickoff inputs to reproduce the run.

## Submission integrity

The package excludes the supplied dataset, generated `output.csv`, `.git/`, caches, credentials, and unrelated files. The generated `output.csv` and transcript archive are separate submission artifacts.
