from engine import allocate_budget, select_primary_outcome, metric_status, primary_metric


def test_allocate_multiple_ads_with_shared_scope_cap_and_ad_caps():
    candidates = [
        {"ad_variant_id": "ad_a", "scope_id": "s1", "score": 4.5, "ad_cap": 25, "scope_cap": 105, "eligible": True},
        {"ad_variant_id": "ad_b", "scope_id": "s1", "score": 7.1, "ad_cap": None, "scope_cap": 105, "eligible": True},
        {"ad_variant_id": "ad_c", "scope_id": "s2", "score": 4.8, "ad_cap": None, "scope_cap": 87, "eligible": True},
    ]
    rows, unallocated = allocate_budget(candidates, 162, objective="cost_per_outcome")
    assert [(r["ad_variant_id"], r["scope"]["scope_id"], r["allocation_usd"]) for r in rows] == [
        ("ad_a", "s1", 25.0), ("ad_c", "s2", 87.0), ("ad_b", "s1", 50.0)
    ]
    assert unallocated == 0.0


def test_allocate_scope_cap_is_shared_between_ads():
    candidates = [
        {"ad_variant_id": "ad_a", "scope_id": "s1", "score": 1, "ad_cap": 30, "scope_cap": 75, "eligible": True},
        {"ad_variant_id": "ad_b", "scope_id": "s1", "score": 2, "ad_cap": None, "scope_cap": 75, "eligible": True},
    ]
    rows, unallocated = allocate_budget(candidates, 200, objective="cost_per_outcome")
    assert [r["allocation_usd"] for r in rows] == [30.0, 45.0]
    assert unallocated == 125.0


def test_remaining_capacity_is_not_a_usd_cap():
    from engine import dollar_cap_from_limit
    assert dollar_cap_from_limit({"max_spend_usd": 55, "remaining_capacity": 12}) == 55.0


def test_primary_outcome_filters_cutoff_stage_event_and_dashboard():
    reports = [
        {"report_id": "old", "stage": "outcome", "event": "purchase", "count": 10, "reported_on": "2026-06-01", "settles_on": None, "measurement_definition": "snapshot"},
        {"report_id": "signed", "stage": "outcome", "event": "purchase", "count": 8, "reported_on": "2026-06-02", "settles_on": None, "measurement_definition": "Signed reconciliation replacing snapshot"},
        {"report_id": "future", "stage": "outcome", "event": "purchase", "count": 100, "reported_on": "2026-06-06", "settles_on": None, "measurement_definition": "final"},
        {"report_id": "dashboard", "stage": "outcome", "event": "purchase", "count": 200, "reported_on": "2026-06-02", "settles_on": None, "measurement_definition": "Operational dashboard export"},
        {"report_id": "wrong", "stage": "funnel", "event": "purchase", "count": 300, "reported_on": "2026-06-02", "settles_on": None, "measurement_definition": "final"},
    ]
    assert select_primary_outcome(reports, "2026-06-05", "purchase")["report_id"] == "signed"


def test_secondary_metric_keeps_measured_zero_and_pending_distinct():
    confirmed = metric_status({"numerator": 0, "denominator": 20, "reported_on": "2026-06-01", "settles_on": "2026-06-02"}, "2026-06-05", "<=", 6)
    pending = metric_status({"numerator": None, "denominator": 20, "reported_on": "2026-06-01", "settles_on": "2026-06-06"}, "2026-06-05", "<=", 6)
    assert confirmed["value"] == 0.0 and confirmed["status"] == "confirmed" and confirmed["meets_limit"] is True
    assert pending["value"] is None and pending["status"] == "pending" and pending["meets_limit"] is None


def test_primary_metric_uses_expected_schema_for_cost():
    result = primary_metric("cost_per_outcome", spend=72, outcomes=8, request={})
    assert result == {"name": "cost_per_outcome", "value": 9.0, "unit": "USD", "status": "confirmed"}


def test_primary_metric_net_value_subtracts_media_and_incentive_cost():
    result = primary_metric("net_value", spend=58, outcomes=19, request={"outcome_value_usd": 26, "incentive_cost_usd": 0})
    assert result == {"name": "net_value", "value": 436.0, "unit": "USD", "status": "confirmed"}


def test_primary_metric_max_confirmed_outcomes_uses_count():
    result = primary_metric("max_confirmed_outcomes", spend=64, outcomes=17, request={})
    assert result == {"name": "max_confirmed_outcomes", "value": 17, "unit": "count", "status": "confirmed"}


def test_varied_description_extracts_only_the_change_clause():
    from engine import _varied_description
    raw = ('This is the Starbucks control. The caption opens with a line. Arm B contains the change. '
           'The attachment changed from video to text only. The control ran in Boston.')
    assert _varied_description(raw) == "video attached versus text only"


def test_time_formatter_uses_zero_padded_mm_ss():
    from engine import _format_time
    assert _format_time(3000) == "00:03"
    assert _format_time(7800) == "00:07.8"


def test_per_arm_price_parser_accepts_hyphenated_minimum_phrase():
    import re
    from engine import parse_per_arm_cost
    assert parse_per_arm_cost("The test has a $25-per-arm minimum.") == 25.0


def test_exclusive_full_budget_alternative_funds_only_one_option():
    candidates = [
        {"ad_variant_id": "a", "scope_id": "s1", "score": 20, "ad_cap": 100, "scope_cap": 100, "eligible": True, "exclusive": True},
        {"ad_variant_id": "b", "scope_id": "s1", "score": 10, "ad_cap": 100, "scope_cap": 100, "eligible": True, "exclusive": True},
    ]
    rows, unallocated = allocate_budget(candidates, 150, objective="net_value")
    assert len(rows) == 1
    assert rows[0]["ad_variant_id"] == "a"
    assert unallocated == 50.0


def test_signed_contribution_is_read_from_current_ad_limit_reason():
    from engine import signed_contribution_from_limit
    row = {"reason": "Signed account finance terms. Contribution is $9.20 per qualifying order, before incentive."}
    assert signed_contribution_from_limit(row) == 9.2


def test_projected_full_budget_net_value_uses_floor_and_offer_credit():
    from engine import projected_full_budget_net_value
    result = projected_full_budget_net_value(reservation=135, historical_spend=1024.2,
                                              historical_outcomes=100, contribution=9.2, incentive=0.55)
    assert result["projected_outcomes"] == 13
    assert result["net_value"] == round(13 * (9.2 - 0.55) - 135, 2)


def test_per_ad_contribution_uses_explicit_ad_mapping_not_nearest_price():
    from engine import _extract_unit_value
    request = {"question": "Signed terms are $22 per qualifying unit for ad_09 and $25 for ad_11."}
    assert _extract_unit_value(request, "ad_09") == 22.0
    assert _extract_unit_value(request, "ad_11") == 25.0


def test_missing_delivery_outcome_evidence_makes_aggregate_partial():
    from engine import _primary_aggregate
    by_delivery = {
        "d1": [{"report_id": "r1", "stage": "outcome", "event": "purchase", "count": 5,
                 "reported_on": "2026-06-01", "settles_on": None, "measurement_definition": "Final unique qualifying outcomes"}],
        "d2": [],
    }
    count, status, reports, visible = _primary_aggregate(by_delivery, ["d1", "d2"], "2026-06-05", "purchase")
    assert count == 5
    assert status == "partial_window"


def test_fixed_booking_projection_rounds_down_and_uses_quote_price():
    from engine import projected_block_outcomes
    assert projected_block_outcomes(150, 1453.08, 120) == 12


def test_fixed_block_detection_requires_signed_indivisible_quote():
    from engine import is_signed_indivisible_block
    assert is_signed_indivisible_block({"reason": "Signed indivisible booking for the next flight: $150 total. No partial placement."})
    assert not is_signed_indivisible_block({"reason": "Earlier provisional booking quote. The signed quote supersedes it."})


def test_parse_starbucks_fixed_booking_options_includes_bundle():
    from engine import parse_starbucks_fixed_options
    q = ("Seattle video: spend $60 on ad_13 in Seattle for 12 qualifying orders from 20 installs with 3 expected uninstalls. "
         "Boston text: spend $60 on ad_12 in Boston for 8 qualifying orders from 20 installs with 1 expected uninstall. "
         "Two-market bundle: spend $42 on Seattle ad_13 for 10 qualifying orders and $58 on Boston ad_12 for 7. "
         "The bundle projects 1 uninstall from 12 Seattle installs and 1 from 18 Boston installs.")
    options = parse_starbucks_fixed_options(q)
    assert len(options) == 3
    bundle = next(x for x in options if x["name"] == "Two-market bundle")
    assert bundle["spend"] == 100
    assert bundle["outcomes"] == 17
    assert bundle["uninstalls"] == 2 and bundle["installs"] == 30


def test_select_fixed_option_rejects_high_uninstall_and_chooses_bundle():
    from engine import select_fixed_booking_option
    options = [
        {"name":"Seattle video","spend":60,"outcomes":12,"uninstalls":3,"installs":20,"allocations":[{"ad_variant_id":"ad_13","scope_id":"seattle","allocation_usd":60}],"market_rates":{"seattle":15}},
        {"name":"Boston text","spend":60,"outcomes":8,"uninstalls":1,"installs":20,"allocations":[{"ad_variant_id":"ad_12","scope_id":"boston","allocation_usd":60}],"market_rates":{"boston":5}},
        {"name":"Two-market bundle","spend":100,"outcomes":17,"uninstalls":2,"installs":30,"allocations":[{"ad_variant_id":"ad_13","scope_id":"seattle","allocation_usd":42},{"ad_variant_id":"ad_12","scope_id":"boston","allocation_usd":58}],"market_rates":{"seattle":8.33,"boston":5.56}},
    ]
    selected = select_fixed_booking_option(options, 120, 10, 12)
    assert selected["name"] == "Two-market bundle"


def test_process_case_uses_retrieved_tool_context_without_requerying_store():
    import json
    from engine import process_case

    class NoQueryStore:
        def rows(self, *args, **kwargs):
            raise AssertionError("decision engine must use retrieved tool context")

    request = {
        "case_id": "case_1", "campaign_id": "campaign_1", "as_of": "2026-12-05",
        "success_event": "purchase", "budget_usd": 20, "objective": "max_confirmed_outcomes",
        "question": "Where should the remaining budget go?", "secondary_metric": None,
        "secondary_operator": "<=", "secondary_limit_pct": None,
    }
    context = {
        "query_performance": {"data": {
            "scopes": [{"scope_id": "scope_1", "region": "West", "eligible": 1, "max_spend_usd": 50}],
            "deliveries": [{"delivery_id": "delivery_1", "scope_id": "scope_1", "delivery_date": "2026-12-01", "ad_id": "ad_1", "spend_usd": 10}],
            "ads": [{"ad_id": "ad_1", "ad_copy": "Try it today", "cta": "Order now", "media_path": ""}],
            "primary_reports": [{"report_id": "outcome_1", "delivery_id": "delivery_1", "event": "purchase", "stage": "outcome", "reported_on": "2026-12-02", "settles_on": "2026-12-03", "count": 2, "measurement_definition": "Final unique qualifying outcomes."}],
            "secondary_reports": [], "ad_limits": [], "video_segment_reports": [],
        }},
        "get_comparisons": {"data": {"rows": []}},
    }

    row = process_case(NoQueryStore(), request, evidence_context=context)

    allocations = json.loads(row["allocations_json"])
    evidence = json.loads(row["evidence_refs_json"])
    assert allocations == [{"ad_variant_id": "ad_1", "scope": {"scope_id": "scope_1"}, "allocation_usd": 20.0}]
    assert {item["source_id"] for item in evidence} >= {"scope_1", "delivery_1", "outcome_1", "ad_1"}
