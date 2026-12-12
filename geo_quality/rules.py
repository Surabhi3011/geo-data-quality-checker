"""Portable custom validation rule sets."""

from __future__ import annotations

import json
from math import isfinite
from typing import Any

import geopandas as gpd
import pandas as pd


SUPPORTED_RULE_KINDS = {
    "required",
    "allowed_values",
    "numeric_range",
    "geometry_type",
    "min_area",
    "max_area",
    "min_length",
    "max_length",
}
SUPPORTED_GEOMETRY_TYPES = {
    "Point",
    "MultiPoint",
    "LineString",
    "MultiLineString",
    "Polygon",
    "MultiPolygon",
    "GeometryCollection",
}


def empty_rule_set() -> dict[str, Any]:
    return {"version": 1, "name": "My validation rules", "rules": []}


def parse_rule_set(
    payload: bytes | str,
    fields: list[str],
    *,
    validate_fields: bool = True,
) -> dict[str, Any]:
    try:
        raw = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
        raise ValueError(f"Rule set is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        raise ValueError('A rule set must be a JSON object with a "rules" array.')

    valid_rules: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    for index, rule in enumerate(raw["rules"], start=1):
        prefix = f"Rule {index}"
        if not isinstance(rule, dict):
            errors.append(f"{prefix} must be an object.")
            continue
        kind = rule.get("kind")
        if kind not in SUPPORTED_RULE_KINDS:
            errors.append(f"{prefix} has unsupported kind {kind!r}.")
            continue

        normalized = dict(rule)
        normalized["id"] = str(rule.get("id") or f"rule-{index}")
        normalized["name"] = str(rule.get("name") or normalized["id"])
        if normalized["id"] in seen_ids:
            errors.append(f"{prefix} repeats rule id {normalized['id']!r}.")
            continue
        seen_ids.add(normalized["id"])
        if kind in {"required", "allowed_values", "numeric_range"}:
            field = rule.get("field")
            if not isinstance(field, str) or not field:
                errors.append(f"{prefix} needs a non-empty field name.")
                continue
            if validate_fields and field not in fields:
                errors.append(f"{prefix} refers to unknown field {field!r}.")
                continue
        if kind == "allowed_values":
            values = rule.get("values")
            if not isinstance(values, list) or not values:
                errors.append(f"{prefix} needs a non-empty values list.")
                continue
        if kind == "numeric_range":
            lower, upper = rule.get("min"), rule.get("max")
            if lower is None and upper is None:
                errors.append(f"{prefix} needs at least one of min or max.")
                continue
            try:
                if lower is not None:
                    normalized["min"] = float(lower)
                if upper is not None:
                    normalized["max"] = float(upper)
            except (TypeError, ValueError):
                errors.append(f"{prefix} min and max must be numbers.")
                continue
            if any(not isfinite(normalized[key]) for key in ("min", "max") if key in normalized):
                errors.append(f"{prefix} min and max must be finite numbers.")
                continue
            if lower is not None and upper is not None and normalized["min"] > normalized["max"]:
                errors.append(f"{prefix} min cannot be greater than max.")
                continue
        if kind == "geometry_type" and rule.get("geometry_type") not in SUPPORTED_GEOMETRY_TYPES:
            errors.append(f"{prefix} needs a supported geometry_type.")
            continue
        if kind in {"min_area", "max_area", "min_length", "max_length"}:
            try:
                normalized["value"] = float(rule["value"])
            except (KeyError, TypeError, ValueError):
                errors.append(f"{prefix} needs a numeric value.")
                continue
            if not isfinite(normalized["value"]):
                errors.append(f"{prefix} value must be finite.")
                continue
            if normalized["value"] < 0:
                errors.append(f"{prefix} value cannot be negative.")
                continue
        valid_rules.append(normalized)

    if errors:
        raise ValueError("\n".join(errors))
    return {
        "version": int(raw.get("version", 1)),
        "name": str(raw.get("name") or "Validation rules"),
        "rules": valid_rules,
    }


def run_custom_rules(
    data: gpd.GeoDataFrame,
    rule_set: dict[str, Any],
    feature_id_column: str,
) -> list[dict[str, Any]]:
    """Evaluate a validated custom rule set and return standard finding records."""
    ids = data[feature_id_column].astype(str)
    findings: list[dict[str, Any]] = []

    for rule in rule_set.get("rules", []):
        kind = rule["kind"]
        rule_id = str(rule["id"])
        title = str(rule["name"])
        feature_ids: list[str] = []
        details: list[str] = [f"Rule: {rule_id}"]
        severity = "warning"
        description = "A feature does not meet this custom validation rule."

        if kind == "required":
            values = data[rule["field"]]
            missing = values.isna()
            if pd.api.types.is_object_dtype(values.dtype) or pd.api.types.is_string_dtype(values.dtype):
                missing = missing | values.astype("string").str.strip().eq("").fillna(False)
            feature_ids = ids[missing].tolist()
            description = f"The {rule['field']} field must contain a value."
        elif kind == "allowed_values":
            values = data[rule["field"]]
            missing = values.isna()
            if pd.api.types.is_object_dtype(values.dtype) or pd.api.types.is_string_dtype(values.dtype):
                missing = missing | values.astype("string").str.strip().eq("").fillna(False)
            invalid = ~missing & ~values.isin(rule["values"])
            feature_ids = ids[invalid].tolist()
            details.append("Allowed values: " + ", ".join(map(str, rule["values"])))
            description = f"The {rule['field']} field contains a value outside the allowed list."
        elif kind == "numeric_range":
            values = data[rule["field"]]
            missing = values.isna()
            converted = pd.to_numeric(values, errors="coerce")
            invalid = ~missing & converted.isna()
            if rule.get("min") is not None:
                invalid = invalid | (converted < rule["min"])
                details.append(f"Minimum: {rule['min']}")
            if rule.get("max") is not None:
                invalid = invalid | (converted > rule["max"])
                details.append(f"Maximum: {rule['max']}")
            feature_ids = ids[invalid.fillna(False)].tolist()
            description = f"The {rule['field']} field must be numeric and within the configured range."
        elif kind == "geometry_type":
            geometry = data.geometry
            missing = geometry.isna()
            mismatch = ~missing & geometry.geom_type.ne(rule["geometry_type"])
            feature_ids = ids[mismatch].tolist()
            details.append(f"Expected type: {rule['geometry_type']}")
            description = f"Features should use {rule['geometry_type']} geometry."
        else:
            metric_name = "area" if kind.endswith("area") else "length"
            if data.crs is None or data.crs.is_geographic:
                findings.append(
                    {
                        "key": f"custom::{rule_id}",
                        "title": title,
                        "severity": "warning",
                        "description": "This spatial threshold needs a known projected CRS. Reproject the dataset and run the rule again.",
                        "count": 1,
                        "feature_ids": [],
                        "examples": [],
                        "details": details + ["Rule was not evaluated because coordinate units are not suitable for this measurement."],
                    }
                )
                continue
            geometry = data.geometry
            missing = geometry.isna() | geometry.is_empty
            if metric_name == "area":
                values = geometry.area
                relevant = geometry.geom_type.isin(["Polygon", "MultiPolygon"])
            else:
                values = geometry.length
                relevant = geometry.geom_type.isin(["LineString", "MultiLineString"])
            threshold = rule["value"]
            invalid = (values < threshold) if kind.startswith("min_") else (values > threshold)
            feature_ids = ids[~missing & relevant & invalid].tolist()
            details.append(f"Threshold ({metric_name} in the layer CRS units): {threshold}")
            description = f"Feature {metric_name} is outside the configured threshold."

        findings.append(
            {
                "key": f"custom::{rule_id}",
                "title": title,
                "severity": severity,
                "description": description,
                "count": len(feature_ids),
                "feature_ids": feature_ids,
                "examples": feature_ids[:5],
                "details": details,
            }
        )
    return findings
