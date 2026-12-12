# Decision policy (deterministic; no LLM prompt is executed)

The submitted agent is a deterministic Python/SQLite decision engine. It does not call an LLM, external API, or paid model. This file documents the policy that governs decisions; it is not an executable model prompt.

1. Treat each request's `as_of` date as the evidence cutoff. Do not use reports first published after the cutoff or reports that settle after the cutoff.
2. Match the exact requested `success_event` and the `outcome` stage. Prefer authoritative signed replacement/reconciliation and final outcome definitions over snapshots. Exclude operational dashboard exports and open qualification reviews.
3. Keep confirmed numeric zero distinct from missing or pending evidence.
4. Evaluate each placement's eligibility, audience, market, channel, scope cap, ad-specific USD cap, and zero operational capacity.
5. Treat `max_spend_usd` as a dollar cap. `remaining_capacity` is a unit count, not a dollar amount; zero is a hard stop.
6. Apply the request's objective: minimize cost per outcome, maximize net value, or maximize confirmed outcomes. Include incentive cost in net-value calculations.
7. Apply secondary constraints using the specified operator and limit. Pending or unavailable evidence is not a pass.
8. Use completed A/B comparisons only when the arms and outcome evidence are cutoff-valid. Propose a test only when the request calls for one and the budget/deadline information supports it.
9. Ground creative recommendations in the request wording, ad copy, or recorded video-segment evidence. Do not invent visual claims about media assets.
10. Emit one output record per scored request and preserve the required eight-column CSV contract.
