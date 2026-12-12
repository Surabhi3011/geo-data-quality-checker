from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import Point

from geo_quality.checks import run_checks
from geo_quality.io import (
    GeoDataError,
    list_vector_layers,
    load_vector_data,
    to_geojson_bytes,
    to_geopackage_bytes,
)
from geo_quality.reporting import build_report, report_csv_bytes, report_json_bytes
from geo_quality.repairs import preview_repairs


PROJECT_DIR = Path(__file__).resolve().parents[1]
SAMPLE_FILE = PROJECT_DIR / "sample_data" / "demo_issues.geojson"


@pytest.fixture
def demo_data() -> tuple[gpd.GeoDataFrame, str]:
    data = load_vector_data(SAMPLE_FILE.name, SAMPLE_FILE.read_bytes())
    return data, data.attrs["gdc_feature_id_column"]


def issue_counts(data: gpd.GeoDataFrame, feature_id_column: str, fields: list[str] | None = None) -> dict[str, int]:
    return {issue["key"]: issue["count"] for issue in run_checks(data, fields, feature_id_column)}


def test_demo_finds_expected_problems(demo_data: tuple[gpd.GeoDataFrame, str]) -> None:
    data, feature_id_column = demo_data
    counts = issue_counts(data, feature_id_column, ["asset_id"])

    assert len(data) == 6
    assert counts["empty_geometry"] == 2
    assert counts["invalid_geometry"] == 1
    assert counts["duplicate_geometry"] == 1
    assert counts["missing_field::asset_id"] == 1
    assert counts["mixed_geometry_types"] == 5
    assert counts["geographic_bounds"] == 1


def test_crs_unknown_is_reported_and_bounds_are_skipped() -> None:
    data = gpd.GeoDataFrame({"name": ["unknown CRS"]}, geometry=[Point(10, 10)])
    data["__gdc_feature_id"] = ["feature-1"]

    counts = issue_counts(data, "__gdc_feature_id")

    assert counts["missing_crs"] == 1
    assert "geographic_bounds" not in counts
    with pytest.raises(GeoDataError, match="known CRS"):
        to_geojson_bytes(data, "__gdc_feature_id")


def test_geographic_bounds_check_is_skipped_for_projected_crs() -> None:
    data = gpd.GeoDataFrame(
        {"name": ["projected point"]},
        geometry=[Point(20_000_000, 1_000_000)],
        crs="EPSG:3857",
    )
    data["__gdc_feature_id"] = ["feature-1"]

    assert "geographic_bounds" not in issue_counts(data, "__gdc_feature_id")


def test_repairs_preview_then_remove_expected_findings_without_mutating_source(
    demo_data: tuple[gpd.GeoDataFrame, str],
) -> None:
    original, feature_id_column = demo_data
    candidate, audit = preview_repairs(
        original,
        remove_empty=True,
        remove_duplicates=True,
        repair_invalid=True,
        drop_missing_required=True,
        required_fields=["asset_id"],
    )

    assert len(original) == 6
    assert len(candidate) == 3
    assert [item["affected_count"] for item in audit] == [2, 1, 1]
    remaining = issue_counts(candidate, feature_id_column, ["asset_id"])
    assert remaining["empty_geometry"] == 0
    assert remaining["invalid_geometry"] == 0
    assert remaining["duplicate_geometry"] == 0
    assert remaining["missing_field::asset_id"] == 0


def test_geojson_export_reprojects_to_wgs84() -> None:
    data = gpd.GeoDataFrame(
        {"name": ["near London"]},
        geometry=[Point(111_319.49079327357, 111_325.1428663851)],
        crs="EPSG:3857",
    )

    output = json.loads(to_geojson_bytes(data, "__missing_id"))
    coordinates = output["features"][0]["geometry"]["coordinates"]

    assert coordinates[0] == pytest.approx(1.0, abs=1e-5)
    assert coordinates[1] == pytest.approx(1.0, abs=1e-5)


def test_geopackage_round_trip() -> None:
    data = gpd.GeoDataFrame(
        {"asset_id": ["P-1", "P-2"]},
        geometry=[Point(1, 2), Point(3, 4)],
        crs="EPSG:4326",
    )
    data["__gdc_feature_id"] = ["feature-1", "feature-2"]

    encoded = to_geopackage_bytes(data, "__gdc_feature_id")
    layers = list_vector_layers("roundtrip.gpkg", encoded)
    reopened = load_vector_data("roundtrip.gpkg", encoded, layers[0])

    assert layers == ["cleaned_data"]
    assert len(reopened) == 2
    assert reopened.crs.to_epsg() == 4326
    assert reopened["__gdc_feature_id"].tolist() == ["feature-000001", "feature-000002"]


def test_json_and_csv_reports_include_findings_and_repair_history(
    demo_data: tuple[gpd.GeoDataFrame, str],
) -> None:
    data, feature_id_column = demo_data
    issues = run_checks(data, ["asset_id"], feature_id_column)
    report = build_report(
        source_name="demo_issues.geojson",
        layer_name="GeoJSON features",
        data=data,
        issues=issues,
        audit_log=[{"action": "Remove exact duplicate geometries", "affected_count": 1}],
    )

    decoded = json.loads(report_json_bytes(report))
    rows = list(csv.DictReader(io.StringIO(report_csv_bytes(report).decode("utf-8-sig"))))

    assert decoded["feature_count"] == 6
    assert decoded["repairs_applied"][0]["affected_count"] == 1
    assert any(row["key"] == "invalid_geometry" for row in rows)
