# GridCase Proof Debugger (1000x): Counterfactual Receipt & Hour-Removal Collapse Engine

## What this tier delivers
Extends the 100x proof graph with a deterministic counterfactual sensitivity engine that proves **which answers collapse** when a receipt or an hour is removed, before a case or PM answer ever ships.

- **Receipt ablation & Minimum Witness Sets (`ablate`):** Runs leave-one-out and pairwise receipt removal across the exact `gridcase` falsifier DSL, confidence ranker, `consequence_of` deferral chain, and claim verifier. Identifies **keystone receipts** (removing them flips `top_hypothesis`, compromises `D0_DATA_PROBLEM`, or collapses claims), **redundant receipts**, emergent pair collapses, and the exact **Minimum Witness Set**.
- **Hour-removal & collector-outage counterfactuals (`hour-collapse`):** Re-aggregates `data.coverage`, `kpi.compare`, and `by.*` breakdowns from hourly slices with fresh SHA-256 `receipt_id`s. For each hour, tests both:
  1. **Trade removal (`drop_trades`):** Detects single hours whose removal flips `top_hypothesis` (e.g., `D1_ONE_MARKET -> D6_BROAD_BASED` when `top_share` crosses `0.50`) or pushes published claim figures outside `+/-1%` verifier tolerance.
  2. **Collector outage (`collector_outage`):** Injects a 60-minute gap to verify `D0_DATA_PROBLEM` preempts the verdict to tier 0 on every hour.
- **Analytic stability radius:** Computes the exact leaf-field delta required to flip every falsifier atom (`by.market.top_share < 0.5`, `by.category.top_share < 0.6`, etc.).
- **Hard rules preserved:** Zero new KPIs, drivers, actions, or data sources; refuses plans that violate D0-first.

## Usage
```bash
bash check.sh
python3 -m proof_debugger demo
python3 -m proof_debugger ablate path/to/case.json --max-subset 2
python3 -m proof_debugger hour-collapse path/to/hourly_case.json --fail-on-verdict-flip
python3 -m proof_debugger trace path/to/case.json --strict
```

## Exact repo integration (`kmadhok/gridcase`)
- Add `proof_debugger/counterfactual.py` under `gridcase/explain/counterfactual.py` and populate `hourly_slices` from existing semantic-layer queries (`gridcase/tools/series.py` at `grain="hour"` over the case window, zero new SQL or KPIs).
- Expose `gridcase cases fragility CASE_ID` in `gridcase/cli.py` and a fragility badge on the case card in `web/src/views/` showing keystone receipts and single-hour flip sensitivity (and tie directly into `gridcase/memory/retractions.py` outage impact checks).

## Numeric goal vs measured proof
- **Goal (1000x):** Exact leave-one-out + pairwise receipt ablation, exact Minimum Witness Set computation, exact per-hour trade-removal + outage collapse map, and analytic falsifier-boundary distances in <100 ms.
- **Measured (`bash check.sh`):** 13/13 unit tests pass (7 from 100x + 6 counterfactual); dropping `by.market` flips `D1_ONE_MARKET -> D2_ONE_CATEGORY` and collapses 1 claim; dropping `data.coverage` compromises D0 clearance; Minimum Witness Set trims a 5-receipt case to its exact 3-receipt core; on the 6-hour fragile case, dropping `2026-10-10T12:00:00` flips `D1_ONE_MARKET -> D6_BROAD_BASED` (`top_share: 0.623 -> 0.427`) while collector outage triggers `D0_DATA_PROBLEM` on 6/6 hours; runs in ~0.25 s.

## Gaps
- Hour-removal re-aggregation covers additive KPIs (`volume_usd`, `trades`, internal sums); non-additive distinct-wallet KPIs (`active_traders`, `new_traders`) require DuckDB replay through `gridcase/semantic/kpis.py` rather than pure sum subtraction.
- Does not yet automatically construct and minimize tiny distinguishing regression cases (delivered in `10000x`).
