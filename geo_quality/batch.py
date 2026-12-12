"""Bounded, read-only batch scanning and portable summaries."""

from __future__ import annotations

import csv
import io
import json
from threading import Event
from typing import Any, Callable, Iterable

import geopandas as gpd

from geo_quality.checks import run_checks
from geo_quality.io import GeoDataError, list_vector_layers, load_vector_data
from geo_quality.rules import parse_rule_set, run_custom_rules

MAX_BATCH_FILES = 20
MAX_BATCH_BYTES = 250 * 1024 * 1024
SUPPORTED_BATCH_EXTENSIONS = {".geojson", ".json", ".gpkg", ".zip", ".kml", ".kmz"}


def _feature_fields(data: gpd.GeoDataFrame, feature_id_column: str) -> list[str]:
    return [column for column in data.columns if column not in {data.geometry.name, feature_id_column}]


def run_batch_scan(
    files: Iterable[tuple[str, bytes]],
    rule_set: dict[str, Any],
    *,
    cancel_event: Event | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Scan each supported file/layer without applying any repairs."""
    files = list(files)
    if len(files) > MAX_BATCH_FILES:
        raise GeoDataError(f"Select no more than {MAX_BATCH_FILES} files for one batch.")
    if sum(len(content) for _, content in files) > MAX_BATCH_BYTES:
        raise GeoDataError("The combined batch size exceeds the 250 MB limit.")

    rows: list[dict[str, Any]] = []
    sources: dict[str, dict[str, Any]] = {}
    total = len(files)
    completed = 0
    cancelled = False

    for file_index, (name, content) in enumerate(files):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        try:
            extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if extension == ".csv":
                raise GeoDataError("CSV batch scans need coordinate-column and CRS choices; scan this file individually.")
            if extension not in SUPPORTED_BATCH_EXTENSIONS:
                raise GeoDataError("This file type is not supported in batch scans.")
            layers = list_vector_layers(name, content)
            if not layers:
                raise GeoDataError("No vector layers were found in this file.")
        except GeoDataError as exc:
            rows.append(
                {
                    "source_key": "",
                    "file": name,
                    "layer": "",
                    "status": "Could not scan",
                    "feature_count": 0,
                    "finding_categories": 0,
                    "finding_instances": 0,
                    "findings": [],
                    "error": str(exc),
                }
            )
            completed = file_index + 1
            if progress_callback:
                progress_callback(completed, total, name)
            continue

        for layer_index, layer in enumerate(layers):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            source_key = f"batch-{file_index + 1:03d}-layer-{layer_index + 1:03d}"
            try:
                data = load_vector_data(name, content, layer)
                feature_id_column = data.attrs["gdc_feature_id_column"]
                fields = _feature_fields(data, feature_id_column)
                issues = run_checks(data, [], feature_id_column)
                status = "Scanned"
                rule_error = ""
                try:
                    validated_rules = parse_rule_set(json.dumps(rule_set), fields)
                    issues.extend(run_custom_rules(data, validated_rules, feature_id_column))
                except ValueError as exc:
                    status = "Partial: review rules"
                    rule_error = str(exc)

                findings = [
                    {"key": issue["key"], "title": issue["title"], "count": int(issue["count"])}
                    for issue in issues
                    if issue["count"] > 0
                ]
                rows.append(
                    {
                        "source_key": source_key,
                        "file": name,
                        "layer": layer,
                        "status": status,
                        "feature_count": len(data),
                        "finding_categories": len(findings),
                        "finding_instances": sum(item["count"] for item in findings),
                        "findings": findings,
                        "error": rule_error,
                    }
                )
                sources[source_key] = {"name": name, "content": content, "layer": layer}
            except Exception as exc:
                rows.append(
                    {
                        "source_key": "",
                        "file": name,
                        "layer": layer,
                        "status": "Could not scan",
                        "feature_count": 0,
                        "finding_categories": 0,
                        "finding_instances": 0,
                        "findings": [],
                        "error": str(exc),
                    }
                )

        completed = file_index + 1
        if progress_callback:
            progress_callback(completed, total, name)

    return {
        "rows": rows,
        "sources": sources,
        "recurring_findings": aggregate_batch_findings(rows),
        "completed_files": completed,
        "total_files": total,
        "cancelled": cancelled,
    }


def aggregate_batch_findings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    recurring: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row["status"] == "Could not scan":
            continue
        for finding in row["findings"]:
            entry = recurring.setdefault(
                finding["key"],
                {
                    "key": finding["key"],
                    "title": finding["title"],
                    "files_affected": set(),
                    "layers_affected": 0,
                    "instances": 0,
                },
            )
            entry["files_affected"].add(row["file"])
            entry["layers_affected"] += 1
            entry["instances"] += finding["count"]

    result = [
        {
            **entry,
            "files_affected": len(entry["files_affected"]),
            "files": sorted(entry["files_affected"]),
        }
        for entry in recurring.values()
    ]
    return sorted(result, key=lambda item: (-item["files_affected"], -item["instances"], item["key"]))


def batch_report_json_bytes(result: dict[str, Any]) -> bytes:
    """Encode a batch summary without embedding source files or geometries."""
    payload = {
        "completed_files": result["completed_files"],
        "total_files": result["total_files"],
        "cancelled": result["cancelled"],
        "items": result["rows"],
        "recurring_findings": result["recurring_findings"],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")


def batch_report_csv_bytes(result: dict[str, Any]) -> bytes:
    """Encode one CSV row per file/layer scanned."""
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "file",
            "layer",
            "status",
            "feature_count",
            "finding_categories",
            "finding_instances",
            "findings",
            "error",
        ],
    )
    writer.writeheader()
    for row in result["rows"]:
        writer.writerow(
            {
                **{key: row.get(key, "") for key in writer.fieldnames if key != "findings"},
                "findings": "; ".join(f"{item['title']} ({item['count']})" for item in row["findings"]),
            }
        )
    return output.getvalue().encode("utf-8-sig")
