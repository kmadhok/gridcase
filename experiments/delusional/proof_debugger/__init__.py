"""GridCase Governed Proof Debugger (1000x tier): Proof Graphs + Counterfactual Collapse."""

from .core import (
    CaseBundle,
    Claim,
    Conclusion,
    EvaluatedCase,
    HypothesisVerdict,
    InvestigationPlan,
    Receipt,
    ToolStep,
    compute_receipt_id,
    evaluate_and_rank,
    validate_plan,
    verify_claims_legacy,
)
from .counterfactual import (
    HourCollapseReport,
    ReceiptAblationReport,
    ablate_receipts,
    analyze_hour_collapse,
    format_ablation_report,
    format_hour_collapse_report,
    rebuild_receipts_from_hours,
)
from .trace import ProofReport, format_proof_report, trace_case

__all__ = [
    "CaseBundle",
    "Claim",
    "Conclusion",
    "EvaluatedCase",
    "HourCollapseReport",
    "HypothesisVerdict",
    "InvestigationPlan",
    "ProofReport",
    "Receipt",
    "ReceiptAblationReport",
    "ToolStep",
    "ablate_receipts",
    "analyze_hour_collapse",
    "compute_receipt_id",
    "evaluate_and_rank",
    "format_ablation_report",
    "format_hour_collapse_report",
    "format_proof_report",
    "rebuild_receipts_from_hours",
    "trace_case",
    "validate_plan",
    "verify_claims_legacy",
]
