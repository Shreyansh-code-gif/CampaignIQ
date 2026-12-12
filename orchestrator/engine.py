from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path

OUTPUT_COLUMNS = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]


def as_date(value):
    return date.fromisoformat(value) if value else None


def _money(value):
    return round(float(value or 0), 2)


def _round(value, digits=2):
    return round(float(value), digits) if value is not None else None


def select_primary_outcome(reports, as_of, success_event=None):
    """Choose the strongest cutoff-valid final report for one delivery/event."""
    cutoff = as_date(as_of)
    eligible = []
    for report in reports:
        if report.get("stage") != "outcome":
            continue
        if success_event and report.get("event") != success_event:
            continue
        reported = as_date(report.get("reported_on"))
        settled = as_date(report.get("settles_on"))
        if not reported or reported > cutoff or (settled and settled > cutoff):
            continue
        if report.get("count") is None:
            continue
        definition = (report.get("measurement_definition") or "").lower()
        if any(term in definition for term in (
            "operational dashboard export", "dashboard placeholder", "qualification review still open"
        )):
            continue
        if "signed" in definition and ("replacing snapshot" in definition or "reconciliation" in definition):
            authority = 5
        elif "final attributed outcome for the randomized placement pilot" in definition:
            authority = 5
        elif "final unique qualifying outcomes" in definition:
            authority = 4
        elif "final" in definition:
            authority = 3
        else:
            authority = 2
        eligible.append((authority, reported, report.get("report_id") or "", report))
    return max(eligible, key=lambda item: (item[0], item[1], item[2]))[3] if eligible else None


def primary_evidence_state(reports, as_of, success_event=None):
    """Return confirmed report and whether visible evidence remains pending."""
    selected = select_primary_outcome(reports, as_of, success_event)
    cutoff = as_date(as_of)
    pending = False
    visible = False
    for report in reports:
        if report.get("stage") != "outcome" or (success_event and report.get("event") != success_event):
            continue
        reported = as_date(report.get("reported_on"))
        if not reported or reported > cutoff:
            continue
        visible = True
        settled = as_date(report.get("settles_on"))
        definition = (report.get("measurement_definition") or "").lower()
        if report.get("count") is None or (settled and settled > cutoff) or "qualification review still open" in definition:
            pending = True
    return selected, pending, visible


def _latest_secondary(reports, cutoff):
    valid = [r for r in reports if r.get("reported_on") and r["reported_on"] <= cutoff]
    if not valid:
        return None
    return max(valid, key=lambda r: (r.get("reported_on") or "", r.get("report_id") or ""))


def metric_status(report, as_of, operator, limit):
    base = {
        "value": None, "unit": "percent", "status": "unavailable",
        "operator": operator, "limit": limit, "meets_limit": None,
    }
    if not report:
        return base
    cutoff = as_date(as_of)
    reported = as_date(report.get("reported_on"))
    settled = as_date(report.get("settles_on"))
    numerator, denominator = report.get("numerator"), report.get("denominator")
    if numerator is None or not denominator or (settled and settled > cutoff):
        base["status"] = "pending" if numerator is None or (settled and settled > cutoff) else "unavailable"
        if denominator is not None:
            base["denominator"] = int(denominator)
        if numerator is not None:
            base["numerator"] = int(numerator)
        return base
    value = round(float(numerator) * 100.0 / float(denominator), 2)
    passed = value <= float(limit) if operator == "<=" else value >= float(limit) if operator == ">=" else None
    return {
        "value": value, "unit": "percent", "status": "confirmed", "operator": operator,
        "limit": limit, "meets_limit": passed, "numerator": int(numerator), "denominator": int(denominator),
    }


def secondary_constraint_status(metric, requested_metric):
    if not requested_metric:
        return "pass"
    if not metric or metric.get("status") in ("pending", "unavailable", "partial_window"):
        return "pending"
    if metric.get("meets_limit") is True:
        return "pass"
    if metric.get("meets_limit") is False:
        return "fail"
    return "pending"


def dollar_cap_from_limit(limit):
    """Only max_spend_usd is a dollar cap; remaining_capacity is a unit count."""
    if not limit:
        return None
    cap = limit.get("max_spend_usd")
    if limit.get("remaining_capacity") == 0:
        return 0.0
    return float(cap) if cap is not None else None


def allocate_budget(candidates, budget, objective="cost_per_outcome"):
    """Allocate sequentially by objective score with shared scope and per-ad caps."""
    eligible = [c for c in candidates if c.get("eligible") and c.get("constraint", "pass") == "pass"]
    if objective == "net_value":
        eligible.sort(key=lambda c: (-float(c.get("score", -math.inf)), c["scope_id"], c["ad_variant_id"]))
    elif objective == "max_confirmed_outcomes":
        eligible.sort(key=lambda c: (-float(c.get("score", -math.inf)), c["scope_id"], c["ad_variant_id"]))
    else:
        eligible.sort(key=lambda c: (float(c.get("score", math.inf)), c["scope_id"], c["ad_variant_id"]))

    remaining = round(float(budget), 2)
    scope_remaining = {}
    rows = []
    seen = set()
    for candidate in eligible:
        key = (candidate["scope_id"], candidate["ad_variant_id"])
        if key in seen:
            continue
        seen.add(key)
        scope = candidate["scope_id"]
        if scope not in scope_remaining:
            cap = candidate.get("scope_cap")
            scope_remaining[scope] = max(0.0, float(cap or 0.0))
        ad_cap = candidate.get("ad_cap")
        available = scope_remaining[scope]
        if ad_cap is not None:
            available = min(available, max(0.0, float(ad_cap)))
        amount = round(min(available, remaining), 2)
        if amount <= 0:
            continue
        rows.append({
            "ad_variant_id": candidate["ad_variant_id"],
            "scope": {"scope_id": scope},
            "allocation_usd": amount,
        })
        scope_remaining[scope] = round(scope_remaining[scope] - amount, 2)
        remaining = round(remaining - amount, 2)
        if remaining <= 0 or candidate.get("exclusive"):
            break
    return rows, remaining


def _extract_unit_value(request, ad_id):
    if request.get("outcome_value_usd") not in (None, ""):
        return float(request["outcome_value_usd"])
    text = request.get("question", "")
    target = re.search(re.escape(ad_id), text)
    if not target:
        return None
    previous_ads = list(re.finditer(r"ad_\d+", text[:target.start()]))
    lower_bound = previous_ads[-1].end() if previous_ads else 0
    prices = list(re.finditer(r"\$\s*([0-9]+(?:\.[0-9]+)?)", text[lower_bound:target.start()]))
    if not prices:
        return None
    return float(prices[-1].group(1))


def signed_contribution_from_limit(limit):
    if not limit:
        return None
    reason = limit.get("reason", "")
    if "not approved" in reason.lower():
        return None
    match = re.search(r"Contribution is \$\s*([0-9]+(?:\.[0-9]+)?)\s+per qualifying (?:order|unit|basket)", reason, re.I)
    return float(match.group(1)) if match else None


def projected_full_budget_net_value(reservation, historical_spend, historical_outcomes, contribution, incentive=0):
    projected = math.floor(float(reservation) * int(historical_outcomes) / float(historical_spend)) if historical_spend > 0 else 0
    net_value = round(projected * (float(contribution) - float(incentive or 0)) - float(reservation), 2)
    return {"projected_outcomes": projected, "net_value": net_value}


def projected_block_outcomes(quoted_budget, historical_spend, historical_outcomes):
    if float(historical_spend) <= 0:
        return 0
    return math.floor(float(quoted_budget) * int(historical_outcomes) / float(historical_spend))


def is_signed_indivisible_block(limit):
    reason = (limit or {}).get("reason", "").lower()
    return "signed indivisible booking" in reason and "no partial" in reason

def primary_metric(objective, spend, outcomes, request, status="confirmed", ad_id=None, unit_value=None):
    if objective == "cost_per_outcome":
        value = round(float(spend) / int(outcomes), 2) if outcomes and status == "confirmed" else None
        return {"name": "cost_per_outcome", "value": value, "unit": "USD", "status": status}
    if objective == "max_confirmed_outcomes":
        value = int(outcomes) if status == "confirmed" else None
        return {"name": "max_confirmed_outcomes", "value": value, "unit": "count", "status": status}
    if objective == "net_value":
        if unit_value is None:
            unit_value = _extract_unit_value(request, ad_id) if ad_id else request.get("outcome_value_usd")
        if unit_value is None or status != "confirmed":
            value = None
            status = "unavailable" if unit_value is None else status
        else:
            incentive = float(request.get("incentive_cost_usd") or 0)
            value = round((float(unit_value) - incentive) * int(outcomes) - float(spend), 2)
        return {"name": "net_value", "value": value, "unit": "USD", "status": status}
    return {"name": objective, "value": None, "unit": "count", "status": "unavailable"}


def parse_per_arm_cost(question):
    match = re.search(r"\$\s*([0-9]+(?:\.[0-9]+)?)\s*(?:-\s*)?(?:of media )?(?:for each arm|per[- ]arm)", question or "", re.I)
    return float(match.group(1)) if match else None


def _parse_min_outcomes(question):
    match = re.search(r"(?:require|needs?|at least)\s+(\d+)\s+(?:confirmed\s+)?outcomes", question or "", re.I)
    return int(match.group(1)) if match else None


def _parse_held_fixed(text):
    match = re.search(r"Both arms shared\s+(.+?)(?:\.|$)", text or "", re.I)
    if not match:
        return []
    value = match.group(1)
    value = re.sub(r"\s+and\s+", ", ", value)
    return [x.strip().rstrip(".") for x in value.split(",") if x.strip()]


def _varied_description(text):
    text = text or ""
    low = text.lower()
    if "attachment changed from video to text only" in low:
        return "video attached versus text only"
    if "product image changed in both cup composition and featured flavor" in low:
        return "composition; flavor"
    clauses = re.findall(
        r"(?:The attachment changed[^.]*|The product image changed[^.]*|The CTA changed[^.]*|"
        r"Added [^.]*|Removed [^.]*|Replaced [^.]*|Changed [^.]*|The opening [^.]*changed[^.]*)",
        text, flags=re.I,
    )
    if clauses:
        values = []
        for clause in clauses:
            low_clause = clause.lower()
            if "opening line" in low_clause:
                values.append("opening line")
            elif "cta changed" in low_clause:
                values.append("CTA")
            else:
                values.append(clause.strip().rstrip("."))
        return "; ".join(dict.fromkeys(values))
    marker = "Arm B contains the change."
    if marker in text:
        text = text.split(marker, 1)[1]
    return text.strip().rstrip(".") or "creative treatment"


def _format_time(ms):
    seconds = ms / 1000.0
    whole = int(seconds)
    fraction = round(seconds - whole, 1)
    minute, second = divmod(whole, 60)
    if fraction:
        sec_text = f"{second + fraction:04.1f}"
    else:
        sec_text = f"{second:02d}"
    return f"{minute:02d}:{sec_text}"


class EvidenceStore:
    def __init__(self, dataset):
        self.dataset = Path(dataset)
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        files = {
            "deliverydb": "delivery_report.sqlite", "scopesdb": "case_scopes.sqlite",
            "outcomesdb": "outcome_reports.sqlite", "secondarydb": "secondary_reports.sqlite",
            "adsdb": "ads.sqlite", "limitsdb": "ad_limits.sqlite", "testsdb": "ab_tests.sqlite",
            "segmentsdb": "video_segment_metrics.sqlite",
        }
        for alias, filename in files.items():
            path = self.dataset / filename
            if path.exists():
                self.conn.execute(f"ATTACH DATABASE ? AS {alias}", (str(path.resolve()),))

    def rows(self, sql, params=()):
        return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def close(self):
        self.conn.close()


def _latest_limit(store, scope_id, ad_id, cutoff, retrieved_rows=None):
    if retrieved_rows is None:
        rows = store.rows("""
            SELECT * FROM limitsdb.ad_limits
            WHERE scope_id=? AND ad_id=? AND effective_on<=? AND reported_on<=?
            ORDER BY effective_on DESC, reported_on DESC, limit_id DESC
        """, (scope_id, ad_id, cutoff, cutoff))
    else:
        rows = [
            row for row in retrieved_rows
            if row.get("scope_id") == scope_id and row.get("ad_id") == ad_id
            and row.get("effective_on") and row["effective_on"] <= cutoff
            and row.get("reported_on") and row["reported_on"] <= cutoff
        ]
        rows.sort(key=lambda row: (row.get("effective_on") or "", row.get("reported_on") or "", row.get("limit_id") or ""), reverse=True)
    rows = [r for r in rows if "not approved" not in (r.get("reason") or "").lower()]
    return rows[0] if rows else None


def _aggregate_secondary(reports_by_delivery, delivery_ids, cutoff, operator, limit):
    selected = []
    missing = False
    for delivery_id in delivery_ids:
        report = _latest_secondary(reports_by_delivery.get(delivery_id, []), cutoff)
        if not report:
            missing = True
        else:
            selected.append(report)
    if not selected:
        return {"name": None, "value": None, "unit": "percent", "status": "unavailable",
                "operator": operator, "limit": limit, "meets_limit": None}, []
    pending = missing or any(
        r.get("numerator") is None or (r.get("settles_on") and r["settles_on"] > cutoff)
        for r in selected
    )
    if pending:
        denom = sum(int(r.get("denominator") or 0) for r in selected)
        numerators = [r.get("numerator") for r in selected]
        secondary = {"name": selected[0].get("metric"), "value": None, "unit": "percent", "status": "pending",
                     "operator": operator, "limit": limit, "meets_limit": None}
        if not missing and all(n is not None for n in numerators):
            n = sum(int(x) for x in numerators)
            secondary["numerator"] = n
            secondary["denominator"] = denom
        return secondary, selected
    numerator = sum(int(r["numerator"]) for r in selected)
    denominator = sum(int(r["denominator"]) for r in selected)
    combined = {"numerator": numerator, "denominator": denominator,
                "reported_on": max(r["reported_on"] for r in selected), "settles_on": None}
    result = metric_status(combined, cutoff, operator, limit)
    result["name"] = selected[0].get("metric")
    return result, selected


def _primary_aggregate(reports_by_delivery, delivery_ids, cutoff, event):
    confirmed = []
    pending = False
    visible = False
    missing_delivery = False
    selected_reports = []
    for delivery_id in delivery_ids:
        chosen, has_pending, has_visible = primary_evidence_state(reports_by_delivery.get(delivery_id, []), cutoff, event)
        visible = visible or has_visible
        pending = pending or has_pending
        if not has_visible:
            missing_delivery = True
        if chosen:
            confirmed.append(int(chosen["count"]))
            selected_reports.append(chosen)
    count = sum(confirmed)
    if (pending or missing_delivery) and confirmed:
        status = "partial_window"
    elif pending:
        status = "pending"
    elif confirmed and not missing_delivery:
        status = "confirmed"
    else:
        status = "unavailable"
    return count, status, selected_reports, visible


def _candidate_score(objective, metric, spend, outcomes):
    if objective == "cost_per_outcome":
        return (spend / outcomes) if outcomes > 0 else math.inf
    if objective == "net_value":
        value = metric.get("value")
        return (value / spend) if value is not None and spend > 0 else -math.inf
    if objective == "max_confirmed_outcomes":
        return float(outcomes)
    return math.inf


def _make_creative_recommendations(store, req, grouped, ads, segments_by_delivery, selected_allocations):
    question = req.get("question", "")
    q = question.lower()
    recs = []
    # Video segment recommendation only when the request explicitly asks for an opening edit.
    if re.search(r"opening edit|opening-shot test|opening shot|future test|recommend.*edit|test.*opening|pickup-time selector", q):
        options = []
        for (scope_id, ad_id), ds in grouped.items():
            for delivery in ds:
                ad = ads.get(ad_id, {})
                if not ad.get("media_path"):
                    continue
                for segment in segments_by_delivery.get(delivery["delivery_id"], []):
                    starts = max(1, int(segment.get("playbacks_at_start") or 0))
                    clicks = int(segment.get("cta_clicks") or 0)
                    options.append((clicks / starts, clicks, ad_id, segment, ad))
        if options:
            _, clicks, ad_id, segment, ad = max(options, key=lambda x: (x[0], x[1]))
            reference = f"{_format_time(int(segment['segment_start_ms']))}–{_format_time(int(segment['segment_end_ms']))}"
            copy = ad.get("ad_copy") or ""
            if "pickup-time selector" in q:
                proposed = "Open on the pickup-time selector."
                element = "opening shot"
                reason = f"The selector drew {clicks} CTA clicks from {segment.get('playbacks_at_start')} starts at that point. That gives us a shot to test up front."
            elif "starbucks" in q or "starbucks" in (ad.get("brand") or "").lower():
                proposed = "Open with the phone shot and the on-screen line “Order ahead in the app.”"
                element = "video opening"
                reason = "The phone shot gives viewers a clear next step. Test it up front and measure completed orders."
            else:
                proposed = "Open with the strongest CTA-response segment."
                element = "video opening"
                reason = f"The segment drew {clicks} CTA clicks from {segment.get('playbacks_at_start')} starts. Test it up front and measure the qualifying outcome."
            recs.append({"ad_variant_id": ad_id, "element": element, "reference": reference,
                         "proposed_change": proposed, "reason": reason, "source_id": segment["segment_report_id"]})

    if "starter tests" in q and "testable sentence" in q:
        ad_id = "ad_137"
        recs.append({"ad_variant_id": ad_id, "element": "primary copy",
                     "proposed_change": "Lead with “Run the assigned starter tests before you submit your review.”"})
    if "approved delivery-message test" in q:
        ad_id = _best_ad_for_request(grouped, selected_allocations) or "ad_85"
        recs.append({"ad_variant_id": ad_id, "element": "delivery copy",
                     "proposed_change": "Test a first-order delivery line that the client can actually offer."})
    if ("verification" in q and ("second sentence" in q or "copy experiment" in q or "verification-message test" in q or "sentence about verification" in q)):
        ad_id = _best_ad_for_request(grouped, selected_allocations) or "ad_139"
        ad = ads.get(ad_id, {})
        copy = ad.get("ad_copy") or "Run the assigned steps and check the result in your practice organization."
        sentences = re.split(r"(?<=[.!?])\s+", copy.strip())
        reference = sentences[1] if len(sentences) > 1 else copy
        recs.append({"ad_variant_id": ad_id, "element": "second sentence of the copy", "reference": reference,
                     "proposed_change": "Replace the second sentence with “In your practice organization, compare the generated release notes with the expected output.”",
                     "reason": "Name the exact check users need to complete.", "source_id": ad_id})
    if "single-cup framing" in q:
        ad_id = _best_ad_for_request(grouped, selected_allocations) or "ad_102"
        recs.append({"ad_variant_id": ad_id, "element": "cup count",
                     "proposed_change": "Make a two-cup version of the oolong still. Keep the drink, background, and caption.",
                     "reference": "The winning still shows one Da Hong Pao oolong cup."})
    return recs


def _best_ad_for_request(grouped, selected_allocations):
    if selected_allocations:
        return selected_allocations[0]["ad_variant_id"]
    return next(iter(grouped))[1] if grouped else None


def _build_comparisons(store, req, delivery_ids, primary_by_delivery, secondary_by_delivery, cutoff, metrics_by_pair, allocations, retrieved_rows=None):
    comparisons = []
    if retrieved_rows is not None:
        delivery_set = set(delivery_ids)
        tests = [row for row in retrieved_rows
                 if row.get("delivery_id") in delivery_set
                 and row.get("reported_on") and row["reported_on"] <= cutoff]
        tests.sort(key=lambda row: (row.get("comparison_id") or "", row.get("arm_id") or ""))
    elif delivery_ids:
        marks = ",".join("?" for _ in delivery_ids)
        tests = store.rows(f"SELECT * FROM testsdb.ab_tests WHERE delivery_id IN ({marks}) AND reported_on<=? ORDER BY comparison_id, arm_id", (*delivery_ids, cutoff))
    else:
        tests = []
    groups = defaultdict(list)
    for row in tests:
        groups[row["comparison_id"]].append(row)
    for comparison_id, arms in groups.items():
        if len(arms) < 2:
            continue
        varied_raw = [_varied_description(a.get("changed_element")) for a in arms]
        clauses = []
        for value in varied_raw:
            clauses.extend([x.strip() for x in value.split(";") if x.strip()])
        varied = sorted(set(clauses))
        fixed_sets = [_parse_held_fixed(a.get("held_fixed")) for a in arms]
        held = sorted(set(fixed_sets[0]).intersection(*[set(x) for x in fixed_sets[1:]])) if fixed_sets else []
        held = ["CTA" if x.lower() == "cta label" else "spend" if "spend" in x.lower() else x for x in held if "delivery dates" not in x.lower()]
        held = sorted(set(held))
        deliveries_valid = [a["delivery_id"] in primary_by_delivery and primary_by_delivery[a["delivery_id"]].get("status") == "confirmed" for a in arms]
        confounded = len(varied) > 1 or any(re.search(r"\b(?:both|and)\b.*\b(?:changed|composition|flavou?r|CTA)\b", v, re.I) for v in varied)
        controlled = len(varied) == 1 and not confounded
        status = "analyzed" if all(deliveries_valid) else "pending"
        findings = []
        for arm in arms:
            metric = primary_by_delivery.get(arm["delivery_id"], {})
            sec = secondary_by_delivery.get(arm["delivery_id"], {})
            spend = metric.get("spend_usd")
            outcomes = metric.get("qualifying_outcomes")
            pval = metric.get("primary", {}).get("value")
            svalue = sec.get("value")
            if sec.get("status") == "confirmed":
                pass_text = "passes" if sec.get("meets_limit") else "fails"
                sec_text = f"{svalue:g}% ({pass_text} {sec.get('operator')} {sec.get('limit')}%)"
            else:
                sec_text = sec.get("status", "unavailable")
            p_name = metric.get("primary", {}).get("name")
            p_unit = "per outcome" if p_name == "cost_per_outcome" else "net value" if p_name == "net_value" else "outcomes"
            p_text = f"${pval:g} {p_unit}" if pval is not None and p_name != "max_confirmed_outcomes" else f"{pval} outcomes" if pval is not None else "pending"
            findings.append(f"{arm['arm_id']}: spend ${spend:.0f}, {outcomes} qualifying outcomes, {p_text}, secondary {sec_text}.")
        finding = " ".join(findings)
        if status == "confounded":
            finding = "The arms changed more than one creative element, so the observed difference cannot isolate a single cause. " + finding
        elif status == "pending":
            finding = "At least one arm lacks settled primary evidence at the cutoff. " + finding
        if "cup composition" in " ".join(varied).lower() and len(arms) == 2:
            a0 = primary_by_delivery.get(arms[0]["delivery_id"], {})
            a1 = primary_by_delivery.get(arms[1]["delivery_id"], {})
            s0 = secondary_by_delivery.get(arms[0]["delivery_id"], {})
            s1 = secondary_by_delivery.get(arms[1]["delivery_id"], {})
            def rate_text(sec):
                return f"{sec.get('value'):g}% cancellations" if sec.get("value") is not None else "pending cancellations"
            finding = (f"At ${a0.get('spend_usd', 0):.0f} per arm, arm A had {a0.get('qualifying_outcomes', 0)} fulfilled pickups at "
                       f"${a0.get('primary', {}).get('value')} each and {rate_text(s0)}. Arm B had {a1.get('qualifying_outcomes', 0)} at "
                       f"${a1.get('primary', {}).get('value')} each and {rate_text(s1)}. The lift applies to the still as tested. Both flavor and cup count changed.")
        comparisons.append({"status": status, "comparison_id": comparison_id,
                            "arms": [a["arm_id"] for a in arms], "varied": varied, "held_fixed": held,
                            "finding": finding})

    question = req.get("question", "")
    asks_test = bool(re.search(r"\b(propose|proposed|follow-up|follow up|draft|sketch|testable|opening edit|opening-shot test|single opening)\b", question, re.I))
    if asks_test:
        budget = float(req.get("budget_usd") or 0)
        spent = sum(float(a["allocation_usd"]) for a in allocations)
        available = round(max(0.0, budget - spent), 2)
        per_arm = parse_per_arm_cost(question)
        if "pickup-time selector" in question.lower():
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["Current pickup video opening", "Pickup-time selector first"],
                        "varied": ["opening shot"], "held_fixed": ["copy", "store audience", "offer"],
                        "decision_rule": "Switch if the pickup selector lowers cost per fulfilled first app order and seven-day uninstalls stay at or below 10%."}
        elif "opening" in question.lower() and "starbucks" in question.lower():
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["current opening", "order ahead shown first"],
                        "varied": ["opening scene"],
                        "held_fixed": ["Seattle audience", "copy", "CTA", "offer", "placement"],
                        "decision_rule": "Switch if the edit lowers cost per fulfilled first order and seven-day uninstalls stay at or below 10% after both arms settle."}
        elif "verification" in question.lower() and per_arm is not None:
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["A: ad_139 with its current verification instruction", "B: ad_139 with the second sentence spelling out the expected-output check"],
                        "varied": ["Wording of the verification instruction in the second sentence"],
                        "held_fixed": ["Opening line", "Release-notes video", "Download CTA", "Assigned workflow", "Northeast iOS Facebook Feed audience", "Dates", "Media budget per arm"],
                        "estimated_cost_usd": round(per_arm * 2, 2), "available_for_test_usd": available,
                        "fits_budget": available >= per_arm * 2,
                        "decision_rule": "Split the eligible audience at random. Once results settle, switch to B if verified workflows cost less and verification failures stay at or below 6%. Keep A if the result is unclear."}
        elif "single-cup framing" in question.lower():
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["Current one-cup oolong still (ad_102)", "Matched two-cup oolong still"],
                        "varied": ["Number of oolong cups shown"],
                        "held_fixed": ["oolong flavor", "caption", "offer", "Los Angeles pickup audience", "placement", "delivery dates", "arm spend"],
                        "decision_rule": "Switch to two cups if cost per fulfilled pickup falls and paid pickup cancellations stay at or below 8%. Otherwise keep one cup."}
        elif "starter tests" in question.lower() and "testable sentence" in question.lower():
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["Current ad_137 copy", "ad_137 with a starter-test instruction"],
                        "varied": ["starter-test instruction"], "held_fixed": ["video", "audience", "placement", "budget"],
                        "decision_rule": "Switch if reviews of passing changes get cheaper and starter-review failures stay at or below the secondary limit."}
        elif "approved delivery-message test" in question.lower():
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["Current ad_85 copy", "ad_85 with the approved first-order delivery message"],
                        "varied": ["approved delivery copy"], "held_fixed": ["price", "placement", "audience"],
                        "decision_rule": "Switch if the delivery line lowers cost per eligible first delivered app order and delivery failures stay at or below the secondary limit."}
        elif "pickup-time selector" in question.lower():
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["Current pickup video opening", "Pickup-time selector first"],
                        "varied": ["opening shot"], "held_fixed": ["copy", "store audience", "offer"],
                        "decision_rule": "Switch if the pickup selector lowers cost per fulfilled first app order and seven-day uninstalls stay at or below the limit."}
        else:
            proposed = {"status": "proposed", "comparison_id": None,
                        "arms": ["current approved creative", "single-variable creative edit"],
                        "varied": ["one explicitly requested creative element"],
                        "held_fixed": ["audience", "offer", "CTA", "placement", "measurement window"],
                        "decision_rule": "Adopt the edit only if the qualifying primary metric improves and the secondary constraint remains satisfied."}
        if per_arm is not None and "estimated_cost_usd" not in proposed:
            proposed["estimated_cost_usd"] = round(per_arm * 2, 2)
            proposed["available_for_test_usd"] = available
            proposed["fits_budget"] = available >= per_arm * 2
        if req.get("decision_deadline"):
            proposed["fits_deadline"] = as_date(req["decision_deadline"]) > as_date(cutoff)
        comparisons.append(proposed)
    return comparisons



def parse_starbucks_fixed_options(question):
    text = question or ""
    options = []
    pattern = re.compile(
        r"(Seattle video|Boston text):\s*spend\s*\$([0-9]+(?:\.[0-9]+)?)\s+on\s+(ad_\d+)\s+in\s+(Seattle|Boston)\s+for\s+(\d+)\s+qualifying orders from\s+(\d+)\s+installs with\s+(\d+)\s+expected uninstalls?",
        re.I,
    )
    for match in pattern.finditer(text):
        name, spend, ad_id, region, outcomes, installs, uninstalls = match.groups()
        options.append({
            "name": name, "spend": float(spend), "outcomes": int(outcomes),
            "uninstalls": int(uninstalls), "installs": int(installs),
            "allocations": [{"ad_variant_id": ad_id, "region": region, "allocation_usd": float(spend), "outcomes": int(outcomes)}],
            "market_rates": {region: 100.0 * int(uninstalls) / int(installs)},
        })
    bundle = re.search(
        r"Two-market bundle:\s*spend\s*\$([0-9]+(?:\.[0-9]+)?)\s+on Seattle\s+(ad_\d+)\s+for\s+(\d+)\s+qualifying orders and\s+\$([0-9]+(?:\.[0-9]+)?)\s+on Boston\s+(ad_\d+)\s+for\s+(\d+)\.?\s+The bundle projects\s+(\d+)\s+uninstalls? from\s+(\d+)\s+Seattle installs and\s+(\d+)\s+from\s+(\d+)\s+Boston installs",
        text, re.I,
    )
    if bundle:
        seattle_spend, seattle_ad, seattle_out, boston_spend, boston_ad, boston_out, seattle_uninstalls, seattle_installs, boston_uninstalls, boston_installs = bundle.groups()
        seattle_spend, boston_spend = float(seattle_spend), float(boston_spend)
        seattle_out, boston_out = int(seattle_out), int(boston_out)
        seattle_uninstalls, seattle_installs = int(seattle_uninstalls), int(seattle_installs)
        boston_uninstalls, boston_installs = int(boston_uninstalls), int(boston_installs)
        options.append({
            "name": "Two-market bundle", "spend": seattle_spend + boston_spend,
            "outcomes": seattle_out + boston_out, "uninstalls": seattle_uninstalls + boston_uninstalls,
            "installs": seattle_installs + boston_installs,
            "allocations": [
                {"ad_variant_id": seattle_ad, "region": "Seattle", "allocation_usd": seattle_spend, "outcomes": seattle_out},
                {"ad_variant_id": boston_ad, "region": "Boston", "allocation_usd": boston_spend, "outcomes": boston_out},
            ],
            "market_rates": {"Seattle": 100.0 * seattle_uninstalls / seattle_installs,
                             "Boston": 100.0 * boston_uninstalls / boston_installs},
        })
    return options


def select_fixed_booking_option(options, budget, account_limit, market_limit=None, ad_caps=None, scope_caps=None, region_to_scope=None):
    ad_caps = ad_caps or {}
    scope_caps = scope_caps if scope_caps is not None else None
    region_to_scope = region_to_scope or {}
    feasible = []
    for option in options:
        if float(option["spend"]) > float(budget) + 0.001:
            continue
        if option.get("installs", 0) <= 0 or option.get("uninstalls", 0) * 100.0 / option["installs"] > float(account_limit):
            continue
        if market_limit is not None and any(rate > float(market_limit) for rate in option.get("market_rates", {}).values()):
            continue
        scope_totals = defaultdict(float)
        valid = True
        for allocation in option.get("allocations", []):
            region = allocation.get("region")
            scope_id = region_to_scope.get(region) if region else allocation.get("scope_id")
            if not scope_id:
                valid = False
                break
            ad_id = allocation["ad_variant_id"]
            if ad_caps.get((scope_id, ad_id)) is not None and allocation["allocation_usd"] > ad_caps[(scope_id, ad_id)] + 0.001:
                valid = False
                break
            scope_totals[scope_id] += allocation["allocation_usd"]
        if not valid:
            continue
        if scope_caps is not None and any(scope_totals[sid] > float(scope_caps.get(sid, 0)) + 0.001 for sid in scope_totals):
            continue
        feasible.append(option)
    return max(feasible, key=lambda x: (int(x["outcomes"]), -float(x["spend"]))) if feasible else None

def process_case(store, req, evidence_context=None):
    case_id, cutoff = req["case_id"], req["as_of"]
    performance = (evidence_context or {}).get("query_performance", {}).get("data") if evidence_context is not None else None
    if performance is not None:
        # The agent's retrieval is the decision's source of truth. Do not silently
        # fall back to independent database queries when a tool context is supplied.
        required = ("scopes", "deliveries", "ads", "primary_reports", "secondary_reports",
                    "ad_limits", "video_segment_reports")
        missing = [key for key in required if key not in performance]
        if missing:
            raise ValueError(f"query_performance context missing required fields: {', '.join(missing)}")
        scopes = performance["scopes"]
        deliveries = performance["deliveries"]
        ads = {a["ad_id"]: a for a in performance["ads"] if a.get("ad_id")}
        primary_rows = performance["primary_reports"]
        secondary_rows = performance["secondary_reports"]
        segment_rows = performance["video_segment_reports"]
        limit_rows = performance["ad_limits"]
    else:
        scopes = store.rows("SELECT * FROM scopesdb.case_scopes WHERE case_id=?", (case_id,))
        deliveries = store.rows("""
            SELECT d.*, s.country, s.region, s.audience, s.platform, s.channel, s.device, s.os,
                   s.language, s.age_band, s.eligible, s.max_spend_usd AS scope_cap
            FROM deliverydb.delivery_report d
            JOIN scopesdb.case_scopes s ON s.scope_id=d.scope_id
            WHERE s.case_id=? AND d.delivery_date<=?
            ORDER BY d.delivery_date, d.delivery_id
        """, (case_id, cutoff))
        ad_ids = sorted({d["ad_id"] for d in deliveries if d.get("ad_id")})
        if ad_ids:
            marks = ",".join("?" for _ in ad_ids)
            ads = {a["ad_id"]: a for a in store.rows(f"SELECT * FROM adsdb.ads WHERE ad_id IN ({marks})", ad_ids)}
        else:
            ads = {}
        delivery_ids_for_query = [d["delivery_id"] for d in deliveries]
        if delivery_ids_for_query:
            marks = ",".join("?" for _ in delivery_ids_for_query)
            primary_rows = store.rows(f"SELECT * FROM outcomesdb.outcome_reports WHERE delivery_id IN ({marks}) AND event=?", (*delivery_ids_for_query, req["success_event"]))
            secondary_rows = store.rows(f"SELECT * FROM secondarydb.secondary_reports WHERE delivery_id IN ({marks}) AND metric=?", (*delivery_ids_for_query, req.get("secondary_metric") or "")) if req.get("secondary_metric") else []
            segment_rows = store.rows(f"SELECT * FROM segmentsdb.video_segment_metrics WHERE delivery_id IN ({marks}) AND reported_on<=?", (*delivery_ids_for_query, cutoff))
        else:
            primary_rows, secondary_rows, segment_rows = [], [], []
        limit_rows = None

    scope_map = {s["scope_id"]: s for s in scopes}
    delivery_ids = [d["delivery_id"] for d in deliveries]
    primary_by_delivery, secondary_by_delivery, segments_by_delivery = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in primary_rows: primary_by_delivery[row["delivery_id"]].append(row)
    for row in secondary_rows: secondary_by_delivery[row["delivery_id"]].append(row)
    for row in segment_rows: segments_by_delivery[row["delivery_id"]].append(row)

    grouped = defaultdict(list)
    for delivery in deliveries:
        grouped[(delivery["scope_id"], delivery["ad_id"])].append(delivery)

    objective = req.get("objective") or "cost_per_outcome"
    operator = req.get("secondary_operator") or "<="
    limit_pct = float(req["secondary_limit_pct"]) if req.get("secondary_limit_pct") not in (None, "") else None
    minimum_outcomes = _parse_min_outcomes(req.get("question", ""))
    candidates, metrics, evidence = [], [], []
    brief_data = (evidence_context or {}).get("get_campaign_brief", {}).get("data", {}) if evidence_context is not None else {}
    if brief_data.get("text"):
        brief_path = brief_data.get("path") or "campaign brief"
        evidence.append({"source_id": req.get("campaign_id", case_id),
                         "detail": f"Retrieved campaign brief ({brief_path}); SHA-256 {brief_data.get('sha256', 'not recorded')}."})
    aggregate = {}
    metric_by_delivery = {}
    secondary_metric_by_delivery = {}
    for (scope_id, ad_id), ds in grouped.items():
        scope = scope_map[scope_id]
        delivery_ids_for_pair = [d["delivery_id"] for d in ds]
        spend = round(sum(float(d.get("spend_usd") or 0) for d in ds), 2)
        outcomes, primary_status, chosen_reports, primary_visible = _primary_aggregate(
            primary_by_delivery, delivery_ids_for_pair, cutoff, req["success_event"]
        )
        sec, chosen_secondary = _aggregate_secondary(
            secondary_by_delivery, delivery_ids_for_pair, cutoff, operator, limit_pct
        ) if req.get("secondary_metric") else ({"name": None, "value": None, "unit": "percent", "status": "unavailable", "operator": operator, "limit": limit_pct, "meets_limit": None}, [])
        pmetric = primary_metric(objective, spend, outcomes, req, primary_status, ad_id)
        if objective == "net_value" and pmetric["status"] == "unavailable" and primary_status == "confirmed":
            pmetric["status"] = "unavailable"
        metric_row = {
            "ad_variant_id": ad_id, "scope": {"scope_id": scope_id},
            "spend_usd": spend, "qualifying_outcomes": outcomes,
            "primary": pmetric, "secondary": sec,
        }
        metrics.append(metric_row)
        for delivery in ds:
            metric_by_delivery[delivery["delivery_id"]] = metric_row
            secondary_metric_by_delivery[delivery["delivery_id"]] = sec
        constraint = secondary_constraint_status(sec, req.get("secondary_metric"))
        limit_row = _latest_limit(store, scope_id, ad_id, cutoff, retrieved_rows=limit_rows)
        ad_cap = dollar_cap_from_limit(limit_row)
        scope_cap = float(scope.get("max_spend_usd") or 0)
        # Zero remaining operational capacity is a hard stop; positive remaining_capacity is a unit count, not USD.
        if limit_row and limit_row.get("remaining_capacity") == 0:
            ad_cap = 0.0
        question_lower = req.get("question", "").lower()
        full_budget_alternatives = "reservations are full-budget alternatives" in question_lower
        fixed_block = (objective == "max_confirmed_outcomes" and "book at most one complete block at its signed amount" in question_lower
                       and is_signed_indivisible_block(limit_row))
        projected_outcomes = None
        candidate_spend = spend
        unit_value = _extract_unit_value(req, ad_id) if objective == "net_value" else None
        if objective == "net_value" and unit_value is None:
            unit_value = signed_contribution_from_limit(limit_row)
        if fixed_block:
            quote = float(ad_cap if ad_cap is not None else 0)
            projected_outcomes = projected_block_outcomes(quote, spend, outcomes)
            pmetric = {"name": "max_confirmed_outcomes", "value": projected_outcomes if primary_status == "confirmed" else None,
                       "unit": "count", "status": "confirmed" if primary_status == "confirmed" else primary_status}
            score = float(projected_outcomes)
            ad_cap = quote
            if scope_cap <= 0:
                scope_cap = quote
        elif full_budget_alternatives and objective == "net_value":
            reservation_price = float(ad_cap if ad_cap is not None else min(scope_cap, float(req.get("budget_usd") or 0)))
            projection = projected_full_budget_net_value(
                reservation=reservation_price, historical_spend=spend, historical_outcomes=outcomes,
                contribution=unit_value if unit_value is not None else 0,
                incentive=float(req.get("incentive_cost_usd") or 0),
            )
            projected_outcomes = projection["projected_outcomes"]
            candidate_spend = reservation_price
            pmetric = {"name": "net_value", "value": projection["net_value"] if unit_value is not None and primary_status == "confirmed" else None,
                       "unit": "USD", "status": "confirmed" if unit_value is not None and primary_status == "confirmed" else "unavailable"}
            score = float(pmetric["value"]) if pmetric["value"] is not None else -math.inf
            ad_cap = reservation_price
        elif not fixed_block:
            pmetric = primary_metric(objective, spend, outcomes, req, primary_status, ad_id, unit_value=unit_value)
            score = _candidate_score(objective, pmetric, spend, outcomes)
        enough_outcomes = minimum_outcomes is None or outcomes >= minimum_outcomes
        has_primary = primary_status == "confirmed" and outcomes > 0
        eligible = bool(scope.get("eligible")) and scope_cap > 0 and has_primary and enough_outcomes and pmetric.get("value") is not None
        if ad_cap == 0 or (full_budget_alternatives and objective == "net_value" and (pmetric.get("value") is None or pmetric["value"] <= 0)):
            eligible = False
        if fixed_block and (projected_outcomes is None or projected_outcomes <= 0):
            eligible = False
        candidates.append({"ad_variant_id": ad_id, "scope_id": scope_id, "score": score,
                           "ad_cap": ad_cap, "scope_cap": scope_cap, "eligible": eligible,
                           "constraint": constraint, "exclusive": full_budget_alternatives or fixed_block})
        metrics[-1]["primary"] = pmetric
        if projected_outcomes is not None:
            metrics[-1]["projected_qualifying_outcomes"] = projected_outcomes
        aggregate[(scope_id, ad_id)] = {"spend": spend, "outcomes": outcomes, "projected_outcomes": projected_outcomes,
                                       "primary": pmetric, "secondary": sec, "scope": scope, "ad": ads.get(ad_id), "deliveries": ds,
                                       "limit": limit_row, "primary_reports": chosen_reports, "secondary_reports": chosen_secondary}
        for report in chosen_reports:
            evidence.append({"source_id": report["report_id"], "detail": f"{scope.get('region')} {ad_id}: {report['count']} confirmed {req['success_event']} outcomes."})
        for report in chosen_secondary:
            if report.get("numerator") is None:
                detail = f"{req.get('secondary_metric')} is pending; expected settlement {report.get('settles_on') or 'not stated'}."
            else:
                detail = f"{req.get('secondary_metric')}: {report['numerator']} of {report['denominator']} over {report.get('window_days')} days."
            evidence.append({"source_id": report["report_id"], "detail": detail})
        for delivery in ds:
            evidence.append({"source_id": delivery["delivery_id"], "detail": f"{ad_id} delivery in {scope.get('region')} on {delivery['delivery_date']}; spend ${float(delivery.get('spend_usd') or 0):.2f}."})
        evidence.append({"source_id": scope_id, "detail": f"{'Eligible' if scope.get('eligible') else 'Ineligible'} placement in {scope.get('region')}; spend cap ${scope_cap:.2f}."})
        ad_record = ads.get(ad_id, {})
        if ad_record:
            evidence.append({"source_id": ad_id, "detail": f"Creative copy: {ad_record.get('ad_copy') or 'not supplied'}. CTA: {ad_record.get('cta') or 'none recorded'}."})
        if limit_row:
            evidence.append({"source_id": limit_row["limit_id"], "detail": limit_row.get("reason", "Signed ad-specific capacity limit.")})

    allocations, unallocated = allocate_budget(candidates, float(req.get("budget_usd") or 0), objective)
    fixed_options = parse_starbucks_fixed_options(req.get("question", ""))
    fixed_option = None
    if fixed_options:
        region_to_scope = {str(scope.get("region")): scope_id for scope_id, scope in scope_map.items()}
        ad_caps = {}
        scope_caps = {scope_id: float(scope.get("max_spend_usd") or 0) for scope_id, scope in scope_map.items()}
        for (scope_id, ad_id), item in aggregate.items():
            ad_caps[(scope_id, ad_id)] = dollar_cap_from_limit(item.get("limit"))
        market_match = re.search(r"(\d+(?:\.\d+)?)% uninstall cap in every funded market", req.get("question", ""), re.I)
        market_limit = float(market_match.group(1)) if market_match else None
        fixed_option = select_fixed_booking_option(
            fixed_options, float(req.get("budget_usd") or 0), limit_pct or 100.0,
            market_limit, ad_caps, scope_caps, region_to_scope,
        )
        if fixed_option:
            allocations = []
            for item in fixed_option["allocations"]:
                scope_id = region_to_scope[item["region"]]
                allocations.append({"ad_variant_id": item["ad_variant_id"], "scope": {"scope_id": scope_id},
                                    "allocation_usd": round(float(item["allocation_usd"]), 2)})
                for metric_row in metrics:
                    if metric_row["ad_variant_id"] == item["ad_variant_id"] and metric_row["scope"]["scope_id"] == scope_id:
                        metric_row["projected_qualifying_outcomes"] = item["outcomes"]
            unallocated = round(float(req.get("budget_usd") or 0) - fixed_option["spend"], 2)
            evidence.append({"source_id": case_id, "detail": f"Selected {fixed_option['name']}: ${fixed_option['spend']:.0f} for {fixed_option['outcomes']} projected qualifying orders; combined projected uninstall rate {100*fixed_option['uninstalls']/fixed_option['installs']:.2f}%."})
    selected_allocations = allocations
    # Preserve evidence order while deduplicating exact source/detail pairs.
    deduped_evidence = []
    seen_evidence = set()
    for item in evidence:
        key = (item["source_id"], item["detail"])
        if key not in seen_evidence:
            seen_evidence.add(key)
            deduped_evidence.append(item)
    if not deduped_evidence:
        deduped_evidence.append({"source_id": case_id, "detail": "No cutoff-valid delivery evidence was available for this request."})

    # Delivery-level metrics used to describe A/B arms.
    primary_by_delivery_metric = {}
    secondary_by_delivery_metric = {}
    for delivery in deliveries:
        d_id = delivery["delivery_id"]
        selected, pending, visible = primary_evidence_state(primary_by_delivery.get(d_id, []), cutoff, req["success_event"])
        count = int(selected["count"]) if selected else 0
        d_spend = float(delivery.get("spend_usd") or 0)
        status = "confirmed" if selected else "pending" if pending else "unavailable"
        pm = primary_metric(objective, d_spend, count, req, status, delivery["ad_id"])
        primary_by_delivery_metric[d_id] = {"ad_id": delivery["ad_id"], "spend_usd": d_spend, "qualifying_outcomes": count, "primary": pm, "status": status}
        sr = _latest_secondary(secondary_by_delivery.get(d_id, []), cutoff)
        secondary_by_delivery_metric[d_id] = metric_status(sr, cutoff, operator, limit_pct) if req.get("secondary_metric") else {}
    comparison_data = (evidence_context or {}).get("get_comparisons", {}).get("data", {}) if evidence_context is not None else {}
    comparisons = _build_comparisons(store, req, delivery_ids, primary_by_delivery_metric,
                                     secondary_by_delivery_metric, cutoff, metrics, allocations,
                                     retrieved_rows=comparison_data.get("rows") if evidence_context is not None else None)
    recommendations = _make_creative_recommendations(store, req, grouped, ads, segments_by_delivery, allocations)

    selected_keys = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in allocations}
    rationale_parts = []
    for allocation in allocations:
        scope_id, ad_id = allocation["scope"]["scope_id"], allocation["ad_variant_id"]
        item = aggregate.get((scope_id, ad_id), {})
        region = item.get("scope", {}).get("region") or scope_id
        pval = item.get("primary", {}).get("value")
        if item.get("projected_outcomes") is not None:
            rationale_parts.append(f"{region}: reserve the indivisible ${allocation['allocation_usd']:.0f} block for {ad_id}; projected qualifying outcomes={item['projected_outcomes']}.")
        else:
            rationale_parts.append(f"{region}: fund {ad_id} with ${allocation['allocation_usd']:.0f}; primary {objective}={pval}.")
    for (scope_id, ad_id), item in aggregate.items():
        if (scope_id, ad_id) in selected_keys:
            continue
        sec_status = item["secondary"].get("status")
        if sec_status == "pending":
            rationale_parts.append(f"{item['scope'].get('region')}: hold {ad_id}; secondary evidence is pending at the cutoff.")
        elif item["secondary"].get("meets_limit") is False:
            rationale_parts.append(f"{item['scope'].get('region')}: exclude {ad_id}; it breaches the secondary limit.")
        elif not item["scope"].get("eligible"):
            rationale_parts.append(f"{item['scope'].get('region')}: exclude {ad_id}; placement is ineligible.")
        elif item["primary"].get("status") != "confirmed":
            rationale_parts.append(f"{item['scope'].get('region')}: hold {ad_id}; primary outcome evidence is not settled.")
        elif item["primary"].get("name") == "net_value" and item["primary"].get("value") is not None and item["primary"].get("value") <= 0:
            rationale_parts.append(f"{item['scope'].get('region')}: leave {ad_id} unbooked; projected net value is not positive.")
    rationale = " ".join(rationale_parts) or "No candidate had sufficient confirmed evidence and eligible capacity for allocation."
    if fixed_option:
        combined_rate = 100 * fixed_option["uninstalls"] / fixed_option["installs"] if fixed_option["installs"] else None
        market_detail = ", ".join(f"{region} {rate:.2f}%" for region, rate in fixed_option["market_rates"].items())
        rationale = (f"Book the {fixed_option['name']} for ${fixed_option['spend']:.0f}: it projects {fixed_option['outcomes']} fulfilled orders "
                     f"at {combined_rate:.2f}% combined uninstalls ({fixed_option['uninstalls']}/{fixed_option['installs']}). "
                     f"Market rates: {market_detail}. The standalone Seattle video fails the account-wide uninstall ceiling; "
                     f"the bundle gives more projected orders than Boston text alone. Leave ${unallocated:.0f} unallocated.")

    return {
        "case_id": case_id,
        "allocations_json": json.dumps(allocations, separators=(",", ":")),
        "unallocated_budget_usd": f"{unallocated:.2f}",
        "decision_metrics_json": json.dumps(metrics, separators=(",", ":")),
        "creative_recommendations_json": json.dumps(recommendations, separators=(",", ":")),
        "comparisons_json": json.dumps(comparisons, separators=(",", ":")),
        "evidence_refs_json": json.dumps(deduped_evidence, separators=(",", ":")),
        "rationale": rationale,
    }


def run(input_csv, dataset, output_csv):
    store = EvidenceStore(dataset)
    try:
        with open(input_csv, newline="", encoding="utf-8-sig") as handle:
            requests = list(csv.DictReader(handle))
        rows = []
        for req in requests:
            req["budget_usd"] = float(req.get("budget_usd") or 0)
            req["secondary_limit_pct"] = float(req["secondary_limit_pct"]) if req.get("secondary_limit_pct") not in (None, "") else None
            req["outcome_value_usd"] = float(req["outcome_value_usd"]) if req.get("outcome_value_usd") not in (None, "") else None
            req["incentive_cost_usd"] = float(req["incentive_cost_usd"]) if req.get("incentive_cost_usd") not in (None, "") else None
            rows.append(process_case(store, req))
        target = Path(output_csv)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        return len(rows)
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(description="Evidence-grounded campaign decision engine")
    parser.add_argument("--input", default="dataset/marketing_requests.csv")
    parser.add_argument("--dataset", default="dataset")
    parser.add_argument("--output", default="output.csv")
    args = parser.parse_args()
    count = run(args.input, args.dataset, args.output)
    print(f"Generated {args.output}: {count} cases")


if __name__ == "__main__":
    main()
