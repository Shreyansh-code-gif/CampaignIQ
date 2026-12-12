from __future__ import annotations

import argparse
import csv
import json
from inspect import Parameter, signature
from pathlib import Path

from .engine import OUTPUT_COLUMNS, EvidenceStore, process_case
from .tools import CampaignTools


CREATIVE_INTENT = (
    "creative", "copy", "image", "video", "clip", "opening", "shot", "artwork",
    "asset", "visual", "visible", "frame", "headline", "cta", "screen", "address",
    "keep visible", "production rule", "storefront",
)


def plan_tool_calls(request: dict) -> list[str]:
    """Plan only the tools needed to ground this request; no model/API calls."""
    question = (request.get("question") or "").lower()
    tools = ["get_campaign_brief", "query_performance", "get_comparisons"]
    if any(term in question for term in CREATIVE_INTENT):
        tools.append("inspect_creative")
    return tools


def _normalise_request(request):
    result = dict(request)
    for field in ("budget_usd", "secondary_limit_pct", "outcome_value_usd", "incentive_cost_usd"):
        if result.get(field) not in (None, ""):
            result[field] = float(result[field])
        elif field == "budget_usd":
            result[field] = 0.0
        else:
            result[field] = None
    return result


class ToolExecutionError(RuntimeError):
    """Raised when a required evidence tool cannot complete successfully."""


def _trace_call(name, result):
    return {
        "tool": name,
        "ok": bool(result.get("ok")),
        "summary": result.get("summary", {}),
        "evidence_ids": result.get("evidence_ids", []),
        **({"error": result["error"]} if result.get("error") else {}),
    }


class CampaignAgent:
    """Single orchestrator that coordinates data tools and the deterministic decision engine."""

    def __init__(self, dataset, tools_factory=CampaignTools, decision_fn=process_case):
        self.dataset = Path(dataset)
        self.tools_factory = tools_factory
        self.decision_fn = decision_fn

    def run_case(self, store, request, tools=None):
        request = _normalise_request(request)
        tools = tools or self.tools_factory(store, self.dataset)
        plan = plan_tool_calls(request)
        context = {}
        calls = []
        for name in plan:
            method = getattr(tools, name)
            result = method(request, context) if name in {"get_comparisons", "inspect_creative"} else method(request)
            context[name] = result
            calls.append(_trace_call(name, result))
            if result.get("ok") is not True:
                detail = result.get("error") or "tool returned ok=false"
                raise ToolExecutionError(f"{name} failed for {request['case_id']}: {detail}")
        decision_parameters = signature(self.decision_fn).parameters.values()
        accepts_context = any(
            parameter.name == "evidence_context" or parameter.kind is Parameter.VAR_KEYWORD
            for parameter in decision_parameters
        )
        decision = (
            self.decision_fn(store, request, evidence_context=context)
            if accepts_context else self.decision_fn(store, request)
        )
        tool_evidence_ids = sorted({
            str(source_id)
            for call in calls
            for source_id in call.get("evidence_ids", [])
            if source_id not in (None, "")
        })
        decision_evidence_ids = sorted({
            str(item.get("source_id"))
            for item in json.loads(decision["evidence_refs_json"])
            if isinstance(item, dict) and item.get("source_id") not in (None, "")
        })
        available_ids = set(tool_evidence_ids) | {str(request["case_id"])}
        retrieval_gaps = sorted(set(decision_evidence_ids) - available_ids)
        trace = {
            "case_id": request["case_id"],
            "campaign_id": request["campaign_id"],
            "as_of": request["as_of"],
            "planner": {"mode": "deterministic_tool_router", "planned_tools": plan},
            "tool_calls": calls,
            "retrieval": {
                "request_ids": [str(request["case_id"])],
                "tool_evidence_ids": tool_evidence_ids,
                "decision_evidence_ids": decision_evidence_ids,
                "unretrieved_decision_evidence_ids": retrieval_gaps,
            },
            "decision": {
                "allocation_count": len(json.loads(decision["allocations_json"])),
                "metric_count": len(json.loads(decision["decision_metrics_json"])),
                "comparison_count": len(json.loads(decision["comparisons_json"])),
                "creative_recommendation_count": len(json.loads(decision["creative_recommendations_json"])),
                "evidence_count": len(json.loads(decision["evidence_refs_json"])),
                "unallocated_budget_usd": decision["unallocated_budget_usd"],
                "case_id": decision["case_id"],
            },
        }
        return decision, trace

    def run(self, input_csv, dataset, output_csv, trace_path):
        store = EvidenceStore(dataset)
        tools = self.tools_factory(store, dataset)
        try:
            with Path(input_csv).open("r", encoding="utf-8-sig", newline="") as handle:
                requests = list(csv.DictReader(handle))
            output_path, trace_file = Path(output_csv), Path(trace_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            trace_file.parent.mkdir(parents=True, exist_ok=True)
            count = 0
            with output_path.open("w", encoding="utf-8", newline="") as out_handle, trace_file.open("w", encoding="utf-8", newline="\n") as trace_handle:
                writer = csv.DictWriter(out_handle, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
                writer.writeheader()
                for raw_request in requests:
                    row, trace = self.run_case(store, raw_request, tools=tools)
                    writer.writerow(row)
                    trace_handle.write(json.dumps(trace, ensure_ascii=False, separators=(",", ":")) + "\n")
                    count += 1
            return count
        finally:
            store.close()


def main():
    parser = argparse.ArgumentParser(description="CampaignIQ tool-using campaign decision agent")
    parser.add_argument("--input", default="dataset/marketing_requests.csv")
    parser.add_argument("--dataset", default="dataset")
    parser.add_argument("--output", default="output.csv")
    parser.add_argument("--trace", default="traces/scored_cases.jsonl")
    args = parser.parse_args()
    count = CampaignAgent(args.dataset).run(args.input, args.dataset, args.output, args.trace)
    print(f"CampaignIQ agent generated {args.output}: {count} cases; traces: {args.trace}")


if __name__ == "__main__":
    main()
