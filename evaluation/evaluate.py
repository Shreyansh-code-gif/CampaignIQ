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
    return value


def evaluate(input_csv: Path, dataset: Path, output_csv: Path):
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
    conn.execute("ATTACH DATABASE ? AS scopes", (str((dataset / "case_scopes.sqlite").resolve()),))
    conn.execute("ATTACH DATABASE ? AS limits", (str((dataset / "ad_limits.sqlite").resolve()),))
    scopes_by_case = defaultdict(dict)
    for row in conn.execute("SELECT * FROM scopes.case_scopes"):
        scopes_by_case[row["case_id"]][row["scope_id"]] = dict(row)

    verdicts = []
    total_allocated = 0.0
    allocated_cases = 0
    no_allocation_cases = 0
    for out in outputs:
        case_id = out.get("case_id")
        errors = []
        if case_id not in req_by_id:
            errors.append("output case_id is not present in the scored request file")
            req = None
        else:
            req = req_by_id[case_id]
        if out_counts[case_id] != 1:
            errors.append(f"case_id appears {out_counts[case_id]} times; expected exactly once")

        arrays = {column: parse_array(out, column, errors) for column in JSON_COLUMNS}
        allocations = arrays["allocations_json"]
        metrics = arrays["decision_metrics_json"]
        evidence = arrays["evidence_refs_json"]
        metric_by_pair = {}
        for metric in metrics:
            if not isinstance(metric, dict):
                errors.append("decision_metrics_json contains a non-object entry")
                continue
            scope_id = (metric.get("scope") or {}).get("scope_id")
            ad_id = metric.get("ad_variant_id")
            if scope_id and ad_id:
                metric_by_pair[(scope_id, ad_id)] = metric

        allocated = 0.0
        scope_totals = defaultdict(float)
        for allocation in allocations:
            if not isinstance(allocation, dict):
                errors.append("allocation entry is not an object")
                continue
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
            scope = scopes_by_case.get(case_id, {}).get(scope_id)
            if scope is None:
                errors.append(f"allocation references unknown scope {scope_id}")
                continue
            if not bool(scope["eligible"]):
                errors.append(f"allocation uses ineligible scope {scope_id}")
            scope_cap = float(scope["max_spend_usd"] or 0)
            if scope_cap > 0 and scope_totals[scope_id] > scope_cap + 0.011:
                errors.append(f"shared scope cap exceeded for {scope_id}: {scope_totals[scope_id]:.2f}>{scope_cap:.2f}")

            limit_rows = conn.execute(
                """SELECT * FROM limits.ad_limits
                   WHERE scope_id=? AND ad_id=? AND effective_on<=? AND reported_on<=?
                   ORDER BY effective_on DESC, reported_on DESC, limit_id DESC""",
                (scope_id, ad_id, req["as_of"] if req else "9999-12-31", req["as_of"] if req else "9999-12-31"),
            ).fetchall()
            limit_row = next((dict(r) for r in limit_rows if "not approved" not in (r["reason"] or "").lower()), None)
            if limit_row:
                if limit_row.get("remaining_capacity") == 0:
                    errors.append(f"allocation uses zero-capacity ad {ad_id} in {scope_id}")
                cap = limit_row.get("max_spend_usd")
                if cap is not None and amount > float(cap) + 0.011:
                    errors.append(f"ad-specific USD cap exceeded for {ad_id}/{scope_id}: {amount:.2f}>{float(cap):.2f}")

            metric = metric_by_pair.get((scope_id, ad_id))
            if req and req.get("secondary_metric") and metric:
                secondary = metric.get("secondary") or {}
                if secondary.get("meets_limit") is False:
                    errors.append(f"allocated candidate {ad_id}/{scope_id} breaches secondary limit")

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
            if not isinstance(ref, dict) or not ref.get("source_id") or not ref.get("detail"):
                errors.append("evidence_refs_json contains an entry without source_id/detail")
                break
        if not out.get("rationale", "").strip():
            errors.append("rationale is empty")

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
            "reason": ("Output structure, case coverage, budget reconciliation, eligible scopes, shared/ad caps, and selected secondary constraints passed." if not errors else "; ".join(errors)),
            "steps": [
                "parsed five JSON-array fields",
                "checked request/output case coverage",
                "checked allocations against budget and scope/ad constraints",
                "checked evidence and rationale presence",
            ],
        })

    conn.close()
    passed = sum(v["verdict"] == "PASS" for v in verdicts)
    failed = len(verdicts) - passed
    summary = {
        "request_count": len(requests), "output_count": len(outputs),
        "pass_count": passed, "fail_count": failed,
        "allocated_cases": allocated_cases, "zero_allocation_cases": no_allocation_cases,
        "total_allocated_usd": round(total_allocated, 2),
        "global_errors": global_errors,
        "verdicts": verdicts,
    }
    return summary


def render_markdown(summary: dict) -> str:
    lines = [
        "# Evaluation report",
        "",
        "## Scope",
        "",
        "This is an automated integrity and allocation-policy audit. It is not a hidden-score estimate, statistical significance review, or human judgement of every campaign narrative.",
        "",
        f"- Scored requests: **{summary['request_count']}**",
        f"- Output records: **{summary['output_count']}**",
        f"- Case verdicts: **{summary['pass_count']} PASS / {summary['fail_count']} FAIL**",
        f"- Cases with allocations: **{summary['allocated_cases']}**",
        f"- Cases with no allocation: **{summary['zero_allocation_cases']}**",
        f"- Total allocated across requests: **${summary['total_allocated_usd']:,.2f}**",
        f"- Global errors: **{len(summary['global_errors'])}**",
        "",
        "## Checks performed",
        "",
        "1. Exact output header and one output row per scored request.",
        "2. Unique and complete case-ID coverage.",
        "3. All five JSON fields parse as arrays.",
        "4. Positive, finite allocation amounts.",
        "5. Allocations do not exceed request budgets; allocated plus unallocated reconciles.",
        "6. Allocations reference eligible scopes and respect shared scope caps.",
        "7. Allocations respect the latest cutoff-visible ad-specific USD cap and zero remaining capacity.",
        "8. Selected candidates do not show a recorded secondary-limit breach.",
        "9. Evidence entries and rationales are present.",
        "",
        "## Global errors",
        "",
    ]
    if summary["global_errors"]:
        lines.extend(f"- FAIL: {item}" for item in summary["global_errors"])
    else:
        lines.append("- None.")
    lines += ["", "## Per-case verdicts", "", "| Case | Verdict | Allocations | Metrics | Comparisons | Evidence refs | Reason |", "|---|---:|---:|---:|---:|---:|---|"]
    for v in summary["verdicts"]:
        reason = v["reason"].replace("|", "\\|")
        lines.append(f"| {v['case_id']} | **{v['verdict']}** | {v['allocation_count']} (${v['allocated_usd']:.2f}) | {v['metric_count']} | {v['comparison_count']} | {v['evidence_count']} | {reason} |")
    lines += ["", "## Interpretation", "", "A PASS means the case passed the automated checks above. It does not establish that every recommendation is optimal or that the hidden evaluator will award full credit. Any unmodeled campaign-specific rule may require additional review.", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, default=Path("evaluation/evaluation.md"))
    args = parser.parse_args()
    summary = evaluate(args.input, args.dataset, args.output)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(render_markdown(summary), encoding="utf-8", newline="\n")
    print(f"Evaluation: {summary['pass_count']}/{summary['request_count']} PASS; {summary['fail_count']} FAIL")
    if summary["global_errors"]:
        for error in summary["global_errors"]:
            print("GLOBAL:", error)
    raise SystemExit(0 if summary["fail_count"] == 0 and not summary["global_errors"] else 1)


if __name__ == "__main__":
    main()
