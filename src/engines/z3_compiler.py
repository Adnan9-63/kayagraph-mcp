"""Deterministic Z3 SMT Constraint IR compiler for forward & inverse compliance."""

from __future__ import annotations

from typing import Any

import z3

from src.engines.normalizer import normalize_facts, normalize_scalar_value
from src.schemas import (
    ClauseCheckResult,
    ComplianceVerdict,
    ConstraintCondition,
    ConstraintOp,
    EquivalentCandidate,
    SpecConstraint,
    SubmittalFact,
)


def _real_val(num: float | int) -> z3.RatNumRef:
    return z3.RealVal(str(float(num)))


def _normalize_str_token(val: Any) -> str:
    norm, _ = normalize_scalar_value(val)
    return str(norm).strip().lower()


def _infer_predicate_kind(
    op: ConstraintOp,
    value: Any,
    allowed_values: list[Any],
    fact_val: Any = None,
) -> str:
    if op in (ConstraintOp.GTE, ConstraintOp.LTE, ConstraintOp.RANGE):
        return "real"
    if op == ConstraintOp.BOOL_OR_PROHIBITED:
        if isinstance(value, str) and value.strip().lower() not in {"true", "false"}:
            return "string"
        if allowed_values:
            return "string"
        return "bool"
    # EQ_OR_IN_SET
    candidates = list(allowed_values) if allowed_values else [value]
    if all(isinstance(v, bool) for v in candidates):
        return "bool"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in candidates):
        if fact_val is None or (
            isinstance(fact_val, (int, float)) and not isinstance(fact_val, bool)
        ):
            return "real"
    return "string"


def _compile_predicate(
    field: str,
    op: ConstraintOp,
    value: Any = None,
    min_val: float | None = None,
    max_val: float | None = None,
    allowed_values: list[Any] | None = None,
    prohibited: bool = False,
    fact_val: Any = None,
) -> tuple[z3.BoolRef, str, str]:
    """Compile a 5-operator Constraint IR node into a Z3 expression + kind + expected text."""
    allowed = allowed_values or []
    kind = _infer_predicate_kind(op, value, allowed, fact_val=fact_val)

    if op == ConstraintOp.GTE:
        sym = z3.Real(field)
        target = float(value)
        return sym >= _real_val(target), "real", f">= {target}"

    if op == ConstraintOp.LTE:
        sym = z3.Real(field)
        target = float(value)
        return sym <= _real_val(target), "real", f"<= {target}"

    if op == ConstraintOp.RANGE:
        sym = z3.Real(field)
        lo = float(min_val)  # validated by Pydantic
        hi = float(max_val)
        return z3.And(sym >= _real_val(lo), sym <= _real_val(hi)), "real", f"[{lo}, {hi}]"

    if op == ConstraintOp.EQ_OR_IN_SET:
        choices = allowed if allowed else [value]
        if kind == "real":
            sym = z3.Real(field)
            expr = z3.Or([sym == _real_val(float(c)) for c in choices])
            return expr, "real", f"in {choices}"
        if kind == "bool":
            sym = z3.Bool(field)
            expr = z3.Or([sym == z3.BoolVal(bool(c)) for c in choices])
            return expr, "bool", f"in {choices}"
        sym = z3.String(field)
        norm_choices = [_normalize_str_token(c) for c in choices]
        expr = z3.Or([sym == z3.StringVal(c) for c in norm_choices])
        return expr, "string", f"in {norm_choices}"

    if op == ConstraintOp.BOOL_OR_PROHIBITED:
        if kind == "string":
            sym = z3.String(field)
            forbidden = allowed if allowed else [value]
            norm_forbidden = [_normalize_str_token(c) for c in forbidden]
            if prohibited:
                expr = z3.And([sym != z3.StringVal(c) for c in norm_forbidden])
                return expr, "string", f"not in {norm_forbidden}"
            expr = z3.Or([sym == z3.StringVal(c) for c in norm_forbidden])
            return expr, "string", f"in {norm_forbidden}"

        sym = z3.Bool(field)
        if prohibited:
            expected_bool = False
        elif value is None:
            expected_bool = True
        else:
            expected_bool = bool(value)
        return sym == z3.BoolVal(expected_bool), "bool", f"== {expected_bool}"

    raise ValueError(f"Unsupported ConstraintOp: {op}")


def _assert_fact_on_solver(
    solver: z3.Solver,
    field: str,
    val: Any,
    kind: str,
) -> bool:
    """Assert normalized submittal fact onto Z3 solver. Returns False on type mismatch."""
    if kind == "real":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return False
        solver.add(z3.Real(field) == _real_val(float(val)))
        return True
    if kind == "bool":
        if not isinstance(val, bool):
            return False
        solver.add(z3.Bool(field) == z3.BoolVal(val))
        return True
    if kind == "string":
        solver.add(z3.String(field) == z3.StringVal(_normalize_str_token(val)))
        return True
    return False


def _expected_kind_for_field(
    field: str,
    constraints: list[SpecConstraint],
    fact_map: dict[str, SubmittalFact],
) -> str:
    fact = fact_map.get(field)
    fact_val = fact.normalized_value if fact else None
    for c in constraints:
        if c.field == field:
            return _infer_predicate_kind(c.op, c.value, c.allowed_values, fact_val=fact_val)
        if c.condition and c.condition.field == field:
            cond = c.condition
            return _infer_predicate_kind(
                cond.op, cond.value, cond.allowed_values, fact_val=fact_val
            )
    if isinstance(fact_val, bool):
        return "bool"
    if isinstance(fact_val, (int, float)):
        return "real"
    return "string"


def evaluate_submittal(
    constraints: list[SpecConstraint],
    submittal_facts: list[SubmittalFact] | dict[str, Any],
) -> ComplianceVerdict:
    """Forward Z3 audit using push()/pop() + assert_and_track to surface 100% of violations & missing evidence."""
    if isinstance(submittal_facts, dict):
        raw_facts = [
            SubmittalFact(fact_id=k, field=k, raw_value=v)
            for k, v in submittal_facts.items()
        ]
    else:
        raw_facts = list(submittal_facts)

    normalized_facts = normalize_facts(raw_facts)
    fact_map: dict[str, SubmittalFact] = {
        f.field: f for f in normalized_facts if f.normalized_value is not None
    }

    solver = z3.Solver()
    asserted_fields: set[str] = set()
    type_mismatches: dict[str, str] = {}

    # Assert all available submittal facts ONCE on the solver
    for field, fact in fact_map.items():
        kind = _expected_kind_for_field(field, constraints, fact_map)
        if _assert_fact_on_solver(solver, field, fact.normalized_value, kind):
            asserted_fields.add(field)
        else:
            type_mismatches[field] = (
                f"Expected {kind} value for '{field}', got {type(fact.normalized_value).__name__} ({fact.normalized_value!r})"
            )

    satisfied_clauses: list[str] = []
    violated_clauses: list[str] = []
    missing_evidence_clauses: list[str] = []
    missing_fields: list[str] = []
    clause_results: list[ClauseCheckResult] = []

    for idx, constraint in enumerate(constraints):
        cond_expr: z3.BoolRef | None = None
        cond_active = True

        if constraint.condition is not None:
            cond: ConstraintCondition = constraint.condition
            if cond.field not in fact_map:
                missing_evidence_clauses.append(constraint.clause_id)
                if cond.field not in missing_fields:
                    missing_fields.append(cond.field)
                clause_results.append(
                    ClauseCheckResult(
                        clause_id=constraint.clause_id,
                        field=constraint.field,
                        severity=constraint.severity,
                        status="MISSING_EVIDENCE",
                        expected=f"IF {cond.field} THEN {constraint.field}",
                        actual=None,
                        reason=f"Missing conditional antecedent field '{cond.field}'",
                    )
                )
                continue

            if cond.field in type_mismatches:
                violated_clauses.append(constraint.clause_id)
                clause_results.append(
                    ClauseCheckResult(
                        clause_id=constraint.clause_id,
                        field=constraint.field,
                        severity=constraint.severity,
                        status="DEVIATION",
                        expected=f"IF {cond.field}",
                        actual=str(fact_map[cond.field].normalized_value),
                        reason=type_mismatches[cond.field],
                    )
                )
                continue

            cond_fact_val = fact_map[cond.field].normalized_value
            cond_expr, _, _ = _compile_predicate(
                field=cond.field,
                op=cond.op,
                value=cond.value,
                min_val=cond.min_val,
                max_val=cond.max_val,
                allowed_values=cond.allowed_values,
                prohibited=cond.prohibited,
                fact_val=cond_fact_val,
            )
            solver.push()
            solver.assert_and_track(cond_expr, z3.Bool(f"cond_probe_{idx}_{constraint.clause_id}"))
            cond_active = solver.check() == z3.sat
            solver.pop()

        if not cond_active:
            # Antecedent is false -> IMPLIES constraint holds vacuously
            satisfied_clauses.append(constraint.clause_id)
            clause_results.append(
                ClauseCheckResult(
                    clause_id=constraint.clause_id,
                    field=constraint.field,
                    severity=constraint.severity,
                    status="COMPLIANT",
                    expected="Conditional rule (antecedent not triggered)",
                    actual=str(fact_map[constraint.condition.field].normalized_value)
                    if constraint.condition
                    else None,
                    reason="Condition antecedent is false; constraint vacuously satisfied",
                )
            )
            continue

        if constraint.field not in fact_map:
            missing_evidence_clauses.append(constraint.clause_id)
            if constraint.field not in missing_fields:
                missing_fields.append(constraint.field)
            clause_results.append(
                ClauseCheckResult(
                    clause_id=constraint.clause_id,
                    field=constraint.field,
                    severity=constraint.severity,
                    status="MISSING_EVIDENCE",
                    expected=f"{constraint.op.value} on {constraint.field}",
                    actual=None,
                    reason=f"No submittal fact provided for '{constraint.field}'",
                )
            )
            continue

        if constraint.field in type_mismatches:
            violated_clauses.append(constraint.clause_id)
            clause_results.append(
                ClauseCheckResult(
                    clause_id=constraint.clause_id,
                    field=constraint.field,
                    severity=constraint.severity,
                    status="DEVIATION",
                    expected=f"{constraint.op.value} on {constraint.field}",
                    actual=str(fact_map[constraint.field].normalized_value),
                    reason=type_mismatches[constraint.field],
                )
            )
            continue

        fact_val = fact_map[constraint.field].normalized_value
        req_expr, _, expected_text = _compile_predicate(
            field=constraint.field,
            op=constraint.op,
            value=constraint.value,
            min_val=constraint.min_val,
            max_val=constraint.max_val,
            allowed_values=constraint.allowed_values,
            prohibited=constraint.prohibited,
            fact_val=fact_val,
        )
        full_expr = z3.Implies(cond_expr, req_expr) if cond_expr is not None else req_expr

        # CRITICAL: Check every constraint independently via push()/pop() + assert_and_track
        solver.push()
        tracker = z3.Bool(f"clause_{idx}_{constraint.clause_id}")
        solver.assert_and_track(full_expr, tracker)
        check_res = solver.check()
        core = solver.unsat_core() if check_res == z3.unsat else []
        solver.pop()

        if check_res == z3.sat:
            satisfied_clauses.append(constraint.clause_id)
            clause_results.append(
                ClauseCheckResult(
                    clause_id=constraint.clause_id,
                    field=constraint.field,
                    severity=constraint.severity,
                    status="COMPLIANT",
                    expected=expected_text,
                    actual=str(fact_val),
                    reason=f"Z3 SAT: {constraint.field}={fact_val!r} satisfies {expected_text}",
                )
            )
        else:
            violated_clauses.append(constraint.clause_id)
            core_names = [str(c) for c in core]
            clause_results.append(
                ClauseCheckResult(
                    clause_id=constraint.clause_id,
                    field=constraint.field,
                    severity=constraint.severity,
                    status="DEVIATION",
                    expected=expected_text,
                    actual=str(fact_val),
                    reason=(
                        f"Z3 UNSAT ({', '.join(core_names)}): "
                        f"{constraint.field}={fact_val!r} violates {expected_text}"
                    ),
                )
            )

    if violated_clauses:
        overall_status = "DEVIATION"
    elif missing_evidence_clauses:
        overall_status = "MISSING_EVIDENCE"
    else:
        overall_status = "COMPLIANT"

    return ComplianceVerdict(
        overall_status=overall_status,
        total_constraints=len(constraints),
        satisfied_clauses=satisfied_clauses,
        violated_clauses=violated_clauses,
        missing_evidence_clauses=missing_evidence_clauses,
        missing_fields=missing_fields,
        clause_results=clause_results,
    )


def discover_equivalents(
    constraints: list[SpecConstraint],
    oem_catalog: list[dict[str, Any]],
) -> list[EquivalentCandidate]:
    """Inverse Z3 ranking of real OEM catalog entries by (hard_satisfied, soft_satisfied, p50_lead_weeks)."""
    candidates: list[EquivalentCandidate] = []

    hard_total = sum(1 for c in constraints if c.severity == "hard")
    soft_total = sum(1 for c in constraints if c.severity == "soft")

    for entry in oem_catalog:
        facts = entry.get("facts") or entry.get("specs") or {}
        verdict = evaluate_submittal(constraints, facts)

        hard_satisfied = sum(
            1
            for r in verdict.clause_results
            if r.severity == "hard" and r.status == "COMPLIANT"
        )
        soft_satisfied = sum(
            1
            for r in verdict.clause_results
            if r.severity == "soft" and r.status == "COMPLIANT"
        )
        gap_details = [r for r in verdict.clause_results if r.status != "COMPLIANT"]
        gaps = [f"{r.clause_id}: {r.reason}" for r in gap_details]

        candidates.append(
            EquivalentCandidate(
                catalog_id=str(entry["catalog_id"]),
                manufacturer=str(entry.get("manufacturer", "Unknown")),
                model_number=str(entry.get("model_number", "Unknown")),
                hard_satisfied=hard_satisfied,
                hard_total=hard_total,
                soft_satisfied=soft_satisfied,
                soft_total=soft_total,
                p50_lead_weeks=float(entry.get("p50_lead_weeks", 999.0)),
                all_hard_compliant=(hard_satisfied == hard_total),
                matched_clauses=list(verdict.satisfied_clauses),
                gaps=gaps,
                gap_details=gap_details,
                verdict=verdict,
                rank=1,
            )
        )

    candidates.sort(
        key=lambda c: (
            -c.hard_satisfied,
            -c.soft_satisfied,
            c.p50_lead_weeks,
            c.catalog_id,
        )
    )
    for rank, cand in enumerate(candidates, start=1):
        cand.rank = rank

    return candidates
