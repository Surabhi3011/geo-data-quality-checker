"""Machine-readable reports for a quality-checking session."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any

import geopandas as gpd


def build_report(
    *,
    source_name: str,
    layer_name: str,
    data: gpd.GeoDataFrame,
    issues: list[dict[str, Any]],
    audit_log: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "report_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_file": source_name,
        "layer": layer_name,
        "feature_count": int(len(data)),
        "geometry_column": data.geometry.name,
        "geometry_types": sorted(
            {str(value) for value in data.geometry[~data.geometry.isna()].geom_type.dropna().unique()}
        ),
        "crs": data.crs.to_string() if data.crs is not None else None,
        "findings": [
            {
                "key": issue["key"],
                "title": issue["title"],
                "severity": issue["severity"],
                "description": issue["description"],
                "affected_count": int(issue["count"]),
                "example_feature_ids": issue["examples"],
                "details": issue["details"],
            }
            for issue in issues
        ],
        "repairs_applied": audit_log,
        "note": "Findings are deterministic checks, not a guarantee that the dataset is suitable for every analysis.",
    }


def report_json_bytes(report: dict[str, Any]) -> bytes:
    return json.dumps(report, indent=2, ensure_ascii=False, default=str).encode("utf-8")


def report_csv_bytes(report: dict[str, Any]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=["key", "title", "severity", "affected_count", "description", "example_feature_ids", "details"],
    )
    writer.writeheader()
    for finding in report["findings"]:
        writer.writerow(
            {
                **finding,
                "example_feature_ids": "; ".join(finding["example_feature_ids"]),
                "details": "; ".join(finding["details"]),
            }
        )
    return output.getvalue().encode("utf-8-sig")
