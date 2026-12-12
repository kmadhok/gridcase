"""Core governed schemas, ontology, falsifier DSL, ranker, plan validator, and verifier.

Pure Python standard-library mirror of kmadhok/gridcase's governed primitives:
- gridcase/ledger/schema.py (Receipt + SHA-256 content hash)
- gridcase/explain/schema.py (Claim, HypothesisVerdict, Conclusion)
- gridcase/ask/schema.py (Answer)
- gridcase/planner/schema.py (ToolStep, InvestigationPlan)
- gridcase/planner/validate.py (D0-first, >=2 hypotheses, falsifiability, cycle check)
- gridcase/planner/falsifier.py (3-valued AST + clipped fuzzy margin)
- gridcase/explain/confidence.py (Beta-prior logistic + log coverage penalty)
- gridcase/explain/explainer.py (rank_hypotheses with D0 preemption + consequence_of)
- gridcase/explain/verifier.py (DATE_LIKE, NUMBER, SCALE, TOLERANCE=0.01, label stripping)
- ontology/hypotheses.yaml & ontology/priors.yaml (strictly D0..D6, zero new drivers/KPIs)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------- canonical JSON + Receipt


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_json_default)


def _json_default(o: Any) -> Any:
    if isinstance(o, tuple | set):
        return list(o)
    if hasattr(o, "to_dict"):
        return o.to_dict()
    raise TypeError(f"not serialisable: {type(o).__name__}")


def compute_receipt_id(
    tool: str, inputs: dict[str, Any], as_of: str, output: dict[str, Any]
) -> str:
    payload = canonical_json({"tool": tool, "inputs": inputs, "as_of": as_of, "output": output})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    tool: str
    inputs: dict[str, Any]
    as_of: str
    data_version: str | None
    output: dict[str, Any]
    effect_size: float | None = None
    runtime_ms: int = 0
    sql: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def build(
        cls,
        tool: str,
        inputs: dict[str, Any],
        as_of: str,
        output: dict[str, Any],
        data_version: str | None = None,
        effect_size: float | None = None,
        runtime_ms: int = 0,
        sql: list[dict[str, str]] | None = None,
    ) -> Receipt:
        inputs_norm = json.loads(canonical_json(inputs))
        rid = compute_receipt_id(tool, inputs_norm, as_of, output)
        return cls(
            receipt_id=rid,
            tool=tool,
            inputs=inputs_norm,
            as_of=as_of,
            data_version=data_version,
            output=output,
            effect_size=effect_size,
            runtime_ms=runtime_ms,
            sql=list(sql or []),
        )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Receipt:
        return cls(
            receipt_id=str(d["receipt_id"]),
            tool=str(d["tool"]),
            inputs=dict(d.get("inputs", {})),
            as_of=str(d["as_of"]),
            data_version=None if d.get("data_version") is None else str(d["data_version"]),
            output=dict(d.get("output", {})),
            effect_size=None if d.get("effect_size") is None else float(d["effect_size"]),
            runtime_ms=int(d.get("runtime_ms", 0)),
            sql=[dict(s) for s in d.get("sql", [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "tool": self.tool,
            "inputs": self.inputs,
            "as_of": self.as_of,
            "data_version": self.data_version,
            "output": self.output,
            "effect_size": self.effect_size,
            "runtime_ms": self.runtime_ms,
            "sql": self.sql,
        }

    def expected_id(self) -> str:
        inputs_norm = json.loads(canonical_json(self.inputs))
        return compute_receipt_id(self.tool, inputs_norm, self.as_of, self.output)

    def hash_valid(self) -> bool:
        return self.receipt_id == self.expected_id()


# --------------------------------------------------------------------------- Governed Schemas


@dataclass(frozen=True)
class Claim:
    text: str
    receipt_ids: list[str] = field(default_factory=list)
    tier: str = "derived"  # governed | derived | inferred

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Claim:
        return cls(
            text=str(d["text"]),
            receipt_ids=[str(x) for x in d.get("receipt_ids", [])],
            tier=str(d.get("tier", "derived")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "receipt_ids": list(self.receipt_ids), "tier": self.tier}


@dataclass(frozen=True)
class HypothesisVerdict:
    id: str
    status: str  # open | supported | refuted | confirmed | superseded
    confidence: float
    margin: float | None = None
    coverage: float | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HypothesisVerdict:
        return cls(
            id=str(d["id"]),
            status=str(d["status"]),
            confidence=float(d["confidence"]),
            margin=None if d.get("margin") is None else float(d["margin"]),
            coverage=None if d.get("coverage") is None else float(d["coverage"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "confidence": self.confidence,
            "margin": self.margin,
            "coverage": self.coverage,
        }


@dataclass(frozen=True)
class Conclusion:
    case_id: str
    top_hypothesis: str | None
    ranked: list[HypothesisVerdict]
    claims: list[Claim]
    caveats: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Conclusion:
        return cls(
            case_id=str(d["case_id"]),
            top_hypothesis=None if d.get("top_hypothesis") is None else str(d["top_hypothesis"]),
            ranked=[HypothesisVerdict.from_dict(x) for x in d.get("ranked", [])],
            claims=[Claim.from_dict(x) for x in d.get("claims", [])],
            caveats=[str(x) for x in d.get("caveats", [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "top_hypothesis": self.top_hypothesis,
            "ranked": [v.to_dict() for v in self.ranked],
            "claims": [c.to_dict() for c in self.claims],
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class ToolStep:
    step_id: str
    tool: str
    inputs: dict[str, Any]
    hypothesis_ids: list[str]
    depends_on: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ToolStep:
        return cls(
            step_id=str(d["step_id"]),
            tool=str(d["tool"]),
            inputs=dict(d.get("inputs", {})),
            hypothesis_ids=[str(x) for x in d.get("hypothesis_ids", [])],
            depends_on=[str(x) for x in d.get("depends_on", [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "tool": self.tool,
            "inputs": self.inputs,
            "hypothesis_ids": list(self.hypothesis_ids),
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True)
class InvestigationPlan:
    case_id: str
    as_of: str
    hypotheses: list[str]
    steps: list[ToolStep]
    budget_steps: int = 12
    source: str = "llm"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InvestigationPlan:
        return cls(
            case_id=str(d["case_id"]),
            as_of=str(d["as_of"]),
            hypotheses=[str(x) for x in d.get("hypotheses", [])],
            steps=[ToolStep.from_dict(s) for s in d.get("steps", [])],
            budget_steps=int(d.get("budget_steps", 12)),
            source=str(d.get("source", "llm")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "as_of": self.as_of,
            "hypotheses": list(self.hypotheses),
            "steps": [s.to_dict() for s in self.steps],
            "budget_steps": self.budget_steps,
            "source": self.source,
        }


@dataclass(frozen=True)
class CaseBundle:
    """Portable governed case snapshot matching gridcase CaseRecord JSON."""

    case_id: str
    entity: str
    metric: str
    as_of: str
    plan: InvestigationPlan | None
    conclusion: Conclusion | None
    receipts: list[Receipt]
    step_receipt_ids: dict[str, str] = field(default_factory=dict)
    hourly_slices: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> CaseBundle:
        # Also supports gridcase ask_answers fixture format ({rows: [{attempts, receipts}]})
        # or standalone answer bundle ({answer: {sentences}, receipts: [...]}).
        if "answer" in d and "conclusion" not in d:
            sentences = [Claim.from_dict(c) for c in d["answer"].get("sentences", [])]
            receipts = [Receipt.from_dict(r) for r in d.get("receipts", [])]
            as_of = receipts[0].as_of if receipts else str(d.get("as_of", "2026-10-10T14:20:00"))
            case_id = str(d.get("case_id", "ask-answer-bundle"))
            conclusion = Conclusion(
                case_id=case_id, top_hypothesis=None, ranked=[], claims=sentences, caveats=[]
            )
            return cls(
                case_id=case_id,
                entity=str(d.get("entity", "all")),
                metric=str(d.get("metric", "volume_usd")),
                as_of=as_of,
                plan=None,
                conclusion=conclusion,
                receipts=receipts,
                meta={"source_format": "ask_answer", "question": d.get("question")},
            )
        if "rows" in d and isinstance(d["rows"], list) and d["rows"] and "receipts" not in d:
            row = d["rows"][0]
            attempts = row.get("attempts", [])
            answer = attempts[-1]["answer"] if attempts else {"sentences": []}
            return cls.from_dict(
                {
                    "case_id": d.get("case_id", "ask-fixture-row-0"),
                    "question": row.get("question"),
                    "answer": answer,
                    "receipts": row.get("receipts", []),
                }
            )
        return cls(
            case_id=str(d["case_id"]),
            entity=str(d.get("entity", "all")),
            metric=str(d.get("metric", "volume_usd")),
            as_of=str(d["as_of"]),
            plan=InvestigationPlan.from_dict(d["plan"]) if d.get("plan") else None,
            conclusion=Conclusion.from_dict(d["conclusion"]) if d.get("conclusion") else None,
            receipts=[Receipt.from_dict(r) for r in d.get("receipts", [])],
            step_receipt_ids=dict(d.get("step_receipt_ids", {})),
            hourly_slices=[dict(h) for h in d.get("hourly_slices", [])],
            meta=dict(d.get("meta", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "entity": self.entity,
            "metric": self.metric,
            "as_of": self.as_of,
            "plan": self.plan.to_dict() if self.plan else None,
            "conclusion": self.conclusion.to_dict() if self.conclusion else None,
            "receipts": [r.to_dict() for r in self.receipts],
            "step_receipt_ids": dict(self.step_receipt_ids),
            "hourly_slices": list(self.hourly_slices),
            "meta": dict(self.meta),
        }

    def receipt_map(self) -> dict[str, Receipt]:
        return {r.receipt_id: r for r in self.receipts}


# --------------------------------------------------------------------------- Governed Ontology (exact mirror)

GOVERNED_KPIS: frozenset[str] = frozenset(
    {
        "volume_usd",
        "trades",
        "active_traders",
        "new_traders",
        "markets_traded",
        "new_markets",
        "avg_trade_usd",
        "returning_share",
        "trades_per_trader",
        "whale_share",
        "sure_thing_share",
        "buy_share",
        "longshot_share",
        "recurring_share",
        "volume_share",
        "odds_flips",
        "whale_count",
        "top_market_share",
    }
)

GOVERNED_DIMENSIONS: dict[str, tuple[str, ...] | None] = {
    "category": (
        "Sports",
        "Politics",
        "Crypto",
        "Culture",
        "Economy & Finance",
        "Tech & Science",
        "Weather",
        "Other",
    ),
    "market": None,
    "size_band": ("under $10", "$10-100", "$100-1k", "$1k+"),
    "trader_type": ("new", "returning"),
    "side": ("buy", "sell"),
    "odds_band": ("longshot", "toss-up", "favourite"),
    "market_kind": ("event", "recurring"),
    "outcome": None,
    "first_seen_day": None,
}

BREAKDOWNS: dict[str, str] = {
    "by.market": "market",
    "by.category": "category",
    "by.size": "size_band",
    "by.trader": "trader_type",
    "by.odds": "odds_band",
    "by.kind": "market_kind",
}

PLANNER_TOOL_NAMES: frozenset[str] = frozenset({"kpi.compare", "data.coverage", *BREAKDOWNS})
ALL_TOOL_NAMES: frozenset[str] = frozenset(
    {
        *PLANNER_TOOL_NAMES,
        "kpi.series",
        "digest.totals",
        "digest.share_shift",
        "digest.movers",
        "digest.swings",
        "digest.by_day",
        "digest.period",
    }
)


@dataclass(frozen=True)
class Prior:
    a: float
    b: float

    def mean(self) -> float:
        return self.a / (self.a + self.b)


@dataclass(frozen=True)
class HypothesisTemplate:
    id: str
    mechanism: str
    falsifier: str
    prior: Prior
    mandatory: bool = False
    explains: str | None = None
    consequence_of: tuple[str, ...] = ()
    default_tool: str = ""


# Exact mirror of ontology/hypotheses.yaml and ontology/priors.yaml (no new drivers!)
HYPOTHESIS_TEMPLATES: dict[str, HypothesisTemplate] = {
    "D0_DATA_PROBLEM": HypothesisTemplate(
        id="D0_DATA_PROBLEM",
        mechanism="The movement is an artefact of our data, not of trading.",
        falsifier="data.coverage.complete == 1",
        prior=Prior(1.0, 9.0),
        mandatory=True,
        explains=None,
        consequence_of=(),
        default_tool="data.coverage",
    ),
    "D1_ONE_MARKET": HypothesisTemplate(
        id="D1_ONE_MARKET",
        mechanism="One market accounts for most of the change.",
        falsifier="by.market.top_share < 0.5",
        prior=Prior(4.0, 6.0),
        mandatory=False,
        explains="by.market.top_change",
        consequence_of=(),
        default_tool="by.market",
    ),
    "D2_ONE_CATEGORY": HypothesisTemplate(
        id="D2_ONE_CATEGORY",
        mechanism="One category accounts for most of the change.",
        falsifier="by.category.top_share < 0.6",
        prior=Prior(3.0, 7.0),
        mandatory=False,
        explains="by.category.top_change",
        consequence_of=("D1_ONE_MARKET",),
        default_tool="by.category",
    ),
    "D3_NEW_TRADERS": HypothesisTemplate(
        id="D3_NEW_TRADERS",
        mechanism="Traders new to Polymarket drive the change.",
        falsifier="by.trader.top_segment != 'new' or by.trader.top_share < 0.5",
        prior=Prior(2.0, 8.0),
        mandatory=False,
        explains="by.trader.top_change",
        consequence_of=(),
        default_tool="by.trader",
    ),
    "D4_WHALES": HypothesisTemplate(
        id="D4_WHALES",
        mechanism="A few large trades ($1k and up) drive the change.",
        falsifier="by.size.top_segment != '$1k+' or by.size.top_share < 0.5",
        prior=Prior(3.0, 7.0),
        mandatory=False,
        explains="by.size.top_change",
        consequence_of=(),
        default_tool="by.size",
    ),
    "D5_LONGSHOTS": HypothesisTemplate(
        id="D5_LONGSHOTS",
        mechanism="Bets on long shots (outcomes priced under 20%) drive the change.",
        falsifier="by.odds.top_segment != 'longshot' or by.odds.top_share < 0.5",
        prior=Prior(1.5, 8.5),
        mandatory=False,
        explains="by.odds.top_change",
        consequence_of=(),
        default_tool="by.odds",
    ),
    "D6_BROAD_BASED": HypothesisTemplate(
        id="D6_BROAD_BASED",
        mechanism="The change is spread across many markets rather than driven by one.",
        falsifier="by.market.top_share >= 0.5",
        prior=Prior(3.0, 7.0),
        mandatory=False,
        explains=None,
        consequence_of=("D2_ONE_CATEGORY", "D3_NEW_TRADERS", "D4_WHALES", "D5_LONGSHOTS"),
        default_tool="by.market",
    ),
}

MANDATORY_IDS: tuple[str, ...] = ("D0_DATA_PROBLEM",)


# --------------------------------------------------------------------------- Falsifier DSL (exact mirror)

TOKEN = re.compile(
    r"\s*(?:(?P<num>-?\d+\.\d+|-?\d+)|(?P<str>'[^']*')|(?P<path>[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)+)"
    r"|(?P<kw>and|or|not)\b|(?P<op><=|>=|==|!=|<|>)|(?P<par>[()]))"
)
MARGIN_CLIP = 2.0


class FalsifierError(ValueError):
    pass


@dataclass(frozen=True)
class Cmp:
    path: str
    op: str
    value: float | str


@dataclass(frozen=True)
class Not:
    operand: Rule


@dataclass(frozen=True)
class And:
    parts: tuple[Rule, ...]


@dataclass(frozen=True)
class Or:
    parts: tuple[Rule, ...]


Rule = Cmp | Not | And | Or


def _tokenize(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        m = TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise FalsifierError(f"bad token at {pos}: {text[pos : pos + 12]!r}")
        kind = m.lastgroup or ""
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, toks: list[tuple[str, str]]) -> None:
        self.t, self.i = toks, 0

    def peek(self) -> tuple[str, str] | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def expr(self) -> Rule:
        parts = [self.and_e()]
        while self.peek() == ("kw", "or"):
            self.i += 1
            parts.append(self.and_e())
        return parts[0] if len(parts) == 1 else Or(tuple(parts))

    def and_e(self) -> Rule:
        parts = [self.not_e()]
        while self.peek() == ("kw", "and"):
            self.i += 1
            parts.append(self.not_e())
        return parts[0] if len(parts) == 1 else And(tuple(parts))

    def not_e(self) -> Rule:
        if self.peek() == ("kw", "not"):
            self.i += 1
            return Not(self.not_e())
        return self.atom()

    def atom(self) -> Rule:
        tok = self.peek()
        if tok is None:
            raise FalsifierError("unexpected end")
        if tok == ("par", "("):
            self.i += 1
            node = self.expr()
            if self.peek() != ("par", ")"):
                raise FalsifierError("missing )")
            self.i += 1
            return node
        if tok[0] != "path":
            raise FalsifierError(f"expected tool.output path, got {tok[1]!r}")
        self.i += 1
        op = self.peek()
        if op is None or op[0] != "op":
            raise FalsifierError("expected comparison operator")
        self.i += 1
        val = self.peek()
        if val is None or val[0] not in ("num", "str"):
            raise FalsifierError("expected number or 'string'")
        self.i += 1
        value: float | str = float(val[1]) if val[0] == "num" else val[1][1:-1]
        return Cmp(tok[1], op[1], value)


def parse_falsifier(text: str) -> Rule:
    p = _Parser(_tokenize(text))
    rule = p.expr()
    if p.peek() is not None:
        raise FalsifierError(f"trailing input: {p.peek()!r}")
    return rule


def falsifier_tools(rule: Rule) -> set[str]:
    if isinstance(rule, Cmp):
        return {".".join(rule.path.split(".")[:2])}
    if isinstance(rule, Not):
        return falsifier_tools(rule.operand)
    return set().union(*(falsifier_tools(p) for p in rule.parts))


def lookup_path(outputs: dict[str, Any], path: str) -> Any:
    parts = path.split(".")
    tool = ".".join(parts[:2])
    node: Any = outputs.get(tool)
    for key in parts[2:]:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _cmp_eval(left: Any, op: str, right: float | str) -> bool | None:
    if left is None:
        return None
    if isinstance(right, str) or isinstance(left, str):
        if op not in ("==", "!="):
            return None
        return (str(left) == right) if op == "==" else (str(left) != right)
    try:
        lv = float(left)
    except (TypeError, ValueError):
        return None
    return {
        "<": lv < right,
        "<=": lv <= right,
        ">": lv > right,
        ">=": lv >= right,
        "==": lv == right,
        "!=": lv != right,
    }[op]


def eval_falsifier(rule: Rule, outputs: dict[str, Any]) -> bool | None:
    if isinstance(rule, Cmp):
        return _cmp_eval(lookup_path(outputs, rule.path), rule.op, rule.value)
    if isinstance(rule, Not):
        v = eval_falsifier(rule.operand, outputs)
        return None if v is None else not v
    vals = [eval_falsifier(p, outputs) for p in rule.parts]
    if isinstance(rule, And):
        if any(v is False for v in vals):
            return False
        return None if any(v is None for v in vals) else True
    if any(v is True for v in vals):
        return True
    return None if any(v is None for v in vals) else False


def falsifier_margin(rule: Rule, outputs: dict[str, Any]) -> float:
    if isinstance(rule, Cmp):
        left = lookup_path(outputs, rule.path)
        if left is None or isinstance(rule.value, str) or isinstance(left, str | bool):
            truth = _cmp_eval(left, rule.op, rule.value)
            return 0.0 if truth is None else (1.0 if truth else -1.0)
        try:
            lv = float(left)
        except (TypeError, ValueError):
            return 0.0
        scale = abs(rule.value) if rule.value else max(abs(lv), 1.0)
        if rule.op in ("<", "<="):
            m = (rule.value - lv) / scale
        elif rule.op in (">", ">="):
            m = (lv - rule.value) / scale
        elif rule.op == "==":
            m = 1.0 if lv == rule.value else -abs(lv - rule.value) / scale
        else:
            m = -1.0 if lv == rule.value else abs(lv - rule.value) / scale
        return max(-MARGIN_CLIP, min(MARGIN_CLIP, m))
    if isinstance(rule, Not):
        return -falsifier_margin(rule.operand, outputs)
    parts = [falsifier_margin(p, outputs) for p in rule.parts]
    return min(parts) if isinstance(rule, And) else max(parts)


# --------------------------------------------------------------------------- Plan Validator (exact D0-first rules)


@dataclass(frozen=True)
class PlanError:
    code: str
    message: str
    step_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "step_id": self.step_id}


def validate_plan(plan: InvestigationPlan) -> list[PlanError]:
    errors: list[PlanError] = []
    for m in MANDATORY_IDS:
        if m not in plan.hypotheses:
            errors.append(PlanError("E_NO_DATA_CHECK", f"{m} must be tested"))
        elif plan.hypotheses[0] != m:
            errors.append(PlanError("E_DATA_CHECK_NOT_FIRST", f"{m} must be first"))
    if len(plan.hypotheses) < 2:
        errors.append(PlanError("E_TOO_FEW_HYP", "at least two hypotheses are required"))
    for h in plan.hypotheses:
        if h not in HYPOTHESIS_TEMPLATES:
            errors.append(PlanError("E_UNKNOWN_HYPOTHESIS", f"unknown hypothesis {h}"))
    if len(plan.steps) > plan.budget_steps:
        errors.append(
            PlanError("E_OVER_BUDGET", f"{len(plan.steps)} steps > budget {plan.budget_steps}")
        )
    ids = [s.step_id for s in plan.steps]
    for sid in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(PlanError("E_DUP_STEP", f"duplicate step id {sid}", sid))
    id_set = set(ids)
    for s in plan.steps:
        if s.tool not in PLANNER_TOOL_NAMES:
            errors.append(PlanError("E_UNKNOWN_TOOL", f"unknown tool {s.tool}", s.step_id))
        kpi = s.inputs.get("kpi")
        if isinstance(kpi, str) and kpi not in GOVERNED_KPIS:
            errors.append(PlanError("E_UNKNOWN_SEGMENT", f"unknown KPI {kpi}", s.step_id))
        filters = s.inputs.get("filters")
        if isinstance(filters, dict):
            for d, v in filters.items():
                if d not in GOVERNED_DIMENSIONS:
                    errors.append(
                        PlanError("E_UNKNOWN_SEGMENT", f"unknown dimension {d}", s.step_id)
                    )
                else:
                    allowed = GOVERNED_DIMENSIONS[d]
                    if allowed is not None and v not in allowed:
                        errors.append(
                            PlanError("E_UNKNOWN_SEGMENT", f"{d} has no segment {v}", s.step_id)
                        )
        for h in s.hypothesis_ids:
            if h not in plan.hypotheses:
                errors.append(
                    PlanError("E_STEP_HYPOTHESIS", f"step tests {h}, not in plan", s.step_id)
                )
        for dep in s.depends_on:
            if dep not in id_set:
                errors.append(
                    PlanError("E_BAD_DEPENDENCY", f"depends on unknown step {dep}", s.step_id)
                )
    if _has_cycle(plan):
        errors.append(PlanError("E_CYCLE", "step dependencies form a cycle"))
    for h in plan.hypotheses:
        t = HYPOTHESIS_TEMPLATES.get(h)
        if t is None:
            continue
        need = falsifier_tools(parse_falsifier(t.falsifier))
        have = {s.tool for s in plan.steps if h in s.hypothesis_ids}
        if not (need & have):
            errors.append(
                PlanError(
                    "E_UNFALSIFIABLE",
                    f"{h} has no step that can falsify it (needs one of {sorted(need)})",
                )
            )
    return errors


def _has_cycle(plan: InvestigationPlan) -> bool:
    deps = {s.step_id: list(s.depends_on) for s in plan.steps}
    state: dict[str, int] = {}

    def visit(n: str) -> bool:
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        for d in deps.get(n, []):
            if d in deps and visit(d):
                return True
        state[n] = 2
        return False

    return any(visit(n) for n in deps)


# --------------------------------------------------------------------------- Confidence & Ranker (exact mirror)

CONFIDENCE_K = 1.0
CONFIDENCE_C = 1.0
COVERAGE_FLOOR = 0.02
SUBSTANTIAL_COVERAGE = 0.3


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def compute_confidence(
    prior: Prior,
    margin: float | None,
    coverage: float | None = None,
    k: float = CONFIDENCE_K,
    c: float = CONFIDENCE_C,
) -> float:
    p0 = prior.mean()
    if margin is None:
        return p0
    x = _logit(p0) + k * margin
    if coverage is not None:
        x += c * math.log(min(max(coverage, COVERAGE_FLOOR), 1.0))
    return _sigmoid(x)


def merge_step_outputs(
    steps: list[ToolStep], step_outputs: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for s in steps:
        out = step_outputs.get(s.step_id)
        if out is None or out.get("insufficient"):
            continue
        cur = merged.setdefault(s.tool, {})
        for k, v in out.items():
            if (
                isinstance(v, int | float)
                and not isinstance(v, bool)
                and isinstance(cur.get(k), int | float)
            ):
                cur[k] = v if abs(v) >= abs(cur[k]) else cur[k]
            else:
                cur[k] = v
    return merged


@dataclass
class EvaluatedCase:
    hypothesis_status: dict[str, str]
    evaluation: dict[str, bool | None]
    margins: dict[str, float | None]
    coverages: dict[str, float | None]
    hypothesis_outputs: dict[str, dict[str, Any]]
    ranked: list[HypothesisVerdict]
    top_hypothesis: str | None
    miss_magnitude: float | None
    deferrals: dict[str, list[str]]  # consequence_id -> list of supported causes that preempted it


def evaluate_and_rank(
    plan: InvestigationPlan,
    receipts: dict[str, Receipt],
    step_receipt_ids: dict[str, str] | None = None,
    *,
    priors: dict[str, Prior] | None = None,
    enable_d0_preemption: bool = True,
    enable_consequence_deferral: bool = True,
    substantial_coverage: float = SUBSTANTIAL_COVERAGE,
) -> EvaluatedCase:
    """Re-evaluate all hypotheses in `plan` from `receipts` using exact gridcase logic."""
    by_tool: dict[str, Receipt] = {}
    for r in receipts.values():
        by_tool[r.tool] = r

    step_outputs: dict[str, dict[str, Any]] = {}
    for s in plan.steps:
        rid = (step_receipt_ids or {}).get(s.step_id)
        rec = receipts.get(rid) if rid else by_tool.get(s.tool)
        if rec is not None:
            step_outputs[s.step_id] = rec.output

    # Determine miss magnitude from kpi.compare (abs_change or abs(change)) or breakdown total_change
    miss: float | None = None
    if "kpi.compare" in by_tool:
        out = by_tool["kpi.compare"].output
        if out.get("abs_change") is not None:
            miss = abs(float(out["abs_change"]))
        elif out.get("change") is not None:
            miss = abs(float(out["change"]))
    if miss is None:
        for r in receipts.values():
            if r.tool in BREAKDOWNS and r.output.get("total_change") is not None:
                miss = abs(float(r.output["total_change"]))
                break

    h_status: dict[str, str] = {}
    h_eval: dict[str, bool | None] = {}
    h_margin: dict[str, float | None] = {}
    h_cov: dict[str, float | None] = {}
    h_outputs: dict[str, dict[str, Any]] = {}

    for h in plan.hypotheses:
        t = HYPOTHESIS_TEMPLATES.get(h)
        if t is None:
            continue
        mine = [s for s in plan.steps if h in s.hypothesis_ids]
        outputs = merge_step_outputs(mine, step_outputs)
        rule = parse_falsifier(t.falsifier)
        truth = eval_falsifier(rule, outputs)
        h_eval[h] = truth
        h_margin[h] = None if truth is None else -falsifier_margin(rule, outputs)
        h_status[h] = "refuted" if truth is True else "supported" if truth is False else "open"
        h_outputs[h] = outputs
        if miss is None or miss <= 0:
            h_cov[h] = None
        elif t.explains is None:
            h_cov[h] = 1.0
        else:
            val = lookup_path(outputs, t.explains)
            h_cov[h] = None if val is None else min(1.0, abs(float(val)) / miss)

    verdicts: list[HypothesisVerdict] = []
    for h in plan.hypotheses:
        if h not in HYPOTHESIS_TEMPLATES:
            continue
        prior = (priors or {}).get(h, HYPOTHESIS_TEMPLATES[h].prior)
        conf = compute_confidence(prior, h_margin[h], h_cov[h])
        verdicts.append(
            HypothesisVerdict(
                id=h,
                status=h_status[h],
                confidence=conf,
                margin=h_margin[h],
                coverage=h_cov[h],
            )
        )

    mandatory = set(MANDATORY_IDS)

    def tier(v: HypothesisVerdict) -> int:
        if enable_d0_preemption and v.id in mandatory and v.status == "supported":
            return 0
        if v.status == "refuted":
            return 3
        if v.status == "supported" and (v.coverage is None or v.coverage >= substantial_coverage):
            return 1
        return 2

    verdicts.sort(key=lambda v: (tier(v), -v.confidence, v.id))
    supported = {
        v.id
        for v in verdicts
        if v.status == "supported" and (v.coverage is None or v.coverage >= substantial_coverage)
    }
    ordered: list[HypothesisVerdict] = []
    deferred: list[HypothesisVerdict] = []
    deferrals: dict[str, list[str]] = {}
    for v in verdicts:
        causes = (
            [c for c in HYPOTHESIS_TEMPLATES[v.id].consequence_of if c in supported]
            if enable_consequence_deferral and v.id in HYPOTHESIS_TEMPLATES
            else []
        )
        if causes:
            deferred.append(v)
            deferrals[v.id] = causes
        else:
            ordered.append(v)
    for v in deferred:
        cause_ids = set(HYPOTHESIS_TEMPLATES[v.id].consequence_of) & supported
        idx = max((i for i, o in enumerate(ordered) if o.id in cause_ids), default=-1)
        pos = idx + 1
        while (
            pos < len(ordered)
            and ordered[pos].status != "refuted"
            and ordered[pos].confidence >= v.confidence
        ):
            pos += 1
        ordered.insert(pos, v)

    top = ordered[0].id if ordered and ordered[0].status == "supported" else None
    return EvaluatedCase(
        hypothesis_status=h_status,
        evaluation=h_eval,
        margins=h_margin,
        coverages=h_cov,
        hypothesis_outputs=h_outputs,
        ranked=ordered,
        top_hypothesis=top,
        miss_magnitude=miss,
        deferrals=deferrals,
    )


# --------------------------------------------------------------------------- Verifier (exact mirror of gridcase/explain/verifier.py)

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
DATE_LIKE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?"
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"
    rf"|\b{_MONTH}\.?\s+{_DAY}\b(?:,?\s+\d{{4}})?"
    rf"|\b{_DAY}\s+{_MONTH}\b\.?(?:,?\s+\d{{4}})?"
    r"|\b\d{1,2}\s?(?i:am|pm|a\.m\.|p\.m\.)"
)
NUMBER = re.compile(
    r"(?P<n>-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)"
    r"(?:\s?(?P<s>k|K|M|B|bn|thousand|million|billion)\b)?"
)
TOLERANCE = 0.01
SCALE = {
    "k": 1e3,
    "K": 1e3,
    "thousand": 1e3,
    "M": 1e6,
    "million": 1e6,
    "B": 1e9,
    "bn": 1e9,
    "billion": 1e9,
}


@dataclass(frozen=True)
class NumberToken:
    raw: str
    value: float
    slack: float
    start: int
    end: int
    is_percent: bool


def extract_number_tokens(text: str) -> list[NumberToken]:
    """Extract numeric tokens with spans and rounding slack, skipping DATE_LIKE spans."""
    masked = list(text)
    for dm in DATE_LIKE.finditer(text):
        for i in range(dm.start(), dm.end()):
            masked[i] = " "
    cleaned = "".join(masked)
    out: list[NumberToken] = []
    for m in NUMBER.finditer(cleaned):
        raw = m.group("n").replace(",", "")
        scale = SCALE.get(m.group("s") or "", 1.0)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        slack = 0.5 * (10**-decimals) * scale if scale != 1.0 else 0.0
        end = m.end()
        after = text[end : end + 12].lower()
        is_pct = after.startswith("%") or bool(re.match(r"\s*(?:percent|pct|pp\b)", after))
        out.append(
            NumberToken(
                raw=m.group(0),
                value=float(raw) * scale,
                slack=slack,
                start=m.start(),
                end=end,
                is_percent=is_pct,
            )
        )
    return out


def resolve_citations(claims: list[Claim], pool: dict[str, Receipt]) -> list[Claim]:
    """Exact mirror of gridcase/ask/engine.py::resolve_citations."""
    out: list[Claim] = []
    for c in claims:
        ids: list[str] = []
        for cid in c.receipt_ids:
            matches = [cid] if cid in pool else [rid for rid in pool if rid.startswith(cid)]
            ids.append(matches[0] if len(matches) == 1 else cid)
        out.append(Claim(text=c.text, receipt_ids=ids, tier=c.tier))
    return out


def _flatten_values(obj: Any, out: list[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, int | float):
        out.append(float(obj))
        if 0 <= obj <= 1:
            out.append(float(obj) * 100.0)
    elif isinstance(obj, dict):
        for v in obj.values():
            _flatten_values(v, out)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _flatten_values(v, out)


def collect_labels(obj: Any, out: set[str]) -> None:
    if isinstance(obj, str):
        if any(ch.isdigit() for ch in obj) and len(obj) <= 200:
            out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            collect_labels(v, out)
    elif isinstance(obj, list | tuple):
        for v in obj:
            collect_labels(v, out)


def strip_labels(text: str, labels: set[str]) -> str:
    for label in sorted(labels, key=len, reverse=True):
        text = text.replace(label, " ")
    return text


def legacy_matches(n: float, values: list[float], slack: float = 0.0) -> bool:
    a = abs(n)
    for v in values:
        b = abs(v)
        if a == b or abs(a - b) <= slack:
            return True
        if abs(a - b) <= TOLERANCE * max(a, b, 1e-9):
            return True
        if abs(a - b) < 0.5 and b < 100:
            return True
    return False


def verify_claims_legacy(
    claims: list[Claim],
    receipts: dict[str, Receipt],
    drop_uncited_numbers: bool = False,
) -> tuple[list[Claim], list[dict[str, str]]]:
    """Exact mirror of gridcase/explain/verifier.py::verify."""
    resolved = resolve_citations(claims, receipts)
    kept: list[Claim] = []
    dropped: list[dict[str, str]] = []
    for idx, c in enumerate(resolved):
        if not c.receipt_ids:
            if drop_uncited_numbers and extract_number_tokens(c.text):
                dropped.append(
                    {
                        "claim_index": str(idx),
                        "code": "uncited_number",
                        "detail": f"{c.text[:60]}: states a number without evidence",
                    }
                )
                continue
            kept.append(Claim(text=c.text, receipt_ids=[], tier="inferred"))
            continue
        missing = [rid for rid in c.receipt_ids if rid not in receipts]
        if missing:
            dropped.append(
                {
                    "claim_index": str(idx),
                    "code": "unknown_receipt",
                    "detail": f"{c.text[:60]}: unknown receipt {missing[0]}",
                }
            )
            continue
        values: list[float] = []
        labels: set[str] = set()
        for rid in c.receipt_ids:
            _flatten_values(receipts[rid].output, values)
            if receipts[rid].effect_size is not None:
                values.append(float(receipts[rid].effect_size))
            collect_labels(receipts[rid].output, labels)
        text = strip_labels(c.text, labels)
        bad = [tok for tok in extract_number_tokens(text) if not legacy_matches(tok.value, values, tok.slack)]
        if bad:
            dropped.append(
                {
                    "claim_index": str(idx),
                    "code": "unsupported_number",
                    "detail": f"{c.text[:60]}: number {bad[0].raw} not in cited receipts",
                }
            )
            continue
        kept.append(c)
    return kept, dropped
