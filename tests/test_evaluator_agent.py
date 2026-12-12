import csv
import json
import sqlite3
from pathlib import Path

from evaluation.evaluate import evaluate


def _write_db(path, ddl, rows=()):
    connection = sqlite3.connect(path)
    connection.execute(ddl)
    for row in rows:
        placeholders = ",".join("?" for _ in row)
        table = ddl.split("CREATE TABLE ")[1].split(" ")[0]
        connection.execute(f"INSERT INTO {table} VALUES ({placeholders})", row)
    connection.commit()
    connection.close()


def _fixture(tmp_path, evidence_id="scope_1", trace=True):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    brief_dir = dataset / "campaign_briefs"
    brief_dir.mkdir()
    (brief_dir / "campaign_1.md").write_text("Campaign brief for campaign_1", encoding="utf-8")
    _write_db(dataset / "case_scopes.sqlite", "CREATE TABLE case_scopes (scope_id TEXT, case_id TEXT, eligible INTEGER, max_spend_usd REAL)", [("scope_1", "case_1", 1, 50.0)])
    _write_db(dataset / "ad_limits.sqlite", "CREATE TABLE ad_limits (limit_id TEXT, scope_id TEXT, ad_id TEXT, max_spend_usd REAL, remaining_capacity INTEGER, effective_on TEXT, reported_on TEXT, reason TEXT)")
    _write_db(dataset / "delivery_report.sqlite", "CREATE TABLE delivery_report (delivery_id TEXT, scope_id TEXT, delivery_date TEXT, ad_id TEXT)", [("delivery_1", "scope_1", "2026-12-01", "ad_1")])
    _write_db(dataset / "outcome_reports.sqlite", "CREATE TABLE outcome_reports (report_id TEXT, delivery_id TEXT, reported_on TEXT, settles_on TEXT)")
    _write_db(dataset / "secondary_reports.sqlite", "CREATE TABLE secondary_reports (report_id TEXT, delivery_id TEXT, reported_on TEXT, settles_on TEXT)")
    _write_db(dataset / "ads.sqlite", "CREATE TABLE ads (ad_id TEXT)", [("ad_1",)])
    _write_db(dataset / "ab_tests.sqlite", "CREATE TABLE ab_tests (comparison_id TEXT, reported_on TEXT)")
    _write_db(dataset / "video_segment_metrics.sqlite", "CREATE TABLE video_segment_metrics (segment_report_id TEXT, reported_on TEXT)")

    input_csv = tmp_path / "requests.csv"
    with input_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["case_id", "campaign_id", "as_of", "budget_usd", "secondary_metric", "question"])
        writer.writeheader()
        writer.writerow({"case_id": "case_1", "campaign_id": "campaign_1", "as_of": "2026-12-05", "budget_usd": "10", "secondary_metric": "", "question": "Where should the remaining budget go?"})

    output_csv = tmp_path / "output.csv"
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"])
        writer.writeheader()
        writer.writerow({"case_id": "case_1", "allocations_json": "[]", "unallocated_budget_usd": "10.00", "decision_metrics_json": "[]", "creative_recommendations_json": "[]", "comparisons_json": "[]", "evidence_refs_json": json.dumps([{"source_id": evidence_id, "detail": "Eligible scope reviewed."}]), "rationale": "No confirmed evidence supports a new allocation."})

    trace_path = tmp_path / "traces.jsonl"
    if trace:
        trace = {"case_id": "case_1", "campaign_id": "campaign_1", "as_of": "2026-12-05", "planner": {"mode": "deterministic_tool_router"}, "tool_calls": [
            {"tool": "get_campaign_brief", "ok": True, "summary": {"found": True, "campaign_id": "campaign_1"}, "evidence_ids": ["campaign_1"]},
            {"tool": "query_performance", "ok": True, "summary": {"case_id": "case_1", "cutoff": "2026-12-05"}, "evidence_ids": ["scope_1"]},
            {"tool": "get_comparisons", "ok": True, "summary": {"cutoff": "2026-12-05"}, "evidence_ids": []},
        ], "retrieval": {"request_ids": ["case_1"], "tool_evidence_ids": ["campaign_1", "scope_1"], "decision_evidence_ids": ["scope_1"], "unretrieved_decision_evidence_ids": []}, "decision": {"case_id": "case_1", "allocation_count": 0, "metric_count": 0, "comparison_count": 0, "creative_recommendation_count": 0, "evidence_count": 1}}
        trace_path.write_text(json.dumps(trace) + "\n", encoding="utf-8")
    return input_csv, dataset, output_csv, trace_path


def test_evaluator_accepts_valid_evidence_and_trace(tmp_path):
    input_csv, dataset, output_csv, trace_path = _fixture(tmp_path)
    summary = evaluate(input_csv, dataset, output_csv, traces_path=trace_path)
    assert summary["fail_count"] == 0
    assert summary["trace_check"]["matched_cases"] == 1
    assert summary["evidence_check"]["valid_refs"] == 1


def test_evaluator_accepts_campaign_brief_evidence_source(tmp_path):
    input_csv, dataset, output_csv, trace_path = _fixture(tmp_path, evidence_id="campaign_1")
    trace = json.loads(trace_path.read_text(encoding="utf-8").strip())
    trace["retrieval"]["decision_evidence_ids"] = ["campaign_1"]
    trace_path.write_text(json.dumps(trace) + "\n", encoding="utf-8")
    summary = evaluate(input_csv, dataset, output_csv, traces_path=trace_path)
    assert summary["fail_count"] == 0
    assert summary["evidence_check"]["valid_refs"] == 1


def test_evaluator_rejects_unknown_evidence_source(tmp_path):
    input_csv, dataset, output_csv, trace_path = _fixture(tmp_path, evidence_id="not_a_real_source")
    summary = evaluate(input_csv, dataset, output_csv, traces_path=trace_path)
    assert summary["fail_count"] == 1
    assert "unknown evidence source" in summary["verdicts"][0]["reason"]


def test_evaluator_rejects_missing_agent_trace(tmp_path):
    input_csv, dataset, output_csv, trace_path = _fixture(tmp_path, trace=False)
    summary = evaluate(input_csv, dataset, output_csv, traces_path=trace_path)
    assert summary["fail_count"] == 1
    assert "missing agent trace" in summary["verdicts"][0]["reason"]


def test_evaluator_treats_null_scope_cap_as_unset_for_signed_ad_booking(tmp_path):
    input_csv, dataset, output_csv, trace_path = _fixture(tmp_path)
    connection = sqlite3.connect(dataset / "case_scopes.sqlite")
    connection.execute("UPDATE case_scopes SET max_spend_usd=NULL WHERE scope_id='scope_1'")
    connection.commit()
    connection.close()
    connection = sqlite3.connect(dataset / "ad_limits.sqlite")
    connection.execute(
        "INSERT INTO ad_limits VALUES (?,?,?,?,?,?,?,?)",
        ("limit_1", "scope_1", "ad_1", 10.0, None, "2026-12-01", "2026-12-01", "Signed indivisible booking for one market and ad. No partial placement."),
    )
    connection.commit()
    connection.close()
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"])
        writer.writeheader()
        writer.writerow({"case_id": "case_1", "allocations_json": json.dumps([{"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 10}]), "unallocated_budget_usd": "0.00", "decision_metrics_json": "[]", "creative_recommendations_json": "[]", "comparisons_json": "[]", "evidence_refs_json": json.dumps([{"source_id": "scope_1", "detail": "Scope reviewed."}, {"source_id": "limit_1", "detail": "Signed indivisible booking."}, {"source_id": "delivery_1", "detail": "Historical delivery."}]), "rationale": "Reserve the signed indivisible booking."})
    trace = json.loads(trace_path.read_text(encoding="utf-8").strip())
    trace["decision"]["allocation_count"] = 1
    trace["decision"]["evidence_count"] = 3
    trace["tool_calls"][1]["evidence_ids"] = ["scope_1", "limit_1", "delivery_1"]
    trace["retrieval"] = {
        "request_ids": ["case_1"],
        "tool_evidence_ids": ["campaign_1", "delivery_1", "limit_1", "scope_1"],
        "decision_evidence_ids": ["delivery_1", "limit_1", "scope_1"],
        "unretrieved_decision_evidence_ids": [],
    }
    trace_path.write_text(json.dumps(trace) + "\n", encoding="utf-8")
    summary = evaluate(input_csv, dataset, output_csv, traces_path=trace_path)
    assert summary["fail_count"] == 0


def test_evaluator_rejects_output_evidence_missing_from_agent_retrieval_trace(tmp_path):
    input_csv, dataset, output_csv, trace_path = _fixture(tmp_path)
    trace = json.loads(trace_path.read_text(encoding="utf-8").strip())
    trace["retrieval"] = {
        "request_ids": ["case_1"],
        "tool_evidence_ids": ["campaign_1"],
        "decision_evidence_ids": ["scope_1"],
        "unretrieved_decision_evidence_ids": ["scope_1"],
    }
    trace_path.write_text(json.dumps(trace) + "\n", encoding="utf-8")
    summary = evaluate(input_csv, dataset, output_csv, traces_path=trace_path)
    assert summary["fail_count"] == 1
    assert "not present in retrieved tool evidence" in summary["verdicts"][0]["reason"]
