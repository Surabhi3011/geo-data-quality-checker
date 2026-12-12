"""Previewable transformations for common vector-data problems."""

from __future__ import annotations

from typing import Any

import geopandas as gpd
import pandas as pd
import shapely

from .checks import _missing_values


def compare_geometry_changes(
    before: gpd.GeoDataFrame,
    after: gpd.GeoDataFrame,
    feature_id_column: str,
) -> dict[str, list[str]]:
    """Compare normalized geometry values by stable session feature ID."""
    before_geometries = {
        str(feature_id): geometry
        for feature_id, geometry in zip(before[feature_id_column], before.geometry)
    }
    after_geometries = {
        str(feature_id): geometry
        for feature_id, geometry in zip(after[feature_id_column], after.geometry)
    }

    def normalized_wkb(geometry: Any) -> bytes | None:
        if geometry is None or shapely.is_missing(geometry):
            return None
        return shapely.to_wkb(shapely.normalize(geometry))

    removed = sorted(set(before_geometries) - set(after_geometries))
    added = sorted(set(after_geometries) - set(before_geometries))
    changed = sorted(
        feature_id
        for feature_id in set(before_geometries) & set(after_geometries)
        if normalized_wkb(before_geometries[feature_id]) != normalized_wkb(after_geometries[feature_id])
    )
    return {
        "removed_feature_ids": removed,
        "changed_geometry_ids": changed,
        "added_feature_ids": added,
    }


def preview_repairs(
    data: gpd.GeoDataFrame,
    *,
    remove_empty: bool = False,
    remove_duplicates: bool = False,
    repair_invalid: bool = False,
    drop_missing_required: bool = False,
    required_fields: list[str] | None = None,
) -> tuple[gpd.GeoDataFrame, list[dict[str, Any]]]:
    """Apply selected operations to a copy and return the candidate plus audit details."""
    required_fields = required_fields or []
    candidate = data.copy()
    audit: list[dict[str, Any]] = []

    if remove_empty:
        geometry = candidate.geometry
        mask = geometry.isna() | geometry.is_empty
        affected = int(mask.sum())
        candidate = candidate.loc[~mask].copy()
        if affected:
            audit.append({"action": "Remove missing or empty geometries", "affected_count": affected})

    if remove_duplicates:
        geometry = candidate.geometry
        mask_valid = ~geometry.isna() & ~geometry.is_empty
        duplicate_mask = pd.Series(False, index=candidate.index)
        comparable = geometry[mask_valid]
        if not comparable.empty:
            encoded = shapely.to_wkb(shapely.normalize(comparable.array), hex=True)
            duplicate_mask.loc[comparable.index] = pd.Series(encoded, index=comparable.index).duplicated(keep="first")
        affected = int(duplicate_mask.sum())
        candidate = candidate.loc[~duplicate_mask].copy()
        if affected:
            audit.append({"action": "Remove exact duplicate geometries", "affected_count": affected})

    if repair_invalid:
        geometry = candidate.geometry
        invalid_mask = ~geometry.isna() & ~geometry.is_empty & ~geometry.is_valid
        attempted = int(invalid_mask.sum())
        repaired = 0
        failed = 0
        for index in candidate.index[invalid_mask]:
            try:
                fixed = shapely.make_valid(candidate.at[index, candidate.geometry.name])
                if fixed is None or fixed.is_empty:
                    failed += 1
                else:
                    candidate.at[index, candidate.geometry.name] = fixed
                    repaired += 1
            except Exception:
                failed += 1
        if attempted:
            audit.append(
                {
                    "action": "Repair invalid geometries",
                    "affected_count": repaired,
                    "attempted_count": attempted,
                    "failed_count": failed,
                }
            )

    if drop_missing_required and required_fields:
        present_fields = [field for field in required_fields if field in candidate.columns]
        if present_fields:
            mask = pd.Series(False, index=candidate.index)
            for field in present_fields:
                mask = mask | _missing_values(candidate[field])
            affected = int(mask.sum())
            candidate = candidate.loc[~mask].copy()
            if affected:
                audit.append(
                    {
                        "action": "Drop rows missing required values",
                        "affected_count": affected,
                        "fields": present_fields,
                    }
                )

    return candidate, audit
