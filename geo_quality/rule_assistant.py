"""Deterministic, offline drafts for common validation-rule descriptions."""

from __future__ import annotations

import json
import re
from typing import Any

from geo_quality.rules import SUPPORTED_GEOMETRY_TYPES, parse_rule_set


def _slug(text: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")
    return result or "rule"


def _field_for_prefix(line: str, fields: list[str]) -> tuple[str, str] | None:
    for field in sorted(fields, key=len, reverse=True):
        match = re.match(rf"^{re.escape(field)}\s+(.+)$", line, flags=re.IGNORECASE)
        if match:
            return field, match.group(1).strip()
    return None


def draft_rules_from_text(text: str, fields: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Draft only explicit, supported rules; return errors for unrecognized lines."""
    proposed: list[dict[str, Any]] = []
    errors: list[str] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip().rstrip(".")
        if not line:
            continue
        rule: dict[str, Any] | None = None

        required = re.match(r"^(.+?)\s+(?:is required|must be required|must not be blank|must contain a value)$", line, flags=re.IGNORECASE)
        if not required:
            required = re.match(r"^required field\s+(.+)$", line, flags=re.IGNORECASE)
        if required:
            field_name = required.group(1).strip().strip("`\"'")
            field = next((name for name in fields if name.casefold() == field_name.casefold()), None)
            if field:
                rule = {"kind": "required", "field": field, "name": f"{field} is required"}

        if rule is None:
            resolved = _field_for_prefix(line, fields)
            if resolved:
                field, instruction = resolved
                allowed = re.match(r"^(?:must be one of|is one of|allowed values are)\s+(.+)$", instruction, flags=re.IGNORECASE)
                if allowed:
                    values = [value.strip().strip("`\"'") for value in re.split(r"\s*(?:,|\bor\b|\band\b)\s*", allowed.group(1), flags=re.IGNORECASE)]
                    values = [value for value in values if value]
                    if values:
                        rule = {"kind": "allowed_values", "field": field, "values": values, "name": f"{field} allowed values"}

                if rule is None:
                    between = re.match(r"^(?:must be )?between\s+(-?\d+(?:\.\d+)?)\s+and\s+(-?\d+(?:\.\d+)?)$", instruction, flags=re.IGNORECASE)
                    if between:
                        rule = {
                            "kind": "numeric_range",
                            "field": field,
                            "min": float(between.group(1)),
                            "max": float(between.group(2)),
                            "name": f"{field} range",
                        }
                    else:
                        bound = re.match(r"^(?:must be )?(at least|at most|>=|<=)\s*(-?\d+(?:\.\d+)?)$", instruction, flags=re.IGNORECASE)
                        if bound:
                            direction, value = bound.group(1).casefold(), float(bound.group(2))
                            rule = {
                                "kind": "numeric_range",
                                "field": field,
                                "min" if direction in {"at least", ">="} else "max": value,
                                "name": f"{field} minimum" if direction in {"at least", ">="} else f"{field} maximum",
                            }

        if rule is None:
            geometry = re.match(
                r"^(?:geometry|geometry type)\s+(?:must be|should be)\s+(\w+)$",
                line,
                flags=re.IGNORECASE,
            )
            if geometry:
                geometry_type = next(
                    (value for value in SUPPORTED_GEOMETRY_TYPES if value.casefold() == geometry.group(1).casefold()),
                    None,
                )
                if geometry_type:
                    rule = {"kind": "geometry_type", "geometry_type": geometry_type, "name": f"Geometry is {geometry_type}"}

        if rule is None:
            metric = re.match(
                r"^(polygon area|line length)\s+(?:must be )?(at least|at most|>=|<=)\s*(-?\d+(?:\.\d+)?)$",
                line,
                flags=re.IGNORECASE,
            )
            if metric:
                metric_kind, direction, raw_value = metric.groups()
                value = float(raw_value)
                is_min = direction.casefold() in {"at least", ">="}
                if "area" in metric_kind.casefold():
                    kind = "min_area" if is_min else "max_area"
                else:
                    kind = "min_length" if is_min else "max_length"
                rule = {"kind": kind, "value": value, "name": f"{metric_kind.title()} {direction} {value:g}"}

        if rule is None:
            errors.append(f"Line {line_number} was not recognized: {line}")
            continue

        rule["id"] = _slug(str(rule["name"]))
        proposed.append(rule)

    seen_ids: dict[str, int] = {}
    for rule in proposed:
        base_id = rule["id"]
        seen_ids[base_id] = seen_ids.get(base_id, 0) + 1
        if seen_ids[base_id] > 1:
            rule["id"] = f"{base_id}-{seen_ids[base_id]}"

    candidate_set = {"version": 1, "name": "Offline rule draft", "rules": proposed}
    try:
        validated = parse_rule_set(json.dumps(candidate_set), fields)
    except ValueError as exc:
        errors.append(str(exc))
        validated = {"version": 1, "name": "Offline rule draft", "rules": []}
    if errors:
        return {"version": 1, "name": "Offline rule draft", "rules": []}, errors
    return validated, []
