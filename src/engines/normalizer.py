"""Deterministic AEC unit and acronym normalizer run before Z3 and ONNX NLI."""

from __future__ import annotations

import re
from typing import Any

from src.schemas import SubmittalFact

# Ordered acronym expansions (construction/electrical/mechanical domain)
_ACRONYM_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bCPT\b"), "Control Power Transformer"),
    (re.compile(r"\bFWT\b"), "Factory Witness Testing"),
    (re.compile(r"\bFAT\b"), "Factory Witness Testing"),
    (re.compile(r"\bSCCR\b"), "Short Circuit Current Rating"),
    (re.compile(r"\bMCCB\b"), "Molded Case Circuit Breaker"),
    (re.compile(r"\b(?:Cu|CU)\b"), "copper"),
    (re.compile(r"\b(?:Al|AL)\b"), "aluminum"),
    (re.compile(r"\baluminium\b", re.IGNORECASE), "aluminum"),
]

# Unit regexes
_CURRENT_LONG_RE = re.compile(
    r"(?P<val>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(?P<unit>kAIC|kA|AIC|amperes?|amps?)\b",
    re.IGNORECASE,
)
_CURRENT_SHORT_A_RE = re.compile(
    r"(?P<val>\d{1,3}(?:,\d{3})+|\d{5,}(?:\.\d+)?)\s*A\b"
)
_TEMP_F_RE = re.compile(
    r"(?P<val>-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:°\s*F|deg(?:rees?)?\s*F)\b",
    re.IGNORECASE,
)
_PRESSURE_BAR_RE = re.compile(
    r"(?P<val>\d+(?:,\d{3})*(?:\.\d+)?)\s*bar(?:g)?\b",
    re.IGNORECASE,
)

_NUM_UNIT_RE = re.compile(
    r"^\s*(?P<val>-?\d+(?:,\d{3})*(?:\.\d+)?)\s*(?P<unit>[A-Za-z°/%][A-Za-z0-9°/\s_-]*)?\s*$"
)

BAR_TO_PSIG = 14.5037738


def _parse_number(raw_num: str) -> float:
    return float(raw_num.replace(",", "").strip())


def fahrenheit_to_celsius(temp_f: float) -> float:
    """Convert Fahrenheit to Celsius rounded cleanly to 2 decimal places."""
    return round((temp_f - 32.0) * 5.0 / 9.0, 2)


def bar_to_psig(pressure_bar: float) -> float:
    """Convert bar (gauge) to psig rounded cleanly to 2 decimal places."""
    return round(pressure_bar * BAR_TO_PSIG, 2)


def amperes_to_kaic(value: float, unit: str = "A") -> float:
    """Convert A / AIC / amperes or kA / kAIC to float kAIC."""
    u = unit.strip().lower()
    if u in {"ka", "kaic"}:
        return round(value, 4)
    if u in {"a", "amp", "amps", "ampere", "amperes", "aic"}:
        return round(value / 1000.0, 4)
    return round(value, 4)


def _format_kaic(val_kaic: float) -> str:
    if abs(val_kaic - round(val_kaic, 1)) < 1e-6:
        return f"{val_kaic:.1f} kAIC"
    return f"{val_kaic:g} kAIC"


def _format_celsius(val_c: float) -> str:
    if abs(val_c - round(val_c, 1)) < 1e-6:
        return f"{val_c:.1f} °C"
    return f"{val_c:.2f} °C"


def _format_psig(val_psig: float) -> str:
    if abs(val_psig - round(val_psig, 1)) < 1e-6:
        return f"{val_psig:.1f} psig"
    return f"{val_psig:.2f} psig"


def normalize_units_in_text(text: str) -> str:
    """Normalize electrical current, temperature (°F->°C), and pressure (bar->psig) in text."""

    def _replace_long_current(match: re.Match[str]) -> str:
        val = _parse_number(match.group("val"))
        unit = match.group("unit")
        unit_low = unit.lower()
        if unit_low in {"ka", "kaic"}:
            return _format_kaic(val)
        if unit_low == "aic" or val >= 1000.0:
            return _format_kaic(val / 1000.0)
        return match.group(0)

    def _replace_short_a(match: re.Match[str]) -> str:
        val = _parse_number(match.group("val"))
        if val >= 10000.0:
            return _format_kaic(val / 1000.0)
        return match.group(0)

    def _replace_temp_f(match: re.Match[str]) -> str:
        val = _parse_number(match.group("val"))
        return _format_celsius(fahrenheit_to_celsius(val))

    def _replace_bar(match: re.Match[str]) -> str:
        val = _parse_number(match.group("val"))
        return _format_psig(bar_to_psig(val))

    out = _CURRENT_LONG_RE.sub(_replace_long_current, text)
    out = _CURRENT_SHORT_A_RE.sub(_replace_short_a, out)
    out = _TEMP_F_RE.sub(_replace_temp_f, out)
    out = _PRESSURE_BAR_RE.sub(_replace_bar, out)
    return out


def expand_aec_acronyms(text: str) -> str:
    """Expand standard AEC acronyms and material symbols deterministically."""
    out = text
    for pattern, replacement in _ACRONYM_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def normalize_aec_text(text: str) -> str:
    """Run full deterministic AEC text normalization (units + acronym expansion)."""
    if not text:
        return ""
    step1 = normalize_units_in_text(text)
    step2 = expand_aec_acronyms(step1)
    return re.sub(r"\s+", " ", step2).strip()


def normalize_scalar_value(
    raw_value: Any,
    unit: str | None = None,
    field: str = "",
) -> tuple[float | int | str | bool | None, str | None]:
    """Normalize a structured submittal value into canonical Z3-ready form."""
    if raw_value is None:
        return None, unit

    if isinstance(raw_value, bool):
        return raw_value, unit

    if isinstance(raw_value, (int, float)):
        num = float(raw_value)
        if unit:
            u = unit.strip().lower()
            if u in {"a", "amp", "amps", "ampere", "amperes", "aic", "ka", "kaic"}:
                if "ka" in u or u == "aic" or num >= 10000.0 or "kaic" in field.lower() or "sccr" in field.lower():
                    return amperes_to_kaic(num, u), "kAIC"
            if u in {"f", "°f", "deg f", "degf"}:
                return fahrenheit_to_celsius(num), "°C"
            if u in {"bar", "barg"}:
                return bar_to_psig(num), "psig"
        if ("kaic" in field.lower() or "sccr" in field.lower()) and num >= 10000.0:
            return amperes_to_kaic(num, "A"), "kAIC"
        return num, unit

    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        low = stripped.lower()
        if low in {"true", "yes", "included", "provided", "required"}:
            return True, unit
        if low in {"false", "no", "excluded", "omitted", "none", "not included"}:
            return False, unit

        # Material / acronym symbol check
        expanded = expand_aec_acronyms(stripped).strip()
        if expanded.lower() in {"copper", "aluminum", "steel", "stainless steel"}:
            return expanded.lower(), unit

        # Numeric with inline unit
        m = _NUM_UNIT_RE.match(stripped)
        if m:
            num = _parse_number(m.group("val"))
            parsed_unit = (m.group("unit") or unit or "").strip()
            pu_low = parsed_unit.lower()
            if pu_low in {"a", "amp", "amps", "ampere", "amperes", "aic", "ka", "kaic"}:
                if "ka" in pu_low or pu_low == "aic" or num >= 1000.0 or "kaic" in field.lower() or "sccr" in field.lower():
                    return amperes_to_kaic(num, pu_low), "kAIC"
                return num, parsed_unit
            if pu_low in {"°f", "° f", "f", "deg f", "degrees f"}:
                return fahrenheit_to_celsius(num), "°C"
            if pu_low in {"°c", "° c", "c", "deg c", "degrees c"}:
                return round(num, 2), "°C"
            if pu_low in {"bar", "barg"}:
                return bar_to_psig(num), "psig"
            if pu_low in {"psig", "psi"}:
                return round(num, 2), "psig"
            if not parsed_unit and ("kaic" in field.lower() or "sccr" in field.lower()) and num >= 10000.0:
                return amperes_to_kaic(num, "A"), "kAIC"
            return num, parsed_unit or unit

        return normalize_aec_text(stripped).lower(), unit

    return str(raw_value), unit


def normalize_fact(fact: SubmittalFact) -> SubmittalFact:
    """Return a copy of SubmittalFact with normalized_value and normalized unit populated."""
    if fact.normalized_value is not None:
        norm_val, norm_unit = normalize_scalar_value(
            fact.normalized_value, unit=fact.unit, field=fact.field
        )
    else:
        norm_val, norm_unit = normalize_scalar_value(
            fact.raw_value, unit=fact.unit, field=fact.field
        )

    return fact.model_copy(
        update={
            "normalized_value": norm_val,
            "unit": norm_unit,
            "source_text": normalize_aec_text(fact.source_text) if fact.source_text else "",
        }
    )


def normalize_facts(facts: list[SubmittalFact]) -> list[SubmittalFact]:
    """Deterministically normalize a list of SubmittalFacts prior to Z3/ONNX."""
    return [normalize_fact(f) for f in facts]
