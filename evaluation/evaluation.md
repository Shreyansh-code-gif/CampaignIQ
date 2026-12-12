# CampaignIQ evaluation summary

## Verified run

- Scored requests: **500**
- Evaluator: **500/500 PASS**
- Evidence references: **7,758 valid / 0 invalid**
- Agent traces: **500/500 matched**
- Retrieval-to-decision evidence gaps: **0**
- Video-segment reports retrieved: **146**
- Unit tests: **33 passed**

## Coverage

The evaluator checks output shape and case coverage, JSON fields, budget reconciliation, eligible placements, delivery cutoffs, shared and ad-specific caps, secondary-metric requirements, evidence source validity and settlement dates, A/B comparison references, tool trace identity, and retrieval-to-decision evidence handoff. Campaign-brief evidence IDs are accepted only when the supplied Markdown brief contains the requested campaign ID.

## Limitations

A PASS is an automated integrity/evidence/policy result, not a hidden HackerRank score estimate or a guarantee that every campaign recommendation is optimal. The orchestrator is deterministic and makes no LLM/API calls. Creative inspection can extract readable text with local OCR but does not provide semantic scene understanding or visual compliance review.
