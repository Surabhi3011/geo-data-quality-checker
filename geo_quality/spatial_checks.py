"""Optional topology and network checks for projected vector data."""

from __future__ import annotations

from typing import Any

import geopandas as gpd
import pandas as pd
import shapely


def _issue(
    key: str,
    title: str,
    description: str,
    feature_ids: list[str] | None = None,
    *,
    severity: str = "warning",
    details: list[str] | None = None,
    overlay_geometries: list[Any] | None = None,
    count: int | None = None,
) -> dict[str, Any]:
    ids = feature_ids or []
    return {
        "key": key,
        "title": title,
        "severity": severity,
        "description": description,
        "count": int(count if count is not None else len(ids)),
        "feature_ids": ids,
        "examples": ids[:5],
        "details": (details or [])[:10],
        "overlay_geometries": overlay_geometries or [],
    }


def _projected_crs_issue() -> dict[str, Any]:
    return _issue(
        "spatial_units",
        "Spatial checks need a projected CRS",
        "Area and distance checks require a known projected CRS. Reproject the layer and run these checks again.",
        severity="warning",
        details=["No planar distance or area calculation was performed."],
        count=1,
    )


def _polygon_checks(
    data: gpd.GeoDataFrame,
    feature_id_column: str,
    min_sliver_area: float,
) -> list[dict[str, Any]]:
    geometry = data.geometry
    valid = ~geometry.isna() & ~geometry.is_empty & geometry.is_valid
    polygon_mask = valid & geometry.geom_type.isin(["Polygon", "MultiPolygon"])
    polygons = data.loc[polygon_mask]
    ids = data[feature_id_column].astype(str)
    pairs: list[tuple[int, int, float]] = []

    if len(polygons) > 1:
        geometries = polygons.geometry.array
        candidate_pairs = polygons.sindex.query(geometries, predicate="intersects")
        pair_keys = sorted(
            {
                (min(int(left), int(right)), max(int(left), int(right)))
                for left, right in zip(candidate_pairs[0], candidate_pairs[1])
                if left != right
            }
        )
        for left, right in pair_keys:
            try:
                area = float(geometries[left].intersection(geometries[right]).area)
            except Exception:
                continue
            if area > 0:
                pairs.append((left, right, area))

    overlapping_positions = sorted({position for left, right, _ in pairs for position in (left, right)})
    polygon_rows = polygons.index.to_list()
    overlapping_ids = [str(ids.loc[polygon_rows[position]]) for position in overlapping_positions]
    findings = [
        _issue(
            "polygon_overlaps",
            "Overlapping polygons",
            "Polygon features share positive-area geometry. Overlaps may be valid for this layer, so review them before changing data.",
            overlapping_ids,
            details=[f"Intersecting pairs: {len(pairs)}"],
        )
    ]

    sliver_pairs = [(left, right, area) for left, right, area in pairs if area <= min_sliver_area]
    sliver_positions = sorted({position for left, right, _ in sliver_pairs for position in (left, right)})
    sliver_ids = [str(ids.loc[polygon_rows[position]]) for position in sliver_positions]
    findings.append(
        _issue(
            "small_polygon_overlaps",
            "Small-area polygon overlaps",
            "These overlapping polygons have intersection areas at or below the configured sliver threshold.",
            sliver_ids,
            severity="info",
            details=[f"Threshold: {min_sliver_area:g} squared layer units", f"Intersecting pairs: {len(sliver_pairs)}"],
        )
    )
    return findings


def _line_network_checks(
    data: gpd.GeoDataFrame,
    feature_id_column: str,
    line_tolerance: float,
) -> list[dict[str, Any]]:
    geometry = data.geometry
    valid = ~geometry.isna() & ~geometry.is_empty & geometry.is_valid
    line_mask = valid & geometry.geom_type.isin(["LineString", "MultiLineString"])
    line_data = data.loc[line_mask]
    if line_data.empty:
        return [
            _issue(
                "disconnected_lines",
                "Disconnected line segments",
                "No line features were available for the network-connectivity check.",
                severity="info",
                count=0,
            )
        ]

    endpoint_points: list[Any] = []
    endpoint_features: list[int] = []
    feature_rows = line_data.index.to_list()
    for local_index, geometry_value in enumerate(line_data.geometry):
        parts = list(geometry_value.geoms) if geometry_value.geom_type == "MultiLineString" else [geometry_value]
        for part in parts:
            coordinates = list(part.coords)
            if coordinates:
                endpoint_points.append(shapely.Point(coordinates[0]))
                endpoint_features.append(local_index)
                endpoint_points.append(shapely.Point(coordinates[-1]))
                endpoint_features.append(local_index)

    connected_features: set[int] = set()
    if len(endpoint_points) > 1:
        endpoint_array = endpoint_points
        point_index = shapely.STRtree(endpoint_array)
        neighbors = point_index.query(endpoint_array, predicate="dwithin", distance=line_tolerance)
        for left, right in zip(neighbors[0], neighbors[1]):
            if left != right and endpoint_features[left] != endpoint_features[right]:
                connected_features.add(endpoint_features[left])
                connected_features.add(endpoint_features[right])

    disconnected_rows = [feature_rows[index] for index in range(len(feature_rows)) if index not in connected_features]
    disconnected_ids = data.loc[disconnected_rows, feature_id_column].astype(str).tolist()
    return [
        _issue(
            "disconnected_lines",
            "Disconnected line segments",
            "These line features have no endpoint connected to another line feature within the configured tolerance.",
            disconnected_ids,
            details=[f"Endpoint tolerance: {line_tolerance:g} layer units"],
        )
    ]


def _boundary_checks(
    data: gpd.GeoDataFrame,
    boundary: gpd.GeoDataFrame,
    feature_id_column: str,
    min_gap_area: float,
) -> list[dict[str, Any]]:
    if data.crs is None or boundary.crs is None:
        return [
            _issue(
                "boundary_crs_unknown",
                "Boundary checks need known coordinate systems",
                "Both the data and boundary layers need declared CRSs before they can be compared.",
                severity="warning",
                count=1,
            )
        ]

    aligned = boundary.to_crs(data.crs) if boundary.crs != data.crs else boundary
    boundary_geometry = aligned.geometry
    boundary_valid = ~boundary_geometry.isna() & ~boundary_geometry.is_empty
    polygon_candidates = boundary_geometry[boundary_valid & boundary_geometry.geom_type.isin(["Polygon", "MultiPolygon"])]
    invalid_boundary_count = int((~polygon_candidates.is_valid).sum())
    boundary_polygons = polygon_candidates[polygon_candidates.is_valid]
    findings: list[dict[str, Any]] = []
    if invalid_boundary_count:
        findings.append(
            _issue(
                "invalid_boundary_polygons",
                "Invalid boundary polygons skipped",
                "Invalid polygon features in the boundary layer were excluded from the boundary checks.",
                severity="warning",
                details=[f"Invalid polygon features: {invalid_boundary_count}"],
                count=invalid_boundary_count,
            )
        )
    if boundary_polygons.empty:
        findings.append(
            _issue(
                "boundary_not_polygon",
                "Boundary layer needs polygon geometry",
                "The selected boundary layer does not contain any polygon features.",
                severity="warning",
                count=1,
            )
        )
        return findings

    try:
        boundary_union = shapely.union_all(boundary_polygons.array)
    except Exception as exc:
        findings.append(
            _issue(
                "boundary_union_failed",
                "Boundary layer could not be combined",
                "The selected boundary polygons could not be combined safely, so containment and coverage checks were skipped.",
                severity="warning",
                details=[str(exc)[:300]],
                count=1,
            )
        )
        return findings
    data_geometry = data.geometry
    data_valid = ~data_geometry.isna() & ~data_geometry.is_empty
    outside_mask = pd.Series(False, index=data.index)
    containment_candidates = data_valid & data_geometry.is_valid
    invalid_data_count = int((data_valid & ~data_geometry.is_valid).sum())
    if containment_candidates.any():
        try:
            covered = shapely.covered_by(data_geometry[containment_candidates].array, boundary_union)
            outside_mask.loc[data_geometry[containment_candidates].index] = ~covered
        except Exception as exc:
            findings.append(
                _issue(
                    "boundary_containment_failed",
                    "Boundary containment check failed",
                    "Some input geometries could not be compared with the selected boundary.",
                    severity="warning",
                    details=[str(exc)[:300]],
                    count=1,
                )
            )
    if invalid_data_count:
        invalid_ids = data.loc[data_valid & ~data_geometry.is_valid, feature_id_column].astype(str).tolist()
        findings.append(
            _issue(
                "boundary_invalid_input_geometries",
                "Invalid input geometries skipped by boundary check",
                "Invalid input geometries were not evaluated for boundary containment.",
                invalid_ids,
                severity="warning",
            )
        )
    outside_ids = data.loc[outside_mask, feature_id_column].astype(str).tolist()
    outside_finding = _issue(
        "outside_boundary",
        "Features outside the boundary",
        "These features are not fully covered by the selected boundary layer.",
        outside_ids,
    )

    data_polygons = data_geometry[containment_candidates & data_geometry.geom_type.isin(["Polygon", "MultiPolygon"])]
    if data_polygons.empty:
        findings.extend([
            outside_finding,
            _issue(
                "coverage_gaps",
                "Coverage gaps",
                "No valid polygon features were available for the boundary coverage check.",
                severity="info",
                count=0,
            ),
        ])
        return findings

    try:
        coverage = shapely.union_all(data_polygons.array)
        gap_geometry = boundary_union.difference(coverage)
    except Exception as exc:
        findings.extend(
            [
                outside_finding,
                _issue(
                    "coverage_gap_calculation_failed",
                    "Coverage gaps could not be calculated",
                    "The boundary and input polygon coverage could not be compared safely.",
                    severity="warning",
                    details=[str(exc)[:300]],
                    count=1,
                ),
            ]
        )
        return findings
    if gap_geometry.is_empty:
        gaps: list[Any] = []
    elif gap_geometry.geom_type == "Polygon":
        gaps = [gap_geometry] if gap_geometry.area > min_gap_area else []
    elif gap_geometry.geom_type == "MultiPolygon":
        gaps = [part for part in gap_geometry.geoms if part.area > min_gap_area]
    elif gap_geometry.geom_type == "GeometryCollection":
        gaps = [
            part
            for part in gap_geometry.geoms
            if part.geom_type == "Polygon" and part.area > min_gap_area
        ]
    else:
        gaps = []

    gap_finding = _issue(
        "coverage_gaps",
        "Coverage gaps",
        "Parts of the selected boundary are not covered by the union of the input polygons.",
        severity="warning",
        details=[f"Minimum reported gap area: {min_gap_area:g} squared layer units", f"Total gap area: {sum(part.area for part in gaps):g}"],
        overlay_geometries=gaps[:100],
        count=len(gaps),
    )
    findings.extend([outside_finding, gap_finding])
    return findings


def run_spatial_checks(
    data: gpd.GeoDataFrame,
    feature_id_column: str,
    *,
    boundary: gpd.GeoDataFrame | None = None,
    line_tolerance: float = 1.0,
    min_sliver_area: float = 1.0,
    min_gap_area: float = 1.0,
) -> list[dict[str, Any]]:
    """Run opt-in polygon, network, and optional boundary topology checks."""
    if data.crs is None or data.crs.is_geographic:
        return [_projected_crs_issue()]

    findings = _polygon_checks(data, feature_id_column, min_sliver_area)
    findings.extend(_line_network_checks(data, feature_id_column, line_tolerance))
    if boundary is not None:
        findings.extend(_boundary_checks(data, boundary, feature_id_column, min_gap_area))
    return findings
