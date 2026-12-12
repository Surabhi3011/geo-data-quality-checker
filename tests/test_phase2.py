from __future__ import annotations

import json
from pathlib import Path
from threading import Event

import geopandas as gpd
import pytest
from shapely.geometry import Point

import geo_quality.batch as batch
from geo_quality.batch import batch_report_csv_bytes, batch_report_json_bytes, run_batch_scan
from geo_quality.history import RevisionHistory
from geo_quality.io import GeoDataError
from geo_quality.repairs import compare_geometry_changes


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEMO_NAME = "demo_issues.geojson"
DEMO_BYTES = (PROJECT_DIR / "sample_data" / DEMO_NAME).read_bytes()


def test_batch_scan_reports_findings_and_combines_recurring_categories() -> None:
    result = run_batch_scan([(DEMO_NAME, DEMO_BYTES), ("copy.geojson", DEMO_BYTES)], {"version": 1, "name": "Empty", "rules": []})

    assert result["completed_files"] == 2
    assert result["total_files"] == 2
    assert len(result["rows"]) == 2
    assert all(row["feature_count"] == 6 for row in result["rows"])
    invalid = next(item for item in result["recurring_findings"] if item["key"] == "invalid_geometry")
    assert invalid == {
        "key": "invalid_geometry",
        "title": "Invalid geometry",
        "files_affected": 2,
        "layers_affected": 2,
        "instances": 2,
        "files": ["copy.geojson", DEMO_NAME],
    }
    assert json.loads(batch_report_json_bytes(result))["recurring_findings"]
    assert b"demo_issues.geojson" in batch_report_csv_bytes(result)
    assert len(result["sources"]) == 2


def test_batch_scan_handles_unsupported_and_corrupt_files_without_stopping() -> None:
    result = run_batch_scan(
        [("coordinates.csv", b"x,y\n1,2\n"), ("corrupt.geojson", b"not geojson")],
        {"version": 1, "name": "Empty", "rules": []},
    )

    assert result["completed_files"] == 2
    assert [row["status"] for row in result["rows"]] == ["Could not scan", "Could not scan"]
    assert "coordinate-column and CRS choices" in result["rows"][0]["error"]
    assert result["sources"] == {}


def test_batch_scans_every_vector_layer_in_a_geopackage(tmp_path) -> None:
    path = tmp_path / "layers.gpkg"
    for layer, x in [("first", 1), ("second", 2)]:
        frame = gpd.GeoDataFrame({"name": [layer]}, geometry=[Point(x, x)], crs="EPSG:4326")
        frame.to_file(path, layer=layer, driver="GPKG", engine="pyogrio", mode="w" if layer == "first" else "a")

    result = run_batch_scan([("layers.gpkg", path.read_bytes())], {"version": 1, "name": "Empty", "rules": []})

    assert [row["layer"] for row in result["rows"]] == ["first", "second"]
    assert len(result["sources"]) == 2


def test_batch_scan_marks_rules_that_do_not_fit_a_file_as_partial() -> None:
    rules = {"version": 1, "name": "Requires speed", "rules": [{"id": "speed", "kind": "required", "field": "speed"}]}
    result = run_batch_scan([(DEMO_NAME, DEMO_BYTES)], rules)

    assert result["rows"][0]["status"] == "Partial: review rules"
    assert "unknown field 'speed'" in result["rows"][0]["error"]
    assert result["rows"][0]["finding_categories"] > 0


def test_batch_scan_stops_between_files_when_cancelled() -> None:
    cancel = Event()
    progress = []

    def cancel_after_first_file(done: int, total: int, name: str) -> None:
        progress.append((done, total, name))
        cancel.set()

    result = run_batch_scan(
        [(DEMO_NAME, DEMO_BYTES), ("second.geojson", DEMO_BYTES)],
        {"version": 1, "name": "Empty", "rules": []},
        cancel_event=cancel,
        progress_callback=cancel_after_first_file,
    )

    assert progress == [(1, 2, DEMO_NAME)]
    assert result["completed_files"] == 1
    assert result["cancelled"] is True
    assert len(result["rows"]) == 1


def test_batch_scan_enforces_file_count_and_combined_size(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(GeoDataError, match="no more than"):
        run_batch_scan([(f"{index}.geojson", b"x") for index in range(batch.MAX_BATCH_FILES + 1)], {})

    monkeypatch.setattr(batch, "MAX_BATCH_BYTES", 4)
    with pytest.raises(GeoDataError, match="250 MB limit"):
        run_batch_scan([("one.geojson", b"12345")], {})


def test_revision_history_supports_undo_redo_revert_and_branching() -> None:
    original = gpd.GeoDataFrame({"v": [0]}, geometry=[Point(0, 0)], crs="EPSG:4326")
    first = gpd.GeoDataFrame({"v": [1]}, geometry=[Point(1, 1)], crs="EPSG:4326")
    second = gpd.GeoDataFrame({"v": [2]}, geometry=[Point(2, 2)], crs="EPSG:4326")
    branch = gpd.GeoDataFrame({"v": [3]}, geometry=[Point(3, 3)], crs="EPSG:4326")
    history = RevisionHistory(original)

    history.commit(first, [{"action": "first", "affected_count": 1}])
    history.commit(second, [{"action": "first", "affected_count": 1}, {"action": "second", "affected_count": 1}])
    restored, audit = history.undo()
    assert restored["v"].tolist() == [1]
    assert [item["action"] for item in audit] == ["first"]
    restored, _ = history.redo()
    assert restored["v"].tolist() == [2]
    restored, audit = history.revert_to_original()
    assert restored["v"].tolist() == [0]
    assert audit == []
    history.commit(branch, [{"action": "branch", "affected_count": 1}])
    assert history.can_redo is False
    restored, _ = history.undo()
    assert restored["v"].tolist() == [0]


def test_revision_history_keeps_a_bounded_number_of_states() -> None:
    data = gpd.GeoDataFrame({"v": [0]}, geometry=[Point(0, 0)], crs="EPSG:4326")
    history = RevisionHistory(data, max_states=3)
    for value in range(1, 6):
        next_data = gpd.GeoDataFrame({"v": [value]}, geometry=[Point(value, value)], crs="EPSG:4326")
        history.commit(next_data, [{"action": str(value)}])

    assert len(history.snapshots) == 3
    assert history.index == 2
    assert history.undo()[0]["v"].tolist() == [4]
    assert history.undo()[0]["v"].tolist() == [3]
    assert not history.can_undo


def test_geometry_change_summary_lists_removed_changed_and_added_ids() -> None:
    before = gpd.GeoDataFrame(
        {"gdc_id": ["same", "removed"]},
        geometry=[Point(0, 0), Point(1, 1)],
        crs="EPSG:4326",
    )
    after = gpd.GeoDataFrame(
        {"gdc_id": ["same", "added"]},
        geometry=[Point(0, 1), Point(2, 2)],
        crs="EPSG:4326",
    )

    changes = compare_geometry_changes(before, after, "gdc_id")

    assert changes == {
        "removed_feature_ids": ["removed"],
        "changed_geometry_ids": ["same"],
        "added_feature_ids": ["added"],
    }
