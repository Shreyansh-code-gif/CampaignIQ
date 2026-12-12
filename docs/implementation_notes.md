# Implementation notes

## Agent architecture

`orchestrator/agent.py` is the entry point for the tool-using campaign agent. It plans and invokes campaign brief, performance, and comparison tools for each request. It adds creative inspection when the question depends on copy, image, video, artwork, placement visibility, or other creative details. It then calls the existing `process_case` decision engine and writes a compact per-case JSONL trace.

`orchestrator/tools.py` provides the four explicit tools. Performance retrieval filters historical deliveries, reports, ad limits, and video-segment reports to the request's `as_of` cutoff. Unsettled reports remain available so the engine can represent pending outcomes. Comparison retrieval is limited to test records available by the cutoff. Creative inspection returns the ad copy and CTA, checks that the referenced media file exists under the dataset directory, and optionally extracts on-asset text with local Tesseract OCR. Video OCR samples one frame with FFmpeg/FFprobe. OCR is not object recognition or semantic visual approval.

The orchestrator fails closed if any required tool returns `ok=false`. Each trace records the union of retrieved tool evidence IDs and the source IDs cited by the final decision. The evaluator verifies those sets against the final `evidence_refs_json`; request IDs are separately recorded because some derived bundle recommendations cite their originating case. Campaign-brief IDs are treated as valid evidence sources only when the corresponding supplied Markdown brief contains the requested campaign ID.

## Decision engine

The engine uses SQLite evidence stores for delivery, scope, outcome, secondary metric, ad, ad-limit, A/B test, and video-segment records. It applies the exact requested success event, report stage, report/settlement cutoff, evidence authority, objective, and secondary limit. It distinguishes measured zero from pending/unavailable states. Allocation uses eligible scopes, shared scope caps, ad-specific dollar caps, and zero remaining capacity. Positive `remaining_capacity` is a unit count, not a USD cap.

Signed indivisible booking quotes and full-budget alternatives have dedicated handling. A `NULL` scope-level `max_spend_usd` means no scope cap was recorded; a signed ad-specific quote can therefore supply the actual booking cap. An explicit scope cap of zero remains a hard stop.

## Evaluator

`evaluation/evaluate.py` checks output shape, request coverage, budget reconciliation, delivered ad/scope eligibility, scope/ad caps, secondary metric compliance, evidence source existence, report dates, settlement states, comparison IDs/arms, trace identity, required-tool success, and trace-to-output evidence coverage. It produces one verdict per scored case.

The evaluator is an automated integrity/evidence/policy audit, not a hidden-score predictor, semantic judge of every rationale, or statistical significance test.

## Reproducibility

The runtime has no third-party Python dependencies and makes no external API calls. Optional local OCR requires Tesseract; video frame extraction also requires FFmpeg and FFprobe. If those tools are absent, creative inspection reports metadata-only status and the agent continues.
