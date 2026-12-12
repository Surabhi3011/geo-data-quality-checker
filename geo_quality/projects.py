"""Portable, local-first project bundles for offline team handoff."""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import geopandas as gpd

from geo_quality.io import GeoDataError, to_geopackage_bytes
from geo_quality.rules import parse_rule_set

PROJECT_FORMAT = "geo-data-quality-checker-project"
PROJECT_VERSION = 1
PROJECT_BUNDLE_MAX_BYTES = 500 * 1024 * 1024
PROJECT_BUNDLE_MAX_FILES = 10
PROJECT_MEMBERS = {
    "manifest.json",
    "source.bin",
    "original.gpkg",
    "working.gpkg",
    "rules.json",
    "audit.json",
    "report.json",
}


def create_project_bundle(
    *,
    source_name: str,
    source_layer: str,
    source_bytes: bytes,
    original_data: gpd.GeoDataFrame,
    working_data: gpd.GeoDataFrame,
    feature_id_column: str,
    rule_set: dict[str, Any],
    audit_log: list[dict[str, Any]],
    report: dict[str, Any],
) -> bytes:
    """Package the source, original/working copies, rules and provenance."""
    if not source_bytes:
        raise GeoDataError("The original source bytes are unavailable for this session. Reload the source file, then save the project.")
    if feature_id_column not in original_data.columns or feature_id_column not in working_data.columns:
        raise GeoDataError("The project is missing its stable session feature ID column.")

    original_gpkg = to_geopackage_bytes(original_data, feature_id_column, preserve_feature_id=True)
    working_gpkg = to_geopackage_bytes(working_data, feature_id_column, preserve_feature_id=True)
    manifest = {
        "format": PROJECT_FORMAT,
        "version": PROJECT_VERSION,
        "source_name": Path(source_name.replace("\\", "/")).name,
        "source_layer": str(source_layer),
        "feature_id_column": feature_id_column,
        "original_layer": "cleaned_data",
        "working_layer": "cleaned_data",
    }
    members = {
        "manifest.json": json.dumps(manifest, indent=2).encode("utf-8"),
        "source.bin": source_bytes,
        "original.gpkg": original_gpkg,
        "working.gpkg": working_gpkg,
        "rules.json": json.dumps(rule_set, indent=2, ensure_ascii=False).encode("utf-8"),
        "audit.json": json.dumps(audit_log, indent=2, ensure_ascii=False).encode("utf-8"),
        "report.json": json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8"),
    }
    uncompressed_size = sum(len(content) for content in members.values())
    if uncompressed_size > PROJECT_BUNDLE_MAX_BYTES:
        raise GeoDataError("The project contents exceed the 500 MB bundle limit.")

    output = io.BytesIO()
    try:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for member_name, content in members.items():
                archive.writestr(member_name, content)
    except Exception as exc:
        raise GeoDataError(f"Could not create the project bundle: {exc}") from exc
    if output.tell() > PROJECT_BUNDLE_MAX_BYTES:
        raise GeoDataError("The compressed project bundle exceeds the 500 MB limit.")
    return output.getvalue()


def _read_project_layer(content: bytes, layer: str, feature_id_column: str) -> gpd.GeoDataFrame:
    path: Path | None = None
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "project_data.gpkg"
            path.write_bytes(content)
            data = gpd.read_file(path, layer=layer, engine="pyogrio")
    except Exception as exc:
        raise GeoDataError(f"Could not read the {layer} layer in this project: {exc}") from exc
    if feature_id_column not in data.columns:
        raise GeoDataError(f"The {layer} layer is missing its saved feature IDs.")
    data[feature_id_column] = data[feature_id_column].astype(str)
    data.attrs["gdc_feature_id_column"] = feature_id_column
    return data


def load_project_bundle(content: bytes) -> dict[str, Any]:
    """Validate a project archive and restore its geospatial working state."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError) as exc:
        raise GeoDataError("This project file is not a valid ZIP bundle.") from exc

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > PROJECT_BUNDLE_MAX_FILES:
            raise GeoDataError(f"The project contains too many files (limit: {PROJECT_BUNDLE_MAX_FILES}).")
        if sum(info.file_size for info in infos) > PROJECT_BUNDLE_MAX_BYTES:
            raise GeoDataError("The project expands beyond the 500 MB safety limit.")
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise GeoDataError("The project contains duplicate archive entries.")
        if any(Path(name).is_absolute() or ".." in Path(name.replace("\\", "/")).parts for name in names):
            raise GeoDataError("The project contains an unsafe archive path.")
        if set(names) != PROJECT_MEMBERS:
            raise GeoDataError("This project bundle is incomplete or contains unsupported files.")
        try:
            payload = {name: archive.read(name) for name in PROJECT_MEMBERS}
        except Exception as exc:
            raise GeoDataError(f"Could not read all files in this project bundle: {exc}") from exc

    try:
        manifest = json.loads(payload["manifest.json"])
        rule_payload = json.loads(payload["rules.json"])
        audit_log = json.loads(payload["audit.json"])
        report = json.loads(payload["report.json"])
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GeoDataError(f"The project metadata is not valid JSON: {exc}") from exc

    if not isinstance(manifest, dict) or manifest.get("format") != PROJECT_FORMAT:
        raise GeoDataError("This file is not a Geo Data Quality Checker project.")
    if manifest.get("version") != PROJECT_VERSION:
        raise GeoDataError(f"Unsupported project version: {manifest.get('version')!r}.")
    feature_id_column = manifest.get("feature_id_column")
    source_name = manifest.get("source_name")
    source_layer = manifest.get("source_layer")
    if not all(isinstance(value, str) and value for value in (feature_id_column, source_name, source_layer)):
        raise GeoDataError("The project manifest is missing its source name, layer, or feature ID field.")
    if Path(source_name.replace("\\", "/")).name != source_name:
        raise GeoDataError("The saved source name contains an unsafe path.")
    if not isinstance(audit_log, list) or any(not isinstance(item, dict) for item in audit_log):
        raise GeoDataError("The project repair history must be a JSON array of records.")
    if not isinstance(report, dict):
        raise GeoDataError("The project quality report must be a JSON object.")

    original_data = _read_project_layer(payload["original.gpkg"], str(manifest.get("original_layer", "")), feature_id_column)
    working_data = _read_project_layer(payload["working.gpkg"], str(manifest.get("working_layer", "")), feature_id_column)
    fields = [column for column in working_data.columns if column not in {working_data.geometry.name, feature_id_column}]
    try:
        rule_set = parse_rule_set(json.dumps(rule_payload), fields)
    except ValueError as exc:
        raise GeoDataError(f"The saved validation rules are invalid for this project: {exc}") from exc
    return {
        "source_name": source_name,
        "source_layer": source_layer,
        "source_bytes": payload["source.bin"],
        "original_data": original_data,
        "working_data": working_data,
        "feature_id_column": feature_id_column,
        "rule_set": rule_set,
        "audit_log": audit_log,
        "report": report,
    }
