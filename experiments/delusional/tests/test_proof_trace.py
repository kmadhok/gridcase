"""Unit tests for 100x Claim-to-Receipt Proof Graph & Forensic Grounding Debugger."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from proof_debugger.cli import main as cli_main
from proof_debugger.core import (
    CaseBundle,
    Claim,
    Conclusion,
    Receipt,
    verify_claims_legacy,
)
from proof_debugger.fixtures import (
    make_ask_answer_fixture,
    make_clean_sports_case,
    make_d0_violation_case,
    make_tampered_receipt_case,
    make_verifier_blindspot_case,
)
from proof_debugger.trace import trace_case


class ProofTraceTests(unittest.TestCase):
    def test_clean_case_passes_legacy_and_strict_and_traces_paths(self) -> None:
        case = make_clean_sports_case()
        rep = trace_case(case)
        self.assertTrue(rep.legacy_pass)
        self.assertTrue(rep.strict_pass)
        self.assertEqual(rep.plan_errors, [])
        self.assertFalse(rep.verdict_drift)
        self.assertEqual(rep.derived_top_hypothesis, "D1_ONE_MARKET")
        # D2_ONE_CATEGORY must be deferred by D1_ONE_MARKET despite higher raw share (0.76 vs 0.62)
        d2 = next(d for d in rep.driver_proofs if d.hypothesis_id == "D2_ONE_CATEGORY")
        self.assertEqual(d2.deferred_by, ["D1_ONE_MARKET"])
        # Check exact JSON path tracing on claim 0 ("140%", "$48,000", "$20,000")
        c0 = rep.claim_proofs[0]
        paths = {t.raw: t.matches[0].witness.json_path for t in c0.tokens if t.matches}
        self.assertEqual(paths["140"], "output.pct_change")
        self.assertEqual(paths["48,000"], "output.now")
        self.assertEqual(paths["20,000"], "output.expected")
        # Label stripping: "$100-1k" and "$1k+" in claim 3 must NOT appear as numeric claims
        c3_raws = [t.raw for t in rep.claim_proofs[3].tokens]
        self.assertEqual(c3_raws, ["55", "30"])

    def test_tampered_receipt_caught_by_sha256_integrity_check(self) -> None:
        case = make_tampered_receipt_case()
        rep = trace_case(case)
        self.assertFalse(rep.strict_pass)
        bad = [a for a in rep.receipt_audits if not a.hash_valid]
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0].tool, "by.market")

    def test_d0_not_first_rejected_by_plan_validator(self) -> None:
        case = make_d0_violation_case()
        rep = trace_case(case)
        self.assertFalse(rep.strict_pass)
        codes = {e.code for e in rep.plan_errors}
        self.assertIn("E_DATA_CHECK_NOT_FIRST", codes)

    def test_blindspot_passes_legacy_verifier_but_caught_by_strict_proof_debugger(self) -> None:
        case = make_verifier_blindspot_case()
        assert case.conclusion is not None
        kept, dropped = verify_claims_legacy(case.conclusion.claims, case.receipt_map())
        self.assertEqual(len(dropped), 0)
        self.assertEqual(len(kept), 2)

        rep = trace_case(case)
        self.assertTrue(rep.legacy_pass)
        self.assertFalse(rep.strict_pass)
        self.assertEqual(rep.summary["sign_inversions"], 1)
        self.assertEqual(rep.summary["metadata_collisions"], 1)
        self.assertEqual(rep.claim_proofs[0].status, "suspect_strict")
        self.assertEqual(rep.claim_proofs[1].status, "suspect_strict")

    def test_ask_answer_fixture_with_short_prefix_citations(self) -> None:
        raw = make_ask_answer_fixture()
        bundle = CaseBundle.from_dict(raw)
        rep = trace_case(bundle, drop_uncited_numbers=True)
        self.assertTrue(rep.legacy_pass)
        self.assertTrue(rep.strict_pass)
        self.assertEqual(len(rep.claim_proofs), 2)
        self.assertEqual(len(rep.claim_proofs[0].resolved_ids[0]), 24)

    def test_unsupported_number_and_uncited_number_rejection(self) -> None:
        case = make_clean_sports_case()
        bad_claims = [
            Claim(
                text="Volume jumped to $999,999 in one hour.",
                receipt_ids=[case.receipts[1].receipt_id],
                tier="governed",
            ),
            Claim(
                text="Uncited claim citing 42 trades.",
                receipt_ids=[],
                tier="derived",
            ),
            Claim(
                text="Cites nonexistent receipt 55.",
                receipt_ids=["deadbeef0000"],
                tier="governed",
            ),
        ]
        bad_case = CaseBundle(
            case_id="syn-bad-claims",
            entity=case.entity,
            metric=case.metric,
            as_of=case.as_of,
            plan=case.plan,
            conclusion=Conclusion(
                case_id="syn-bad-claims",
                top_hypothesis="D1_ONE_MARKET",
                ranked=[],
                claims=bad_claims,
            ),
            receipts=case.receipts,
            step_receipt_ids=case.step_receipt_ids,
        )
        rep = trace_case(bad_case, drop_uncited_numbers=True)
        self.assertFalse(rep.legacy_pass)
        self.assertEqual(
            [c.rejection_code for c in rep.claim_proofs],
            ["unsupported_number", "uncited_number", "unknown_receipt"],
        )

    def test_cli_accepts_user_json_and_fails_nonzero_on_strict_violations(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as td:
            p_clean = Path(td) / "clean.json"
            p_blind = Path(td) / "blind.json"
            p_clean.write_text(json.dumps(make_clean_sports_case().to_dict()), encoding="utf-8")
            p_blind.write_text(json.dumps(make_verifier_blindspot_case().to_dict()), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["trace", str(p_clean), "--strict", "--json"]), 0)
                self.assertEqual(cli_main(["trace", str(p_blind), "--json"]), 0)
                self.assertEqual(cli_main(["trace", str(p_blind), "--strict", "--json"]), 1)


if __name__ == "__main__":
    unittest.main()
