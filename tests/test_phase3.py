from __future__ import annotations

import io
import json
import zipfile

import geopandas as gpd
import pytest
from shapely.geometry import Point

from geo_quality.io import GeoDataError
from geo_quality.projects import create_project_bundle, load_project_bundle
from geo_quality.rule_assistant import draft_rules_from_text


def test_offline_rule_drafter_supports_common_explicit_patterns() -> None:
    rules, errors = draft_rules_from_text(
        """asset_id is required
status must be one of active, retired
population between 0 and 100000
geometry type must be Polygon
polygon area at least 0.5
line length at most 100""",
        ["asset_id", "status", "population"],
    )

    assert errors == []
    assert [rule["kind"] for rule in rules["rules"]] == [
        "required",
        "allowed_values",
        "numeric_range",
        "geometry_type",
        "min_area",
        "max_length",
    ]
    assert rules["rules"][1]["values"] == ["active", "retired"]
    assert rules["rules"][2]["min"] == 0
    assert rules["rules"][2]["max"] == 100000


def test_offline_rule_drafter_requires_review_for_unrecognized_lines() -> None:
    rules, errors = draft_rules_from_text("make every row excellent", ["name"])

    assert rules["rules"] == []
    assert len(errors) == 1
    assert "was not recognized" in errors[0]


def test_offline_rule_drafter_assigns_unique_ids_for_repeated_descriptions() -> None:
    rules, errors = draft_rules_from_text("name is required\nname is required", ["name"])

    assert errors == []
    assert [rule["id"] for rule in rules["rules"]] == ["name-is-required", "name-is-required-2"]


def test_project_bundle_round_trip_preserves_source_working_state_rules_and_audit() -> None:
    original = gpd.GeoDataFrame(
        {"asset_id": ["A-1", "A-2"], "status": ["active", "retired"]},
        geometry=[Point(1, 2), Point(3, 4)],
        crs="EPSG:4326",
    )
    original["__gdc_feature_id"] = ["feature-000001", "feature-000002"]
    working = original.copy()
    working.loc[0, "status"] = "reviewed"
    rules = {
        "version": 1,
        "name": "Assets",
        "rules": [{"id": "asset-required", "kind": "required", "field": "asset_id"}],
    }
    audit = [{"action": "Update status", "affected_count": 1}]
    report = {"feature_count": 2, "findings": []}

    bundle = create_project_bundle(
        source_name="C:\\incoming\\assets.geojson",
        source_layer="Assets",
        source_bytes=b'{"type":"FeatureCollection","features":[]}',
        original_data=original,
        working_data=working,
        feature_id_column="__gdc_feature_id",
        rule_set=rules,
        audit_log=audit,
        report=report,
    )
    reopened = load_project_bundle(bundle)

    assert reopened["source_name"] == "assets.geojson"
    assert reopened["source_layer"] == "Assets"
    assert reopened["source_bytes"] == b'{"type":"FeatureCollection","features":[]}'
    assert reopened["original_data"]["__gdc_feature_id"].tolist() == ["feature-000001", "feature-000002"]
    assert reopened["working_data"]["status"].tolist() == ["reviewed", "retired"]
    assert reopened["working_data"].geometry.iloc[1].equals(Point(3, 4))
    assert reopened["working_data"].crs.to_epsg() == 4326
    assert reopened["feature_id_column"] == "__gdc_feature_id"
    assert reopened["rule_set"] == {
        "version": 1,
        "name": "Assets",
        "rules": [
            {"id": "asset-required", "kind": "required", "field": "asset_id", "name": "asset-required"}
        ],
    }
    assert reopened["audit_log"] == audit
    assert reopened["report"] == report


def test_project_bundle_rejects_non_zip_and_unsafe_or_incomplete_archives() -> None:
    with pytest.raises(GeoDataError, match="valid ZIP"):
        load_project_bundle(b"not a project")

    unsafe = io.BytesIO()
    with zipfile.ZipFile(unsafe, "w") as archive:
        archive.writestr("../outside.txt", b"bad")
    with pytest.raises(GeoDataError, match="unsafe archive path"):
        load_project_bundle(unsafe.getvalue())

    incomplete = io.BytesIO()
    with zipfile.ZipFile(incomplete, "w") as archive:
        archive.writestr("manifest.json", b"{}")
    with pytest.raises(GeoDataError, match="incomplete"):
        load_project_bundle(incomplete.getvalue())


def test_project_bundle_requires_source_bytes() -> None:
    data = gpd.GeoDataFrame({"value": [1]}, geometry=[Point(1, 1)], crs="EPSG:4326")
    data["__gdc_feature_id"] = ["feature-000001"]

    with pytest.raises(GeoDataError, match="source bytes are unavailable"):
        create_project_bundle(
            source_name="one.geojson",
            source_layer="Layer",
            source_bytes=b"",
            original_data=data,
            working_data=data,
            feature_id_column="__gdc_feature_id",
            rule_set={"version": 1, "name": "Empty", "rules": []},
            audit_log=[],
            report={},
        )


def test_project_bundle_preserves_a_working_copy_with_no_features() -> None:
    original = gpd.GeoDataFrame(
        {"name": ["one"]},
        geometry=[Point(1, 1)],
        crs="EPSG:4326",
    )
    original["__gdc_feature_id"] = ["feature-000001"]
    empty_working = original.iloc[0:0].copy()

    bundle = create_project_bundle(
        source_name="one.geojson",
        source_layer="Layer",
        source_bytes=b"source",
        original_data=original,
        working_data=empty_working,
        feature_id_column="__gdc_feature_id",
        rule_set={"version": 1, "name": "Empty", "rules": []},
        audit_log=[{"action": "Remove all features", "affected_count": 1}],
        report={"feature_count": 0},
    )

    reopened = load_project_bundle(bundle)
    assert len(reopened["original_data"]) == 1
    assert len(reopened["working_data"]) == 0
    assert reopened["working_data"].crs.to_epsg() == 4326
