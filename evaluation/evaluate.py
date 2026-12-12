from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

EXPECTED_COLUMNS = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]
JSON_COLUMNS = [
    "allocations_json", "decision_metrics_json", "creative_recommendations_json",
    "comparisons_json", "evidence_refs_json",
]
CREATIVE_INTENT = (
    "creative", "copy", "image", "video", "clip", "opening", "shot", "artwork",
    "asset", "visual", "visible", "frame", "headline", "cta", "screen", "address",
    "keep visible", "production rule", "storefront",
)


def load_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return reader.fieldnames, list(reader)


def parse_array(row, column, errors):
    try:
        value = json.loads(row[column])
    except Exception as exc:
        errors.append(f"{column} is not valid JSON ({exc})")
        return []
    if not isinstance(value, list):
        errors.append(f"{column} must contain a JSON array")
        return []
    if any(not isinstance(item, dict) for item in value):
        errors.append(f"{column} must contain only JSON objects")
        return []
    return value


def _attach_databases(conn, dataset):
    names = {
        "scopes": "case_scopes.sqlite", "limits": "ad_limits.sqlite",
        "deliveries": "delivery_report.sqlite", "outcomes": "outcome_reports.sqlite",
        "secondary": "secondary_reports.sqlite", "ads": "ads.sqlite",
        "tests": "ab_tests.sqlite", "segments": "video_segment_metrics.sqlite",
    }
    for alias, filename in names.items():
        path = dataset / filename
        if path.exists():
            conn.execute(f"ATTACH DATABASE ? AS {alias}", (str(path.resolve()),))
    return names


def _table_exists(conn, alias, table):
    try:
        return conn.execute(f"SELECT 1 FROM {alias}.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
    except sqlite3.Error:
        return False


def _load_campaign_brief_index(dataset, requests):
    """Index campaign IDs only when a supplied brief actually contains them."""
    brief_dir = Path(dataset) / "campaign_briefs"
    brief_texts = []
    if brief_dir.is_dir():
        for path in sorted(brief_dir.glob("*.md")):
            try:
                brief_texts.append(path.read_text(encoding="utf-8"))
            except OSError:
                continue
    result = {}
    for request in requests:
        campaign_id = str(request.get("campaign_id") or "")
        if campaign_id and any(campaign_id in content for content in brief_texts):
            result[campaign_id] = {"kind": "campaign-brief"}
    return result


def _load_source_index(conn, request_ids):
    index = {case_id: {"kind": "case"} for case_id in request_ids}
    specs = [
        ("scope", "scopes", "case_scopes", "scope_id", None),
        ("delivery", "deliveries", "delivery_report", "delivery_id", "delivery_date"),
        ("outcome-report", "outcomes", "outcome_reports", "report_id", "reported_on"),
        ("secondary-report", "secondary", "secondary_reports", "report_id", "reported_on"),
        ("ad-limit", "limits", "ad_limits", "limit_id", "reported_on"),
        ("ad", "ads", "ads", "ad_id", None),
        ("comparison", "tests", "ab_tests", "comparison_id", "reported_on"),
        ("video-segment", "segments", "video_segment_metrics", "segment_report_id", "reported_on"),
    ]
    for kind, alias, table, id_col, date_col in specs:
        if not _table_exists(conn, alias, table):
            continue
        cols = [id_col]
        if date_col:
            cols.append(date_col)
        if kind in {"outcome-report", "secondary-report"}:
            cols.append("settles_on")
        if kind == "ad-limit":
            cols.append("effective_on")
        query = f"SELECT {','.join(cols)} FROM {alias}.{table}"
        try:
            for row in conn.execute(query):
                source_id = row[0]
                if source_id is None:
                    continue
                info = {"kind": kind}
                if date_col:
                    info[date_col] = row[1]
                if kind in {"outcome-report", "secondary-report"}:
                    info["settles_on"] = row[2]
                if kind == "ad-limit":
                    info["effective_on"] = row[2]
                index[str(source_id)] = info
        except sqlite3.Error:
            continue
    return index


def _load_traces(traces_path):
    traces, counts, errors = {}, Counter(), []
    if traces_path is None:
        return traces, counts, errors
    path = Path(traces_path)
    if not path.is_file():
        return traces, counts, [f"agent trace file is missing: {path}"]
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                trace = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append(f"trace line {line_number} is invalid JSON: {exc}")
                continue
            case_id = trace.get("case_id")
            if not case_id:
                errors.append(f"trace line {line_number} has no case_id")
                continue
            counts[case_id] += 1
            traces[case_id] = trace
    return traces, counts, errors


def _validate_trace(trace, req, out, arrays, trace_count):
    errors = []
    if trace_count == 0:
        return ["missing agent trace"]
    if trace_count != 1:
        errors.append(f"agent trace appears {trace_count} times; expected exactly once")
    if not trace:
        return errors or ["missing agent trace"]
    if trace.get("case_id") != req.get("case_id"):
        errors.append("agent trace case_id does not match request")
    if trace.get("campaign_id") != req.get("campaign_id"):
        errors.append("agent trace campaign_id does not match request")
    if trace.get("as_of") != req.get("as_of"):
        errors.append("agent trace cutoff does not match request as_of")
    calls = trace.get("tool_calls") or []
    names = [call.get("tool") for call in calls if isinstance(call, dict)]
    for required in ("get_campaign_brief", "query_performance", "get_comparisons"):
        if required not in names:
            errors.append(f"agent trace is missing required tool call: {required}")
    question = (req.get("question") or "").lower()
    if any(term in question for term in CREATIVE_INTENT) and "inspect_creative" not in names:
        errors.append("agent trace is missing inspect_creative for a creative-dependent request")
    for call in calls:
        if isinstance(call, dict) and call.get("ok") is not True:
            errors.append(f"agent tool call failed: {call.get('tool', 'unknown')}")
    brief = next((call for call in calls if call.get("tool") == "get_campaign_brief"), None)
    if brief and brief.get("summary", {}).get("campaign_id") != req.get("campaign_id"):
        errors.append("campaign brief tool did not record the requested campaign_id")
    if brief and brief.get("summary", {}).get("found") is not True:
        errors.append("campaign brief tool did not retrieve the requested brief")
    perf = next((call for call in calls if call.get("tool") == "query_performance"), None)
    if perf and perf.get("summary", {}).get("cutoff") != req.get("as_of"):
        errors.append("performance tool did not record the request cutoff")
    if perf and perf.get("summary", {}).get("case_id") != req.get("case_id"):
        errors.append("performance tool did not record the requested case_id")
    comparisons = next((call for call in calls if call.get("tool") == "get_comparisons"), None)
    if comparisons and comparisons.get("summary", {}).get("cutoff") != req.get("as_of"):
        errors.append("comparison tool did not record the request cutoff")
    retrieval = trace.get("retrieval") or {}
    request_ids = set(map(str, retrieval.get("request_ids") or []))
    tool_ids = set(map(str, retrieval.get("tool_evidence_ids") or []))
    decision_ids = set(map(str, retrieval.get("decision_evidence_ids") or []))
    expected_decision_ids = {
        str(item.get("source_id")) for item in arrays["evidence_refs_json"]
        if isinstance(item, dict) and item.get("source_id") not in (None, "")
    }
    actual_tool_ids = {
        str(source_id) for call in calls if isinstance(call, dict)
        for source_id in (call.get("evidence_ids") or []) if source_id not in (None, "")
    }
    if str(req.get("case_id")) not in request_ids:
        errors.append("agent retrieval trace is missing the originating request ID")
    if tool_ids != actual_tool_ids:
        errors.append("agent retrieval evidence IDs do not match the recorded tool calls")
    if decision_ids != expected_decision_ids:
        errors.append("agent retrieval decision evidence IDs do not match output evidence_refs_json")
    missing_retrieval = expected_decision_ids - tool_ids - request_ids
    recorded_gaps = set(map(str, retrieval.get("unretrieved_decision_evidence_ids") or []))
    if recorded_gaps != missing_retrieval:
        errors.append("agent retrieval coverage gaps do not match output evidence references")
    if missing_retrieval:
        errors.append("output evidence source(s) not present in retrieved tool evidence: " + ", ".join(sorted(missing_retrieval)))
    decision = trace.get("decision") or {}
    expected_counts = {
        "allocation_count": len(arrays["allocations_json"]),
        "metric_count": len(arrays["decision_metrics_json"]),
        "comparison_count": len(arrays["comparisons_json"]),
        "creative_recommendation_count": len(arrays["creative_recommendations_json"]),
        "evidence_count": len(arrays["evidence_refs_json"]),
    }
    for field, expected in expected_counts.items():
        if decision.get(field) != expected:
            errors.append(f"agent trace {field} does not match output")
    if decision.get("case_id") != out.get("case_id"):
        errors.append("agent trace decision case_id does not match output")
    return errors


def evaluate(input_csv: Path, dataset: Path, output_csv: Path, traces_path: Path | None = None):
    input_csv, dataset, output_csv = Path(input_csv), Path(dataset), Path(output_csv)
    req_header, requests = load_csv(input_csv)
    out_header, outputs = load_csv(output_csv)
    global_errors = []
    if out_header != EXPECTED_COLUMNS:
        global_errors.append(f"header mismatch: expected {EXPECTED_COLUMNS}, received {out_header}")

    req_by_id = {row["case_id"]: row for row in requests}
    out_counts = Counter(row.get("case_id") for row in outputs)
    if len(req_by_id) != len(requests):
        global_errors.append("input request case_id values are not unique")
    if len(outputs) != len(requests):
        global_errors.append(f"row count mismatch: {len(outputs)} output rows for {len(requests)} requests")
    if set(out_counts) != set(req_by_id):
        missing = sorted(set(req_by_id) - set(out_counts))
        extra = sorted(set(out_counts) - set(req_by_id))
        global_errors.append(f"case ID coverage mismatch; missing={missing[:10]}, extra={extra[:10]}")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _attach_databases(conn, dataset)
    scopes_by_case = defaultdict(dict)
    if _table_exists(conn, "scopes", "case_scopes"):
        for row in conn.execute("SELECT * FROM scopes.case_scopes"):
            scopes_by_case[row["case_id"]][row["scope_id"]] = dict(row)
    source_index = _load_source_index(conn, req_by_id)
    source_index.update(_load_campaign_brief_index(dataset, requests))
    traces, trace_counts, trace_errors = _load_traces(traces_path)
    global_errors.extend(trace_errors)

    verdicts = []
    total_allocated = 0.0
    allocated_cases = no_allocation_cases = 0
    valid_evidence_refs = invalid_evidence_refs = 0
    trace_matched = 0

    for out in outputs:
        case_id = out.get("case_id")
        errors = []
        req = req_by_id.get(case_id)
        if req is None:
            errors.append("output case_id is not present in the scored request file")
        if out_counts[case_id] != 1:
            errors.append(f"case_id appears {out_counts[case_id]} times; expected exactly once")
        arrays = {column: parse_array(out, column, errors) for column in JSON_COLUMNS}
        allocations = arrays["allocations_json"]
        metrics = arrays["decision_metrics_json"]
        evidence = arrays["evidence_refs_json"]
        metric_by_pair = {}
        for metric in metrics:
            scope_id = (metric.get("scope") or {}).get("scope_id")
            ad_id = metric.get("ad_variant_id")
            if scope_id and ad_id:
                metric_by_pair[(scope_id, ad_id)] = metric

        allocated = 0.0
        scope_totals = defaultdict(float)
        ad_totals = defaultdict(float)
        cutoff = req.get("as_of") if req else "9999-12-31"
        for allocation in allocations:
            ad_id = allocation.get("ad_variant_id")
            scope_id = (allocation.get("scope") or {}).get("scope_id")
            try:
                amount = float(allocation.get("allocation_usd"))
            except (TypeError, ValueError):
                errors.append(f"allocation for {ad_id}/{scope_id} has a non-numeric amount")
                continue
            if not math.isfinite(amount) or amount <= 0:
                errors.append(f"allocation for {ad_id}/{scope_id} must be positive and finite")
                continue
            allocated += amount
            scope_totals[scope_id] += amount
            ad_totals[(scope_id, ad_id)] += amount
            scope = scopes_by_case.get(case_id, {}).get(scope_id)
            if scope is None:
                errors.append(f"allocation references unknown scope {scope_id}")
                continue
            if not bool(scope["eligible"]):
                errors.append(f"allocation uses ineligible scope {scope_id}")
            scope_cap_value = scope.get("max_spend_usd")
            if scope_cap_value is not None:
                scope_cap = float(scope_cap_value)
                if scope_totals[scope_id] > scope_cap + 0.011:
                    errors.append(f"shared scope cap exceeded for {scope_id}: {scope_totals[scope_id]:.2f}>{scope_cap:.2f}")
            if _table_exists(conn, "deliveries", "delivery_report"):
                delivered = conn.execute(
                    "SELECT 1 FROM deliveries.delivery_report WHERE scope_id=? AND ad_id=? AND delivery_date<=? LIMIT 1",
                    (scope_id, ad_id, cutoff),
                ).fetchone()
                if not delivered:
                    errors.append(f"allocation uses ad {ad_id} without a cutoff-visible delivery in scope {scope_id}")
            if _table_exists(conn, "limits", "ad_limits"):
                limit_rows = conn.execute(
                    """SELECT * FROM limits.ad_limits WHERE scope_id=? AND ad_id=?
                       AND effective_on<=? AND reported_on<=?
                       ORDER BY effective_on DESC,reported_on DESC,limit_id DESC""",
                    (scope_id, ad_id, cutoff, cutoff),
                ).fetchall()
                limit_row = next((dict(r) for r in limit_rows if "not approved" not in (r["reason"] or "").lower()), None)
                if limit_row:
                    if limit_row.get("remaining_capacity") == 0:
                        errors.append(f"allocation uses zero-capacity ad {ad_id} in {scope_id}")
                    cap = limit_row.get("max_spend_usd")
                    if cap is not None and ad_totals[(scope_id, ad_id)] > float(cap) + 0.011:
                        errors.append(f"ad-specific USD cap exceeded for {ad_id}/{scope_id}: {ad_totals[(scope_id, ad_id)]:.2f}>{float(cap):.2f}")
            metric = metric_by_pair.get((scope_id, ad_id))
            if req and req.get("secondary_metric"):
                if not metric:
                    errors.append(f"allocated candidate {ad_id}/{scope_id} has no decision metric for the requested secondary limit")
                else:
                    secondary = metric.get("secondary") or {}
                    if secondary.get("status") != "confirmed" or secondary.get("meets_limit") is not True:
                        errors.append(f"allocated candidate {ad_id}/{scope_id} does not have a confirmed passing secondary metric")

        if allocations:
            allocated_cases += 1
        else:
            no_allocation_cases += 1
        total_allocated += allocated
        if req:
            budget = float(req.get("budget_usd") or 0)
            if allocated > budget + 0.011:
                errors.append(f"total allocation exceeds request budget: {allocated:.2f}>{budget:.2f}")
            try:
                unallocated = float(out.get("unallocated_budget_usd"))
                if unallocated < -0.011:
                    errors.append("unallocated budget is negative")
                if abs((allocated + unallocated) - budget) > 0.02:
                    errors.append(f"budget does not reconcile: allocated {allocated:.2f} + unallocated {unallocated:.2f} != {budget:.2f}")
            except (TypeError, ValueError):
                errors.append("unallocated_budget_usd is not numeric")

        for ref in evidence:
            source_id = str(ref.get("source_id") or "")
            if not source_id or not ref.get("detail"):
                errors.append("evidence_refs_json contains an entry without source_id/detail")
                invalid_evidence_refs += 1
                continue
            source = source_index.get(source_id)
            if not source:
                errors.append(f"unknown evidence source: {source_id}")
                invalid_evidence_refs += 1
                continue
            valid_evidence_refs += 1
            if req:
                reported = source.get("reported_on") or source.get("delivery_date")
                if reported and reported > cutoff:
                    errors.append(f"evidence source {source_id} is dated after as_of ({reported}>{cutoff})")
                settled = source.get("settles_on")
                if settled and settled > cutoff and "pending" not in ref.get("detail", "").lower():
                    errors.append(f"evidence source {source_id} settles after as_of but is not described as pending")
                effective = source.get("effective_on")
                if effective and effective > cutoff:
                    errors.append(f"evidence source {source_id} is not effective by as_of")

        for comparison in arrays["comparisons_json"]:
            comparison_id = comparison.get("comparison_id")
            if comparison.get("status") == "analyzed" and comparison_id:
                if comparison_id not in source_index or source_index[comparison_id].get("kind") != "comparison":
                    errors.append(f"analyzed comparison references unknown comparison_id {comparison_id}")
                else:
                    comp_rows = conn.execute(
                        "SELECT arm_id,delivery_id,reported_on FROM tests.ab_tests WHERE comparison_id=?",
                        (comparison_id,),
                    ).fetchall() if _table_exists(conn, "tests", "ab_tests") else []
                    actual_arms = {r["arm_id"] for r in comp_rows if r["reported_on"] <= cutoff}
                    for arm in comparison.get("arms", []):
                        if arm not in actual_arms:
                            errors.append(f"comparison {comparison_id} references missing or future arm {arm}")

        for recommendation in arrays["creative_recommendations_json"]:
            source_id = recommendation.get("source_id")
            if source_id and source_id not in source_index:
                errors.append(f"creative recommendation references unknown source_id {source_id}")

        if not (out.get("rationale") or "").strip():
            errors.append("rationale is empty")

        if traces_path is not None:
            trace = traces.get(case_id)
            trace_issues = _validate_trace(trace, req or {}, out, arrays, trace_counts[case_id])
            errors.extend(trace_issues)
            if not trace_issues:
                trace_matched += 1

        verdicts.append({
            "case_id": case_id,
            "verdict": "PASS" if not errors else "FAIL",
            "allocated_usd": round(allocated, 2),
            "unallocated_usd": out.get("unallocated_budget_usd"),
            "allocation_count": len(allocations),
            "metric_count": len(metrics),
            "comparison_count": len(arrays["comparisons_json"]),
            "creative_recommendation_count": len(arrays["creative_recommendations_json"]),
            "evidence_count": len(evidence),
            "reason": ("Output, evidence provenance/cutoff, budget, eligibility, caps, secondary constraints, and agent trace checks passed." if not errors else "; ".join(dict.fromkeys(errors))),
            "steps": [
                "parsed five JSON-array fields",
                "checked request/output case coverage",
                "checked allocations against eligible scopes, delivered ads, budget, and caps",
                "checked requested secondary metric status and limit",
                "validated evidence source IDs and as_of cutoffs",
                "validated agent tool trace identity, required-tool success, and output linkage" if traces_path is not None else "agent trace validation not requested",
                "validated retrieval-to-decision evidence coverage" if traces_path is not None else "retrieval evidence coverage not requested",
            ],
        })

    conn.close()
    passed = sum(v["verdict"] == "PASS" for v in verdicts)
    failed = len(verdicts) - passed
    return {
        "request_count": len(requests), "output_count": len(outputs),
        "pass_count": passed, "fail_count": failed,
        "allocated_cases": allocated_cases, "zero_allocation_cases": no_allocation_cases,
        "total_allocated_usd": round(total_allocated, 2),
        "global_errors": global_errors,
        "evidence_check": {"valid_refs": valid_evidence_refs, "invalid_refs": invalid_evidence_refs},
        "trace_check": {"matched_cases": trace_matched, "trace_count": len(traces),
                        "duplicate_cases": sum(1 for count in trace_counts.values() if count != 1),
                        "retrieval_gap_count": sum(
                            len((trace.get("retrieval") or {}).get("unretrieved_decision_evidence_ids") or [])
                            for trace in traces.values()
                        ),
                        "requested": traces_path is not None},
        "verdicts": verdicts,
    }


def render_markdown(summary: dict) -> str:
    lines = [
        "# Evaluation report", "", "## Scope", "",
        "This evaluator checks output structure, source provenance and cutoff validity, campaign constraints, and the agent's recorded tool workflow. It is not a hidden-score estimate or a substitute for human review of every creative scene.", "",
        f"- Scored requests: **{summary['request_count']}**",
        f"- Output records: **{summary['output_count']}**",
        f"- Case verdicts: **{summary['pass_count']} PASS / {summary['fail_count']} FAIL**",
        f"- Cases with allocations: **{summary['allocated_cases']}**",
        f"- Cases with no allocation: **{summary['zero_allocation_cases']}**",
        f"- Total allocated across requests: **${summary['total_allocated_usd']:,.2f}**",
        f"- Valid/invalid evidence refs: **{summary['evidence_check']['valid_refs']} / {summary['evidence_check']['invalid_refs']}**",
        f"- Traces matched to cases: **{summary['trace_check']['matched_cases']} / {summary['request_count']}**" if summary["trace_check"]["requested"] else "- Agent trace validation: **not requested**",
        f"- Retrieval evidence gaps: **{summary['trace_check']['retrieval_gap_count']}**" if summary["trace_check"]["requested"] else "",
        f"- Global errors: **{len(summary['global_errors'])}**", "", "## Checks performed", "",
        "1. Exact output header, row count, and complete unique case-ID coverage.",
        "2. All five JSON fields parse as arrays of objects.",
        "3. Positive finite allocations reconcile to each request budget.",
        "4. Allocations use eligible scopes and ads delivered in that scope by the cutoff.",
        "5. Shared scope caps, ad-specific USD caps, and zero remaining capacity are respected.",
        "6. Every funded candidate has a confirmed passing requested secondary metric.",
        "7. Evidence source IDs exist in the supplied databases and are cutoff-valid; unsettled evidence must be described as pending.",
        "8. Completed comparison IDs and arms exist in the cutoff-visible A/B test records.",
        "9. Agent traces contain the required tools, match the request cutoff, and reconcile to the output row.",
        "10. One verdict is recorded for each scored request.", "", "## Global errors", "",
    ]
    lines.extend([f"- FAIL: {error}" for error in summary["global_errors"]] or ["- None."])
    lines += ["", "## Per-case verdicts", "", "| Case | Verdict | Allocations | Metrics | Comparisons | Evidence refs | Reason |", "|---|---:|---:|---:|---:|---:|---|"]
    for verdict in summary["verdicts"]:
        reason = verdict["reason"].replace("|", "\\|")
        lines.append(f"| {verdict['case_id']} | **{verdict['verdict']}** | {verdict['allocation_count']} (${verdict['allocated_usd']:.2f}) | {verdict['metric_count']} | {verdict['comparison_count']} | {verdict['evidence_count']} | {reason} |")
    lines += ["", "## Interpretation", "", "A PASS means the case passed the automated checks above. It does not establish that every recommendation is optimal, every visual detail was semantically understood, or that the hidden evaluator will award full credit. Review any FAIL verdict and the cited evidence before submission.", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--traces", type=Path, default=Path("traces/scored_cases.jsonl"))
    parser.add_argument("--report", type=Path, default=Path("evaluation/evaluation.md"))
    args = parser.parse_args()
    summary = evaluate(args.input, args.dataset, args.output, traces_path=args.traces)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(render_markdown(summary), encoding="utf-8", newline="\n")
    print(f"Evaluation: {summary['pass_count']}/{summary['request_count']} PASS; {summary['fail_count']} FAIL")
    print(f"Evidence refs: {summary['evidence_check']['valid_refs']} valid, {summary['evidence_check']['invalid_refs']} invalid")
    print(f"Agent traces: {summary['trace_check']['matched_cases']}/{summary['request_count']} matched")
    if summary["global_errors"]:
        for error in summary["global_errors"]:
            print("GLOBAL:", error)
    raise SystemExit(0 if summary["fail_count"] == 0 and not summary["global_errors"] else 1)


if __name__ == "__main__":
    main()
