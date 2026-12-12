"""Deterministic quality checks for a single vector layer."""

from __future__ import annotations

from typing import Any

import geopandas as gpd
import pandas as pd
import shapely


def _missing_values(series: pd.Series) -> pd.Series:
    missing = series.isna()
    if pd.api.types.is_object_dtype(series.dtype) or pd.api.types.is_string_dtype(series.dtype):
        missing = missing | series.astype("string").str.strip().eq("").fillna(False)
    return missing


def _make_issue(
    *,
    key: str,
    title: str,
    severity: str,
    description: str,
    data: gpd.GeoDataFrame,
    feature_ids: list[str] | None = None,
    details: list[str] | None = None,
    count: int | None = None,
) -> dict[str, Any]:
    identifiers = feature_ids or []
    return {
        "key": key,
        "title": title,
        "severity": severity,
        "description": description,
        "count": int(count if count is not None else len(identifiers)),
        "feature_ids": identifiers,
        "examples": identifiers[:5],
        "details": (details or [])[:10],
    }


def run_checks(
    data: gpd.GeoDataFrame,
    required_fields: list[str] | None = None,
    feature_id_column: str | None = None,
) -> list[dict[str, Any]]:
    """Run checks and return all findings, including zero-count informational checks."""
    required_fields = required_fields or []
    feature_id_column = feature_id_column or data.attrs.get("gdc_feature_id_column", "")
    if feature_id_column and feature_id_column in data.columns:
        ids = data[feature_id_column].astype(str)
    else:
        ids = pd.Series([f"row-{index + 1:06d}" for index in range(len(data))], index=data.index)

    geometry = data.geometry
    missing_mask = geometry.isna()
    empty_mask = geometry.is_empty
    missing_or_empty = missing_mask | empty_mask
    issues: list[dict[str, Any]] = []

    issues.append(
        _make_issue(
            key="empty_geometry",
            title="Missing or empty geometry",
            severity="error",
            description="Features without a usable shape cannot be mapped or used in most spatial analysis.",
            data=data,
            feature_ids=ids[missing_or_empty].tolist(),
            details=[f"Missing geometries: {int(missing_mask.sum())}", f"Empty geometries: {int(empty_mask.sum())}"],
        )
    )

    valid_geometry_mask = ~missing_mask & ~empty_mask
    invalid_mask = pd.Series(False, index=data.index)
    invalid_reasons: list[str] = []
    if valid_geometry_mask.any():
        selected = geometry[valid_geometry_mask]
        validity = shapely.is_valid(selected.array)
        invalid_mask.loc[selected.index] = ~validity
        if invalid_mask.any():
            reason_values = shapely.is_valid_reason(geometry[invalid_mask].array)
            invalid_reasons = [str(reason) for reason in reason_values]
    issues.append(
        _make_issue(
            key="invalid_geometry",
            title="Invalid geometry",
            severity="error",
            description="The shape violates geometry rules and some GIS operations may fail or give misleading results.",
            data=data,
            feature_ids=ids[invalid_mask].tolist(),
            details=invalid_reasons,
        )
    )

    duplicate_mask = pd.Series(False, index=data.index)
    comparable = geometry[valid_geometry_mask]
    if not comparable.empty:
        normalized = shapely.normalize(comparable.array)
        encoded = shapely.to_wkb(normalized, hex=True)
        duplicate_mask.loc[comparable.index] = pd.Series(encoded, index=comparable.index).duplicated(keep="first")
    issues.append(
        _make_issue(
            key="duplicate_geometry",
            title="Exact duplicate geometry",
            severity="info",
            description="These features have the same geometry as an earlier feature. The duplicate may be intentional.",
            data=data,
            feature_ids=ids[duplicate_mask].tolist(),
        )
    )

    for field in required_fields:
        if field not in data.columns:
            continue
        missing_field_mask = _missing_values(data[field])
        issues.append(
            _make_issue(
                key=f"missing_field::{field}",
                title=f"Missing values: {field}",
                severity="warning",
                description=f"This field was marked required, but some features are blank or null.",
                data=data,
                feature_ids=ids[missing_field_mask].tolist(),
                details=[f"Required field: {field}"],
            )
        )

    geometry_types = geometry[~missing_mask].geom_type.dropna().unique().tolist()
    if len(geometry_types) > 1:
        issues.append(
            _make_issue(
                key="mixed_geometry_types",
                title="Mixed geometry types",
                severity="warning",
                description="This layer contains more than one geometry type. Some tools expect a consistent type.",
                data=data,
                feature_ids=ids[~missing_mask].tolist(),
                details=[f"Types found: {', '.join(sorted(map(str, geometry_types)))}"],
            )
        )

    if data.crs is None:
        issues.append(
            _make_issue(
                key="missing_crs",
                title="Coordinate reference system is unknown",
                severity="warning",
                description="The file does not identify how its coordinates map to places on Earth. Confirm the correct CRS before using spatial results.",
                data=data,
                feature_ids=[],
                details=["No CRS was declared by the selected layer."],
                count=len(data),
            )
        )
    elif data.crs.is_geographic and not geometry.empty:
        bounds = geometry[valid_geometry_mask].bounds
        outside = (
            (bounds["minx"] < -180)
            | (bounds["maxx"] > 180)
            | (bounds["miny"] < -90)
            | (bounds["maxy"] > 90)
        )
        outside_ids = ids.loc[bounds.index[outside.to_numpy()]].tolist()
        issues.append(
            _make_issue(
                key="geographic_bounds",
                title="Coordinates outside longitude/latitude bounds",
                severity="warning",
                description="For a declared geographic CRS, coordinates should generally fall within longitude −180..180 and latitude −90..90. This is a plausibility check, not proof that the CRS is correct.",
                data=data,
                feature_ids=outside_ids,
            )
        )

    return issues
