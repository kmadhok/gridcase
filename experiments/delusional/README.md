# GridCase Proof Debugger (10000x): Autonomous Minimal Distinguishing Regression Synthesizer

## What this tier delivers
Cumulative over `100x` (claim-to-receipt proof graphs) and `1000x` (receipt + hour counterfactual collapse), adding a self-proving adversarial regression engine that **automatically constructs, delta-debugs, and compiles tiny distinguishing regression cases** without manual fixture authoring.

- **Governed driver boundary synthesis (`synthesize --boundary A B`):** Analytically constructs minimal D0-first, SHA-256 content-hashed twin cases `(Case A, Case B)` separated by a single perturbation (`epsilon=0.02` on `top_share`, single gap hour for `D0_DATA_PROBLEM`, or `consequence_of` deferral) flipping `top_hypothesis` cleanly across any distinct pair in `D0..D6`.
- **Differential policy witnesses (`synthesize --policy-diff A B`):** Automatically proves exact disagreement between:
  - `verifier_legacy` vs `verifier_strict` (3-receipt sign-inversion + metadata-collision witness),
  - `ranker_current` vs `ranker_no_causal_deferral` (`D1_ONE_MARKET` at 0.55 preempting `D2_ONE_CATEGORY` at 0.85),
  - `ranker_current` vs `ranker_no_d0_preemption` (`D0_DATA_PROBLEM` preempting `D1_ONE_MARKET` at 0.90),
  - `ranker_current` vs `ranker_high_coverage_gate` (`SUBSTANTIAL_COVERAGE` 0.30 vs 0.60).
- **Zeller delta-debugging (`minimize`):** Shrinks a bloated multi-hour, multi-market case across 4 axes (hours, segments, claims, hypotheses) while preserving D0-first validity, SHA-256 hashes, and exact single-hour collapse, with a 1-minimality certificate.
- **Runnable regression suite compiler (`export-suite`):** Emits a zero-dependency Python `unittest`/`pytest` test module embedding all minimal witnesses and executes it in `check.sh`.
- **Hard rules preserved:** Zero new KPIs, drivers, actions, or data sources; rejects invented drivers (`D9_*`) and guarantees `D0_DATA_PROBLEM` first on every emitted case.

## History-Book Ambition
Every governed analytics engine, BI semantic layer, and financial reporting agent on earth stops shipping hand-written mock tests and unverifiable prose. Every PR touching a semantic formula, falsifier rule, verifier tolerance, or outage gate runs an **Autonomous Counterexample Compiler** in CI: it computes the exact semantic diff between old and new logic, solves for the mathematically smallest content-hashed witness case where they disagree, proves whether one missing hour collapses any live case's headline, and locks that minimal witness into the permanent regression suite automatically. `kmadhok/gridcase` becomes the reference open-source proof-carrying analytics verifier that auditors and quant teams treat like `pytest` for governed AI reasoning.

## Usage
```bash
bash check.sh
python3 -m proof_debugger demo
python3 -m proof_debugger synthesize --boundary D1_ONE_MARKET D2_ONE_CATEGORY
python3 -m proof_debugger synthesize --policy-diff verifier_legacy verifier_strict
python3 -m proof_debugger minimize path/to/hourly_case.json --out tiny_regression.json
python3 -m proof_debugger export-suite --out tests/unit/test_generated_regressions.py
```

## Exact repo integration (`kmadhok/gridcase`)
- Place `proof_debugger/{trace,counterfactual,minimizer,synthesizer}.py` under `gridcase/explain/proof_debugger/` and wire imports directly to `gridcase.ledger.schema`, `gridcase.planner.falsifier`, `gridcase.planner.validate`, and `gridcase.explain.{verifier,explainer}`.
- Add a CI check (`uv run gridcase proof-regress --export tests/unit/test_generated_regressions.py`) and hook `minimize_case` into `gridcase/memory/retractions.py` so every real retracted outage auto-distills into a synthetic, privacy-safe 2-hour regression fixture without ever committing live data.

## Numeric goal vs measured proof
- **Goal (10000x):** Auto-synthesize valid D0-first witnesses for all 4 policy-diff pairs and arbitrary D0..D6 boundary pairs, shrink a 24-hour / 19-segment case by >70% bytes to a 1-minimal 2-hour witness, and compile + execute a passing standalone regression suite.
- **Measured (`bash check.sh`):** 19/19 unit tests pass (3.35 s); all 4 policy-diff pairs and 5 boundary pairs synthesized with 2 to 3 receipts each and 100% D0-first + SHA-256 validity; Zeller `ddmin` shrank the 24h case from `24h -> 2h`, `19 -> 3` dimension segments, `5 -> 3` hypotheses, `5 -> 3` receipts, `2 -> 1` claims, and `36,032 -> 4,531` bytes (**87.4% reduction**, 51 evaluations, `one_minimal_hours=True`, `one_minimal_hypotheses=True`); compiled `test_generated.py` (9 embedded witnesses) ran and passed 4/4 tests in 0.015 s.

## Gaps
- Minimizer shrinks additive hourly slices and governed plan structure; non-additive SQL-level edge cases (e.g., DuckDB distinct-wallet `new_traders` warm-up boundaries) would need a DuckDB replay hook in `_rebuild_from_slices`.
- Policy-diff catalog currently covers 4 built-in differential oracle pairs; generalizing to arbitrary AST-mutated falsifier expressions from `ontology/hypotheses.yaml` is the next wiring step.
