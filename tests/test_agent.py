from pathlib import Path

from orchestrator.agent import CampaignAgent, plan_tool_calls


def test_agent_plans_brief_performance_and_comparison_tools_for_every_case():
    plan = plan_tool_calls({"question": "Which placement should receive the remaining budget?"})
    assert plan == ["get_campaign_brief", "query_performance", "get_comparisons"]


def test_agent_adds_creative_inspection_when_request_depends_on_creative():
    plan = plan_tool_calls({"question": "Inspect the actual video opening and copy before recommending an edit."})
    assert plan[-1] == "inspect_creative"


def test_agent_runs_tools_and_records_a_trace(tmp_path):
    calls = []

    class FakeTools:
        def __init__(self, store, dataset):
            self.store = store
            self.dataset = dataset

        def get_campaign_brief(self, request):
            calls.append("get_campaign_brief")
            return {"ok": True, "summary": {"found": True}, "evidence_ids": [request["campaign_id"]]}

        def query_performance(self, request):
            calls.append("query_performance")
            return {"ok": True, "summary": {"deliveries": 1}, "evidence_ids": ["delivery_1"]}

        def get_comparisons(self, request, context):
            calls.append("get_comparisons")
            assert "query_performance" in context
            return {"ok": True, "summary": {"comparisons": 0}, "evidence_ids": []}

        def inspect_creative(self, request, context):
            calls.append("inspect_creative")
            return {"ok": True, "summary": {"assets": 1}, "evidence_ids": ["ad_1"]}

    def decision_fn(store, request):
        return {
            "case_id": request["case_id"],
            "allocations_json": "[]",
            "unallocated_budget_usd": "10.00",
            "decision_metrics_json": "[]",
            "creative_recommendations_json": "[]",
            "comparisons_json": "[]",
            "evidence_refs_json": "[]",
            "rationale": "No confirmed evidence supports an allocation.",
        }

    agent = CampaignAgent(tmp_path, tools_factory=FakeTools, decision_fn=decision_fn)
    request = {
        "case_id": "case_1", "campaign_id": "campaign_1",
        "question": "Inspect the creative video and propose an opening test.",
        "as_of": "2026-12-13", "success_event": "purchase",
        "budget_usd": 10,
    }
    row, trace = agent.run_case(object(), request)

    assert row["case_id"] == "case_1"
    assert calls == ["get_campaign_brief", "query_performance", "get_comparisons", "inspect_creative"]
    assert [call["tool"] for call in trace["tool_calls"]] == calls
    assert trace["tool_calls"][0]["evidence_ids"] == ["campaign_1"]
    assert trace["decision"]["case_id"] == "case_1"


def test_agent_rejects_failed_required_tool_before_running_decision(tmp_path):
    import pytest

    decision_calls = []

    class FailedBriefTools:
        def __init__(self, store, dataset):
            pass

        def get_campaign_brief(self, request):
            return {"ok": False, "summary": {"found": False}, "evidence_ids": [], "error": "brief missing"}

    agent = CampaignAgent(
        tmp_path,
        tools_factory=FailedBriefTools,
        decision_fn=lambda store, request: decision_calls.append(request),
    )
    request = {
        "case_id": "case_1", "campaign_id": "campaign_1", "question": "Where should budget go?",
        "as_of": "2026-12-05", "success_event": "purchase", "budget_usd": 10,
    }

    with pytest.raises(RuntimeError, match="get_campaign_brief.*case_1"):
        agent.run_case(object(), request)
    assert decision_calls == []


def test_agent_trace_links_decision_evidence_to_retrieved_tool_evidence(tmp_path):
    class EvidenceTools:
        def __init__(self, store, dataset):
            pass

        def get_campaign_brief(self, request):
            return {"ok": True, "summary": {"found": True}, "evidence_ids": [request["campaign_id"]]}

        def query_performance(self, request):
            return {"ok": True, "summary": {"case_id": request["case_id"], "cutoff": request["as_of"]}, "evidence_ids": ["scope_1"]}

        def get_comparisons(self, request, context):
            return {"ok": True, "summary": {"cutoff": request["as_of"]}, "evidence_ids": []}

    decision = {
        "case_id": "case_1", "allocations_json": "[]", "unallocated_budget_usd": "10.00",
        "decision_metrics_json": "[]", "creative_recommendations_json": "[]", "comparisons_json": "[]",
        "evidence_refs_json": '[{"source_id":"scope_1","detail":"Eligible scope."}]',
        "rationale": "No confirmed evidence supports an allocation.",
    }
    agent = CampaignAgent(tmp_path, tools_factory=EvidenceTools, decision_fn=lambda store, request: decision)
    request = {
        "case_id": "case_1", "campaign_id": "campaign_1", "question": "Where should budget go?",
        "as_of": "2026-12-05", "success_event": "purchase", "budget_usd": 10,
    }

    _, trace = agent.run_case(object(), request)
    assert trace["retrieval"]["request_ids"] == ["case_1"]
    assert trace["retrieval"]["tool_evidence_ids"] == ["campaign_1", "scope_1"]
    assert trace["retrieval"]["decision_evidence_ids"] == ["scope_1"]
    assert trace["retrieval"]["unretrieved_decision_evidence_ids"] == []


def test_performance_tool_returns_cutoff_visible_video_segment_evidence(tmp_path):
    from orchestrator.tools import CampaignTools

    class FakeStore:
        def rows(self, sql, params=()):
            if "FROM scopesdb.case_scopes" in sql and "JOIN" not in sql:
                return [{"scope_id": "scope_1"}]
            if "FROM deliverydb.delivery_report" in sql:
                return [{"delivery_id": "delivery_1", "scope_id": "scope_1", "ad_id": "ad_1"}]
            if "FROM outcomesdb.outcome_reports" in sql:
                return [{"report_id": "outcome_1"}]
            if "FROM secondarydb.secondary_reports" in sql:
                return [{"report_id": "secondary_1"}]
            if "FROM limitsdb.ad_limits" in sql:
                return [{"limit_id": "limit_1"}]
            if "FROM segmentsdb.video_segment_metrics" in sql:
                assert params == ("delivery_1", "2026-12-05")
                return [{"segment_report_id": "segment_1", "delivery_id": "delivery_1"}]
            return []

    tools = CampaignTools(FakeStore(), tmp_path)
    result = tools.query_performance({
        "case_id": "case_1", "as_of": "2026-12-05", "success_event": "purchase",
        "secondary_metric": "return_rate",
    })
    assert result["summary"]["case_id"] == "case_1"
    assert result["summary"]["video_segment_report_count"] == 1
    assert result["data"]["video_segment_reports"][0]["segment_report_id"] == "segment_1"
    assert "segment_1" in result["evidence_ids"]
