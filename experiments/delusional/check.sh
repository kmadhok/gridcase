#!/usr/bin/env bash
set -euo pipefail

echo "[100x] Running unit tests..."
python3 -m unittest discover -s tests -v

echo ""
echo "[100x] Verifying CLI on user-provided synthetic JSON inputs (pass + failure exit codes)..."
TMPDIR="$(mktemp -d)"
trap 'rm -rf "$TMPDIR"' EXIT

python3 - <<PY
import json
from pathlib import Path
from proof_debugger.fixtures import (
    make_clean_sports_case,
    make_tampered_receipt_case,
    make_d0_violation_case,
    make_verifier_blindspot_case,
    make_ask_answer_fixture,
)
td = Path("$TMPDIR")
(td / "clean.json").write_text(json.dumps(make_clean_sports_case().to_dict()))
(td / "tampered.json").write_text(json.dumps(make_tampered_receipt_case().to_dict()))
(td / "d0_bad.json").write_text(json.dumps(make_d0_violation_case().to_dict()))
(td / "blindspot.json").write_text(json.dumps(make_verifier_blindspot_case().to_dict()))
(td / "ask.json").write_text(json.dumps(make_ask_answer_fixture()))
PY

# 1. Clean case passes --strict
python3 -m proof_debugger trace "$TMPDIR/clean.json" --strict >/dev/null
# 2. Ask-answer fixture with 8-char prefixes passes --strict
python3 -m proof_debugger trace "$TMPDIR/ask.json" --strict --drop-uncited-numbers >/dev/null
# 3. Failure assertions: tampered receipt, D0-not-first, and verifier blindspot MUST exit nonzero under --strict
if python3 -m proof_debugger trace "$TMPDIR/tampered.json" --strict >/dev/null 2>&1; then
  echo "FAIL: tampered receipt should fail --strict" >&2; exit 1
fi
if python3 -m proof_debugger trace "$TMPDIR/d0_bad.json" --strict >/dev/null 2>&1; then
  echo "FAIL: D0-not-first plan should fail --strict" >&2; exit 1
fi
if python3 -m proof_debugger trace "$TMPDIR/blindspot.json" --strict >/dev/null 2>&1; then
  echo "FAIL: verifier blindspot should fail --strict" >&2; exit 1
fi
echo "OK: all strict pass/fail assertions verified."

echo ""
echo "[100x] Demonstration (Clean Proof Tree + Verifier Blind-Spot Detection):"
python3 -m proof_debugger trace "$TMPDIR/clean.json"
echo ""
python3 -m proof_debugger trace "$TMPDIR/blindspot.json" || true
