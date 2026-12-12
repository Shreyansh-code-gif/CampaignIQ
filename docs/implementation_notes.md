# Implementation notes

## Evidence stores

The engine attaches the supplied SQLite evidence databases read-only in an in-memory SQLite connection. It uses delivery, scope, outcome, secondary metric, ad, ad-limit, A/B test, and video segment records.

## Cutoff handling

Primary and secondary reports are filtered against the request `as_of` date. The primary selector matches the exact requested event and `outcome` stage, excludes operational dashboard exports and open qualification reviews, and gives higher authority to signed replacements/reconciliations and final definitions. Secondary metrics preserve the distinction between measured zero and pending/null.

## Allocation

The engine ranks candidates according to the requested objective, applies a shared scope cap and ad-specific `max_spend_usd` cap, and treats `remaining_capacity == 0` as a hard stop. Positive `remaining_capacity` is not interpreted as a dollar amount. Secondary constraints must be passed before a candidate is selected. Campaign prompts that specify full-budget alternatives or signed indivisible blocks are handled by dedicated logic.

## Comparisons and creative recommendations

The engine reads cutoff-visible A/B test rows and reports arms, varied elements, held-fixed details, and outcome/secondary evidence. Proposed tests are emitted for requests that explicitly ask for a test. Creative recommendations are limited to supported prompt patterns and video-segment evidence.

## Known limitations

- This is a deterministic baseline, not a language-model agent.
- The supplied dataset archive contains media assets. The engine does not decode image/video pixels; it relies on ad metadata and recorded segment metrics.
- The automated evaluator checks integrity and allocation constraints, not hidden scoring, statistical significance, or every campaign-specific narrative.
- A matching allocation set on the 37-case sample is not evidence that all non-allocation fields or hidden cases are perfect.
