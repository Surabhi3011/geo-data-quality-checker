from __future__ import annotations

import io
import json
import zipfile

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, Polygon, box

from geo_quality.io import GeoDataError, list_vector_layers, load_csv_points, load_vector_data
from geo_quality.rules import parse_rule_set, run_custom_rules
from geo_quality.spatial_checks import run_spatial_checks


def _shapefile_zip(tmp_path) -> bytes:
    frame = gpd.GeoDataFrame(
        {"asset": ["A-1", "A-2"]},
        geometry=[Point(1, 2), Point(3, 4)],
        crs="EPSG:4326",
    )
    path = tmp_path / "assets.shp"
    frame.to_file(path, driver="ESRI Shapefile", engine="pyogrio")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for companion in tmp_path.glob("assets.*"):
            archive.write(companion, companion.name)
    return output.getvalue()


def _kml_bytes() -> bytes:
    return b'''<?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2"><Document>
      <Placemark><name>marker</name><Point><coordinates>-73.9,40.7,0</coordinates></Point></Placemark>
    </Document></kml>'''


def test_zipped_shapefile_layer_load_round_trip(tmp_path) -> None:
    encoded = _shapefile_zip(tmp_path)
    layers = list_vector_layers("assets.zip", encoded)
    loaded = load_vector_data("assets.zip", encoded, layers[0])

    assert layers == ["assets.shp"]
    assert len(loaded) == 2
    assert loaded.crs.to_epsg() == 4326
    assert "asset" in loaded.columns
    assert loaded.attrs["gdc_feature_id_column"] in loaded.columns


def test_zip_shapefile_rejects_missing_required_companion() -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("roads.shp", b"not a real shape file")

    with pytest.raises(GeoDataError, match=r"\.shp, \.shx, and \.dbf"):
        list_vector_layers("roads.zip", output.getvalue())


def test_zip_shapefile_rejects_unsafe_member_path() -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("../escape.shp", b"x")
        archive.writestr("../escape.shx", b"x")
        archive.writestr("../escape.dbf", b"x")

    with pytest.raises(GeoDataError, match="unsafe file path"):
        list_vector_layers("roads.zip", output.getvalue())


def test_kml_and_kmz_are_readable() -> None:
    kml = _kml_bytes()
    layers = list_vector_layers("marker.kml", kml)
    loaded = load_vector_data("marker.kml", kml, layers[0])

    assert len(loaded) == 1
    assert loaded.geometry.iloc[0].geom_type == "Point"
    assert loaded.crs.to_epsg() == 4326

    kmz_buffer = io.BytesIO()
    with zipfile.ZipFile(kmz_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("doc.kml", kml)
    kmz = kmz_buffer.getvalue()
    kmz_layers = list_vector_layers("marker.kmz", kmz)
    kmz_loaded = load_vector_data("marker.kmz", kmz, kmz_layers[0])
    assert len(kmz_loaded) == 1


def test_csv_coordinates_require_explicit_columns_and_crs_and_keep_bad_rows() -> None:
    payload = b"id,easting,northing\nA,10,20\nB,not-a-number,30\n"
    loaded = load_csv_points("points.csv", payload, "easting", "northing", "EPSG:3857")

    assert loaded.crs.to_epsg() == 3857
    assert loaded["id"].tolist() == ["A", "B"]
    assert loaded.geometry.iloc[0].equals(Point(10, 20))
    assert pd.isna(loaded.geometry.iloc[1])
    with pytest.raises(GeoDataError, match="valid CRS"):
        load_csv_points("points.csv", payload, "easting", "northing", "not-a-crs")


def test_rule_set_validation_and_custom_findings() -> None:
    data = gpd.GeoDataFrame(
        {
            "status": ["active", "retired", " "],
            "score": [5, -1, "unknown"],
        },
        geometry=[Point(0, 0), Point(1, 1), None],
        crs="EPSG:3857",
    )
    data["gdc_id"] = ["a", "b", "c"]
    fields = ["status", "score"]
    rules = parse_rule_set(
        json.dumps(
            {
                "name": "Assets",
                "rules": [
                    {"id": "status-required", "kind": "required", "field": "status"},
                    {"id": "status-values", "kind": "allowed_values", "field": "status", "values": ["active"]},
                    {"id": "score-range", "kind": "numeric_range", "field": "score", "min": 0, "max": 10},
                    {"id": "points-only", "kind": "geometry_type", "geometry_type": "Point"},
                ],
            }
        ),
        fields,
    )
    findings = {finding["key"]: finding for finding in run_custom_rules(data, rules, "gdc_id")}

    assert findings["custom::status-required"]["feature_ids"] == ["c"]
    assert findings["custom::status-values"]["feature_ids"] == ["b"]
    assert findings["custom::score-range"]["feature_ids"] == ["b", "c"]
    assert findings["custom::points-only"]["feature_ids"] == []


@pytest.mark.parametrize(
    "rules, message",
    [
        ([{"id": "same", "kind": "required", "field": "name"}, {"id": "same", "kind": "required", "field": "name"}], "repeats rule id"),
        ([{"kind": "numeric_range", "field": "name", "min": float("nan")}], "finite numbers"),
        ([{"kind": "min_area", "value": float("inf")}], "finite"),
        ([{"kind": "required", "field": "missing"}], "unknown field"),
    ],
)
def test_invalid_rule_sets_are_rejected(rules: list[dict], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_rule_set(json.dumps({"rules": rules}), ["name"])


def test_spatial_checks_find_polygon_overlap_sliver_boundary_and_gaps() -> None:
    data = gpd.GeoDataFrame(
        {"gdc_id": ["inside-1", "inside-2", "outside"]},
        geometry=[box(0, 0, 2, 2), box(1.5, 0, 3, 2), box(5, 0, 6, 1)],
        crs="EPSG:3857",
    )
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 4, 4)], crs="EPSG:3857")

    findings = {
        finding["key"]: finding
        for finding in run_spatial_checks(
            data,
            "gdc_id",
            boundary=boundary,
            min_sliver_area=1.1,
            min_gap_area=0.5,
        )
    }

    assert findings["polygon_overlaps"]["feature_ids"] == ["inside-1", "inside-2"]
    assert findings["small_polygon_overlaps"]["feature_ids"] == ["inside-1", "inside-2"]
    assert findings["outside_boundary"]["feature_ids"] == ["outside"]
    assert findings["coverage_gaps"]["count"] > 0
    assert findings["coverage_gaps"]["overlay_geometries"]


def test_spatial_checks_find_disconnected_line_features() -> None:
    data = gpd.GeoDataFrame(
        {"gdc_id": ["a", "b", "c"]},
        geometry=[
            LineString([(0, 0), (1, 0)]),
            LineString([(1.02, 0), (2, 0)]),
            LineString([(10, 0), (11, 0)]),
        ],
        crs="EPSG:3857",
    )

    findings = {finding["key"]: finding for finding in run_spatial_checks(data, "gdc_id", line_tolerance=0.05)}
    assert findings["disconnected_lines"]["feature_ids"] == ["c"]


def test_spatial_checks_do_not_use_geographic_units_even_for_boundary_gaps() -> None:
    data = gpd.GeoDataFrame({"gdc_id": ["a"]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:4326")
    boundary = gpd.GeoDataFrame(geometry=[box(-1, -1, 2, 2)], crs="EPSG:4326")

    findings = run_spatial_checks(data, "gdc_id", boundary=boundary)

    assert [finding["key"] for finding in findings] == ["spatial_units"]
    assert findings[0]["count"] == 1


def test_boundary_checks_skip_invalid_boundary_features_but_continue_with_valid_ones() -> None:
    data = gpd.GeoDataFrame({"gdc_id": ["inside"]}, geometry=[box(1, 1, 2, 2)], crs="EPSG:3857")
    bow_tie = Polygon([(5, 0), (7, 2), (5, 2), (7, 0), (5, 0)])
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 4, 4), bow_tie], crs="EPSG:3857")

    findings = {finding["key"]: finding for finding in run_spatial_checks(data, "gdc_id", boundary=boundary)}

    assert findings["invalid_boundary_polygons"]["count"] == 1
    assert findings["outside_boundary"]["count"] == 0
    assert findings["coverage_gaps"]["count"] == 1
