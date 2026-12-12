# CampaignIQ tool contract

The orchestrator is a deterministic router. Each tool returns `ok`, a compact `summary`, source `evidence_ids`, and a `data` payload used by later tools or retained for traceability.

| Tool | Inputs | Responsibility | Cutoff behavior |
|---|---|---|---|
| `get_campaign_brief` | request `campaign_id` | Finds the matching Markdown campaign brief and returns its text and SHA-256 | Brief is static campaign context |
| `query_performance` | `case_id`, `as_of`, `success_event`, `secondary_metric` | Retrieves case scopes, deliveries, outcome/secondary reports, ad catalog IDs, and ad limits | Deliveries, reports, and limits are filtered to `as_of`; unsettled reports remain visible for pending-state handling |
| `get_comparisons` | performance delivery IDs, `as_of` | Retrieves comparison arms and held-fixed/changed-element descriptions | Only comparisons reported by `as_of` are returned |
| `inspect_creative` | performance ad IDs | Returns ad copy, CTA, media path, file metadata, and optional OCR text | Creative files are static assets; timestamped video-segment reports are retrieved separately by `query_performance` |

## Trace contract

`traces/scored_cases.jsonl` contains one object per scored request:

- `case_id`, `campaign_id`, `as_of`
- `planner.mode` and `planner.planned_tools`
- `tool_calls[]` with tool name, success, summary, and evidence IDs
- `retrieval.request_ids`, `retrieval.tool_evidence_ids`, and `retrieval.decision_evidence_ids`
- `retrieval.unretrieved_decision_evidence_ids`, which must be empty for evaluator PASS
- `decision` counts linked to the final CSV row

Required tool failures stop the case before the decision engine runs. The evaluator independently reconstructs the union of tool evidence IDs and verifies that every output evidence reference is covered by a tool result or the originating request ID.

No API keys, full local filesystem paths, or raw image/video bytes are written to the traces.
