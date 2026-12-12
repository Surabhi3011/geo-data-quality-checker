"""Offline, interactive map rendering for vector data."""

from __future__ import annotations

import json
import math
from typing import Any

import folium
import geopandas as gpd
from shapely.geometry import mapping


def make_issue_map(
    data: gpd.GeoDataFrame,
    *,
    feature_id_column: str,
    selected_issue: dict[str, Any] | None = None,
) -> folium.Map:
    """Build a tile-free Folium map and highlight one finding category."""
    map_data = data.to_crs("EPSG:4326")
    map_object = folium.Map(location=[0, 0], zoom_start=2, tiles=None, control_scale=True)
    issue_ids = set(selected_issue["feature_ids"]) if selected_issue else set()
    geojson = json.loads(map_data.to_json(drop_id=True, na="null"))

    def style_feature(feature: dict[str, Any]) -> dict[str, Any]:
        properties = feature.get("properties") or {}
        is_flagged = bool(selected_issue and str(properties.get(feature_id_column)) in issue_ids)
        return {
            "color": "#c2413b" if is_flagged else "#1f6f78",
            "weight": 3 if is_flagged else 1.5,
            "fillColor": "#e76f51" if is_flagged else "#4ea8a1",
            "fillOpacity": 0.72 if is_flagged else 0.28,
        }

    tooltip_fields: list[str] = []
    tooltip_aliases: list[str] = []
    if feature_id_column in map_data.columns:
        tooltip_fields.append(feature_id_column)
        tooltip_aliases.append("Feature")
    for column in map_data.columns:
        if column in {map_data.geometry.name, feature_id_column}:
            continue
        tooltip_fields.append(column)
        tooltip_aliases.append(str(column))
        if len(tooltip_fields) >= 4:
            break

    tooltip = None
    if tooltip_fields:
        tooltip = folium.GeoJsonTooltip(fields=tooltip_fields, aliases=tooltip_aliases, sticky=False)

    folium.GeoJson(
        geojson,
        name="Features",
        style_function=style_feature,
        highlight_function=lambda _feature: {"weight": 4, "fillOpacity": 0.82},
        tooltip=tooltip,
        show=True,
    ).add_to(map_object)

    if selected_issue and selected_issue.get("overlay_geometries"):
        overlay = gpd.GeoSeries(selected_issue["overlay_geometries"], crs=data.crs).to_crs("EPSG:4326")
        overlay_collection = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"Issue": selected_issue["title"], "Part": index + 1},
                    "geometry": mapping(geometry),
                }
                for index, geometry in enumerate(overlay)
            ],
        }
        folium.GeoJson(
            overlay_collection,
            name=selected_issue["title"],
            style_function=lambda _feature: {
                "color": "#a84d08",
                "weight": 2,
                "dashArray": "5 4",
                "fillColor": "#f4a261",
                "fillOpacity": 0.35,
            },
            tooltip=folium.GeoJsonTooltip(fields=["Issue", "Part"]),
        ).add_to(map_object)
    folium.LayerControl(collapsed=False).add_to(map_object)

    renderable = ~map_data.geometry.isna() & ~map_data.geometry.is_empty
    bounds = map_data.geometry[renderable].total_bounds
    if len(bounds) == 4 and all(math.isfinite(float(value)) for value in bounds):
        min_x, min_y, max_x, max_y = [float(value) for value in bounds]
        if min_x == max_x:
            min_x -= 0.005
            max_x += 0.005
        if min_y == max_y:
            min_y -= 0.005
            max_y += 0.005
        map_object.fit_bounds([[min_y, min_x], [max_y, max_x]], padding=(18, 18))

    return map_object
