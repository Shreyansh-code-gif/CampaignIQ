# Scored agent traces

`scored_cases.jsonl` contains one compact execution trace for each of the 500 scored requests. Each record lists the deterministic planner's tool sequence, tool success summaries, evidence IDs, retrieval-to-decision source coverage, and a decision summary linked to the corresponding output CSV row.

The trace records brief retrieval, cutoff-visible performance retrieval (including video-segment reports), A/B comparison retrieval, and conditional creative inspection. It excludes raw media bytes, credentials, and full local file paths. A zero-length `unretrieved_decision_evidence_ids` array means every evidence source cited by the plan was retrieved by a tool or is the originating request ID.
