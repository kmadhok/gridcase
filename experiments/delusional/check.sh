#!/usr/bin/env bash
set -euo pipefail

echo "[1000x] Running unit tests (100x proof trace + 1000x counterfactual collapse)..."
python3 -m unittest discover -s tests -v

echo ""
echo "[1000x] Verifying CLI pass/fail gates on user-provided JSON inputs..."
TMPDIR="$(mktemp -d)"
trap 'rm -rf "$TMPDIR"' EXIT

python3 - <<PY
import json
from pathlib import Path
from proof_debugger.fixtures import (
    make_clean_sports_case,
    make_d0_violation_case,
    make_fragile_hourly_case,
    make_resilient_hourly_case,
)
td = Path("$TMPDIR")
(td / "clean.json").write_text(json.dumps(make_clean_sports_case().to_dict()))
(td / "d0_bad.json").write_text(json.dumps(make_d0_violation_case().to_dict()))
(td / "fragile.json").write_text(json.dumps(make_fragile_hourly_case().to_dict()))
(td / "resilient.json").write_text(json.dumps(make_resilient_hourly_case().to_dict()))
PY

# 1. Resilient case passes --fail-on-verdict-flip
python3 -m proof_debugger hour-collapse "$TMPDIR/resilient.json" --fail-on-verdict-flip >/dev/null
# 2. Fragile case MUST fail --fail-on-verdict-flip (exit 1)
if python3 -m proof_debugger hour-collapse "$TMPDIR/fragile.json" --fail-on-verdict-flip >/dev/null 2>&1; then
  echo "FAIL: fragile hourly case should trigger --fail-on-verdict-flip" >&2; exit 1
fi
# 3. Case without hourly_slices MUST fail hour-collapse (exit nonzero)
if python3 -m proof_debugger hour-collapse "$TMPDIR/clean.json" >/dev/null 2>&1; then
  echo "FAIL: missing hourly_slices should exit nonzero" >&2; exit 1
fi
# 4. D0-not-first plan MUST fail ablate (exit nonzero)
if python3 -m proof_debugger ablate "$TMPDIR/d0_bad.json" >/dev/null 2>&1; then
  echo "FAIL: D0-not-first plan should fail ablate" >&2; exit 1
fi
echo "OK: all counterfactual pass/fail assertions verified."

echo ""
echo "[1000x] Demonstration (Receipt Ablation + Fragile vs Resilient Hour Collapse):"
python3 -m proof_debugger demo
