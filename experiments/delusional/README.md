# GridCase Proof Debugger (100x): Exact Claim-to-Receipt Proof Graphs

## What this tier delivers
Replaces binary pass/fail regex checking (`gridcase/explain/verifier.py`) with a deterministic, token-level forensic proof graph over governed `CaseRecord`, `Receipt`, `Conclusion`, and `Answer` JSON snapshots.

- **Exact witness paths:** Maps every numeric token in every `Claim` to its exact `(receipt_id, json_path, match_kind, rel_error)` while mirroring `DATE_LIKE`, `SCALE`, `TOLERANCE=0.01`, label stripping (`$100-1k`, `$1k+`), and 8-char prefix resolution (`resolve_citations`).
- **Silent verifier blind-spot detection:** Catches two real bugs that pass `gridcase/explain/verifier.py` verbatim: sign inversions (`"rose 42%"` matching `pct_change = -42.0`) and metadata collisions (`"jumped 7%"` matching `baseline_days_used = 7`).
- **Cryptographic + governance audit:** Recomputes SHA-256 `Receipt.compute_id` hashes to detect tampered receipts, validates D0-first plan rules (`E_NO_DATA_CHECK`, `E_DATA_CHECK_NOT_FIRST`, `E_TOO_FEW_HYP`, `E_UNFALSIFIABLE`), and traces D0..D6 falsifier AST leaves, logistic confidence, and `consequence_of` causal deferrals.
- **Zero new KPIs, drivers, actions, or data sources:** Strictly mirrors `ontology/hypotheses.yaml` (D0..D6) and `ontology/priors.yaml`.

## Usage
```bash
bash check.sh
python3 -m proof_debugger demo
python3 -m proof_debugger trace path/to/case_or_ask_fixture.json --strict --drop-uncited-numbers
python3 -m proof_debugger trace path/to/case.json --answer path/to/answer.json --json
```

## Exact repo integration (`kmadhok/gridcase`)
- Drop `proof_debugger/trace.py` next to `gridcase/explain/verifier.py` and replace the stdlib mirror imports in `core.py` with direct imports from `gridcase.ledger.schema.Receipt`, `gridcase.explain.schema`, `gridcase.planner.falsifier`, `gridcase.planner.validate`, and `gridcase.explain.explainer`.
- Wire `trace_case()` into `gridcase/cli.py` (`gridcase cases trace CASE_ID`) and `gridcase/server/app.py` (`GET /api/cases/{case_id}/proof`) so the web case viewer links every prose number to its exact receipt field path.

## Numeric goal vs measured proof
- **Goal (100x):** 100% token-to-JSONPath witness resolution on governed cases, 100% detection of tampered SHA-256 receipts, D0-order violations, sign inversions, and metadata collisions in <50 ms with zero external deps.
- **Measured (`bash check.sh`):** 7/7 unit tests pass; 100% of numeric tokens traced to exact JSON paths (`output.pct_change`, `output.now`, `output.expected`, `output.top_share (*100%)`); 2/2 legacy-passing blind-spot claims caught under `--strict`; tampered receipt and D0-not-first plan exit nonzero; runs in <0.1 s using Python stdlib only.

## Gaps
- Sign-polarity detection uses clause-local lexical heuristics and can miss complex double negatives (`"did not fail to decline"`).
- Does not yet simulate removing receipts or hours to measure answer collapse (delivered in `1000x`) or auto-synthesize minimal regression fixtures (delivered in `10000x`).
