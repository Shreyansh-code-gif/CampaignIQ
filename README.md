# CampaignIQ

**Evidence-driven marketing campaign intelligence engine** built with Python and SQLite.

CampaignIQ turns campaign requests and structured marketing evidence into auditable budget-allocation decisions. It supports objective-aware candidate ranking, shared scope limits, ad-level spending caps, cutoff-aware outcome selection, A/B-test evidence summaries, and constrained creative recommendations.

> This repository contains the engine and its tests. It does **not** include the HackerRank challenge dataset or private evaluation inputs. CampaignIQ is a deterministic rules-based implementation, not a hosted LLM agent.

## What it does

- Selects outcome evidence using request dates, event definitions, and evidence authority.
- Distinguishes measured zero from pending or unavailable secondary metrics.
- Allocates budgets against shared scope caps and ad-specific USD limits.
- Supports cost-per-outcome, net-value, and confirmed-outcome objectives.
- Treats zero remaining capacity as a hard stop and handles indivisible commitments where supported.
- Summarizes supported A/B-test evidence and proposes experiments for explicit test requests.
- Produces structured CSV output and a machine-checkable audit report.

## Architecture

```text
Request CSV + SQLite evidence stores
                |
                v
       Evidence selection layer
                |
                v
     Campaign decision engine
                |
                v
       Allocation + analysis
                |
                v
        Structured CSV output
                |
                v
      Independent policy audit
```

The runtime uses Python's standard library and SQLite. It makes no model-provider or external API calls. The human-readable decision policy is in [`prompts/decision_policy.md`](prompts/decision_policy.md); no LLM prompt is executed.

## Repository layout

- `main.py` — command-line entry point.
- `orchestrator/engine.py` — evidence retrieval, decision logic, and CSV writer.
- `evaluation/evaluate.py` — structural and allocation-policy audit tool.
- `tests/` — regression tests.
- `docs/` — implementation notes and output contract.
- `prompts/` — documented decision policy.
- `config.example.json` — example non-secret configuration.

## Requirements

- Python 3.10+
- Runtime: Python standard library only
- Development tests: `pip install -r requirements-dev.txt`

## Run

The engine expects a request CSV and a directory containing the corresponding SQLite evidence databases. These inputs are not distributed in this repository.

```bash
python main.py --input /path/to/marketing_requests.csv --dataset /path/to/dataset --output output.csv
```

## Test

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests
```

The included regression suite was run locally: **20 tests passed**.

## Audit generated output

```bash
python evaluation/evaluate.py   --input /path/to/marketing_requests.csv   --dataset /path/to/dataset   --output output.csv   --report evaluation/evaluation.md
```

The evaluator checks output structure, case coverage, JSON-array parsing, positive allocations, budget reconciliation, eligible scope membership, shared scope caps, ad-specific dollar caps, zero remaining capacity, and recorded secondary-limit breaches. These checks assess integrity and allocation-policy constraints; they are **not** a prediction of any hidden competition score and do not validate every campaign narrative or independently establish statistical significance.

## Reproducibility and evaluation notes

The prepared challenge run processed 500 scored requests in 1.53 seconds (Python 3.13.5; peak RSS approximately 100 MB). The run used zero LLM calls, zero model tokens, and zero external API calls. The evaluator reported 500/500 case-level integrity/policy checks passing for that prepared output. These results describe that run and its supplied inputs; they do not imply a hidden-test score or a guarantee on other datasets.

## Known limitations

- Deterministic rules do not provide the broad semantic interpretation of a language model.
- Image/video pixels are not decoded. Creative recommendations rely on ad metadata and recorded video-segment metrics; visual details such as SKU appearance, crop, or approval are not independently verified.
- Automated audit checks focus on data integrity and allocation constraints, not hidden scoring, complete narrative quality, or statistical significance.
- Reproducing the original challenge run requires the relevant request CSV and SQLite evidence files, which are intentionally not included here.

## Challenge context

CampaignIQ originated as a solution to the December 2026 HackerRank Orchestrate campaign-analysis challenge. This public repository is a portfolio presentation of the implementation; it does not include challenge datasets or claim an independently verified competition result.
