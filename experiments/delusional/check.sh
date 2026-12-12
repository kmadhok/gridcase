#!/usr/bin/env bash
set -euo pipefail

echo "[10000x] Running unit tests (100x trace + 1000x counterfactual + 10000x synthesis/ddmin)..."
python3 -m unittest discover -s tests -v

echo ""
echo "[10000x] Verifying CLI synthesis, user-JSON ddmin minimization, suite export, and failure gates..."
TMPDIR="$(mktemp -d)"
trap 'rm -rf "$TMPDIR"' EXIT

python3 - <<PY
import json
from pathlib import Path
from proof_debugger.fixtures import make_bloated_24h_fragile_case, make_resilient_hourly_case
td = Path("$TMPDIR")
(td / "bloated_24h.json").write_text(json.dumps(make_bloated_24h_fragile_case().to_dict()))
(td / "resilient.json").write_text(json.dumps(make_resilient_hourly_case().to_dict()))
PY

# 1. Minimize user-provided 24h JSON -> tiny 1-minimal witness JSON
python3 -m proof_debugger minimize "$TMPDIR/bloated_24h.json" --out "$TMPDIR/minimized.json" >/dev/null
# 2. Minimized fixture itself must pass 100x --strict AND fail 1000x --fail-on-verdict-flip!
python3 -m proof_debugger trace "$TMPDIR/minimized.json" --strict >/dev/null
if python3 -m proof_debugger hour-collapse "$TMPDIR/minimized.json" --fail-on-verdict-flip >/dev/null 2>&1; then
  echo "FAIL: minimized hour-collapse witness should trigger --fail-on-verdict-flip" >&2; exit 1
fi
# 3. Compile full distinguishing regression suite and EXECUTE the generated Python tests!
python3 -m proof_debugger export-suite --input-hourly "$TMPDIR/bloated_24h.json" --out "$TMPDIR/test_generated.py"
PYTHONPATH=. python3 "$TMPDIR/test_generated.py" -v

# 4. Failure assertions: invented driver (no new drivers!), identical pair, resilient minimize MUST exit nonzero
if python3 -m proof_debugger synthesize --boundary D9_INVENTED D1_ONE_MARKET >/dev/null 2>&1; then
  echo "FAIL: invented driver must be rejected" >&2; exit 1
fi
if python3 -m proof_debugger synthesize --boundary D1_ONE_MARKET D1_ONE_MARKET >/dev/null 2>&1; then
  echo "FAIL: identical driver pair must be rejected" >&2; exit 1
fi
if python3 -m proof_debugger minimize "$TMPDIR/resilient.json" >/dev/null 2>&1; then
  echo "FAIL: resilient case with no verdict flip should fail minimize" >&2; exit 1
fi
echo "OK: all synthesis, ddmin, compiled-suite, and failure assertions verified."

echo ""
echo "[10000x] Demonstration (Boundary Pairs + Policy Diffs + 24h -> 2h ddmin Witness):"
python3 -m proof_debugger demo
