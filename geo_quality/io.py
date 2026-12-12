"""Local vector-file loading and export helpers."""

from __future__ import annotations

import io
import shutil
import tempfile
import zipfile
from math import isfinite
from pathlib import Path, PurePosixPath
from typing import Any

import geopandas as gpd
import pandas as pd
import pyogrio
from pyproj import CRS
from shapely.geometry import Point

SUPPORTED_EXTENSIONS = {".geojson", ".json", ".gpkg", ".zip", ".kml", ".kmz", ".csv"}
FEATURE_ID_COLUMN = "__gdc_feature_id"
ZIP_UNCOMPRESSED_LIMIT = 300 * 1024 * 1024
ZIP_FILE_LIMIT = 1000


class GeoDataError(ValueError):
    """A readable, user-facing input or output error."""


def _ensure_feature_ids(data: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    data = data.reset_index(drop=True).copy()
    feature_id_column = FEATURE_ID_COLUMN
    while feature_id_column in data.columns:
        feature_id_column = f"_{feature_id_column}"
    data[feature_id_column] = [f"feature-{index + 1:06d}" for index in range(len(data))]
    data.attrs["gdc_feature_id_column"] = feature_id_column
    return data


def _validate_extension(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise GeoDataError(f"Unsupported file type. Supported extensions: {supported}.")
    return suffix


def _zip_shapefiles(content: bytes) -> list[dict[str, Any]]:
    """Inspect a ZIP without extracting arbitrary archive paths."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError) as exc:
        raise GeoDataError("This ZIP file is not a valid archive.") from exc

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > ZIP_FILE_LIMIT:
            raise GeoDataError(f"The archive has too many files (limit: {ZIP_FILE_LIMIT}).")
        if sum(info.file_size for info in infos) > ZIP_UNCOMPRESSED_LIMIT:
            raise GeoDataError("The archive expands beyond the 300 MB safety limit.")

        names: dict[str, str] = {}
        for info in infos:
            normalized = info.filename.replace("\\", "/")
            path = PurePosixPath(normalized)
            if path.is_absolute() or ".." in path.parts or (path.parts and ":" in path.parts[0]):
                raise GeoDataError("The archive contains an unsafe file path and cannot be opened.")
            names[normalized.casefold()] = info.filename

        result: list[dict[str, Any]] = []
        optional_extensions = {".prj", ".cpg"}
        for normalized, member_name in names.items():
            path = PurePosixPath(normalized)
            if path.suffix.lower() != ".shp":
                continue
            stem_path = path.with_suffix("")
            companions: dict[str, str] = {".shp": member_name}
            for extension in (".shx", ".dbf", *optional_extensions):
                key = f"{stem_path}{extension}".casefold()
                if key in names:
                    companions[extension] = names[key]
            missing = {".shx", ".dbf"} - companions.keys()
            if not missing:
                result.append({"layer": normalized, "companions": companions})

    if not result:
        raise GeoDataError("The ZIP must contain a Shapefile with matching .shp, .shx, and .dbf files.")
    return result


def _materialize_shapefile_zip(content: bytes, layer: str | None) -> gpd.GeoDataFrame:
    entries = _zip_shapefiles(content)
    requested = (layer or "").replace("\\", "/").casefold()
    entry = next((item for item in entries if item["layer"] == requested), None)
    if entry is None:
        if len(entries) == 1:
            entry = entries[0]
        else:
            raise GeoDataError("Choose one of the Shapefile layers in this archive.")

    base_name = PurePosixPath(entry["layer"]).name
    stem = Path(base_name).stem
    with zipfile.ZipFile(io.BytesIO(content)) as archive, tempfile.TemporaryDirectory() as temp_dir:
        shp_path = Path(temp_dir) / f"{stem}.shp"
        for extension, member_name in entry["companions"].items():
            destination = Path(temp_dir) / f"{stem}{extension}"
            with archive.open(member_name) as source, destination.open("wb") as target:
                shutil.copyfileobj(source, target)
        try:
            return gpd.read_file(shp_path, engine="pyogrio")
        except Exception as exc:
            raise GeoDataError(f"Could not read the Shapefile layer: {exc}") from exc


def list_vector_layers(name: str, content: bytes) -> list[str]:
    """Return selectable vector layers for a supported file."""
    suffix = _validate_extension(name)
    if suffix in {".geojson", ".json"}:
        return ["GeoJSON features"]
    if suffix == ".csv":
        return ["CSV coordinates"]
    if suffix == ".zip":
        return [item["layer"] for item in _zip_shapefiles(content)]

    safe_name = Path(name.replace("\\", "/")).name or f"input{suffix}"
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / safe_name
            path.write_bytes(content)
            raw_layers = pyogrio.list_layers(path)
    except Exception as exc:
        format_name = "GeoPackage" if suffix == ".gpkg" else "KML/KMZ"
        raise GeoDataError(f"Could not read {format_name} layers: {exc}") from exc

    layers = [str(row[0]) for row in raw_layers if len(row) > 1 and row[1] is not None]
    if not layers:
        raise GeoDataError("This file does not contain a readable vector layer.")
    return layers


def load_vector_data(name: str, content: bytes, layer: str | None = None) -> gpd.GeoDataFrame:
    """Load one vector layer and add a stable, session-only feature identifier."""
    suffix = _validate_extension(name)
    if suffix == ".csv":
        raise GeoDataError("For CSV files, select coordinate columns and a CRS with load_csv_points().")
    if suffix == ".zip":
        return _ensure_feature_ids(_materialize_shapefile_zip(content, layer))

    try:
        safe_name = Path(name.replace("\\", "/")).name or f"input{suffix}"
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / safe_name
            path.write_bytes(content)
            kwargs: dict[str, object] = {"engine": "pyogrio"}
            if suffix in {".gpkg", ".kml", ".kmz"} and layer:
                kwargs["layer"] = layer
            data = gpd.read_file(path, **kwargs)
    except Exception as exc:
        raise GeoDataError(f"Could not read this file. Check that it is a valid vector dataset. Details: {exc}") from exc

    if not isinstance(data, gpd.GeoDataFrame):
        raise GeoDataError("The selected layer does not contain vector geometry.")
    try:
        geometry_column = data.geometry.name
    except AttributeError as exc:
        raise GeoDataError("The selected layer does not contain vector geometry.") from exc
    if geometry_column not in data.columns:
        raise GeoDataError("The selected layer has no geometry column.")
    return _ensure_feature_ids(data)


def read_csv_table(name: str, content: bytes) -> pd.DataFrame:
    """Read a CSV for coordinate-column selection and attribute preservation."""
    if Path(name).suffix.lower() != ".csv":
        raise GeoDataError("Choose a CSV file.")
    try:
        data = pd.read_csv(io.BytesIO(content))
    except Exception as exc:
        raise GeoDataError(f"Could not read this CSV file: {exc}") from exc
    if len(data.columns) < 2:
        raise GeoDataError("The CSV needs at least two columns so you can select coordinates.")
    return data


def load_csv_points(name: str, content: bytes, x_column: str, y_column: str, crs: str) -> gpd.GeoDataFrame:
    """Convert user-selected coordinate columns into point features."""
    data = read_csv_table(name, content)
    if x_column == y_column:
        raise GeoDataError("Choose different columns for the X and Y coordinates.")
    if x_column not in data.columns or y_column not in data.columns:
        raise GeoDataError("Choose coordinate columns that exist in the CSV.")
    try:
        parsed_crs = CRS.from_user_input(crs)
    except Exception as exc:
        raise GeoDataError("Enter a valid CRS identifier, such as EPSG:4326.") from exc

    x_values = pd.to_numeric(data[x_column], errors="coerce")
    y_values = pd.to_numeric(data[y_column], errors="coerce")
    geometries: list[Point | None] = []
    for x_value, y_value in zip(x_values, y_values):
        if pd.isna(x_value) or pd.isna(y_value) or not isfinite(float(x_value)) or not isfinite(float(y_value)):
            geometries.append(None)
        else:
            geometries.append(Point(float(x_value), float(y_value)))

    geometry_column = "geometry"
    while geometry_column in data.columns:
        geometry_column = f"_{geometry_column}"
    data[geometry_column] = geometries
    try:
        vector_data = gpd.GeoDataFrame(data, geometry=geometry_column, crs=parsed_crs)
    except Exception as exc:
        raise GeoDataError(f"Could not create point features from the selected coordinates: {exc}") from exc
    return _ensure_feature_ids(vector_data)


def clean_for_export(data: gpd.GeoDataFrame, feature_id_column: str) -> gpd.GeoDataFrame:
    """Return a copy without the app's generated session identifier."""
    output = data.copy()
    if feature_id_column in output.columns:
        output = output.drop(columns=[feature_id_column])
    return output


def to_geojson_bytes(data: gpd.GeoDataFrame, feature_id_column: str) -> bytes:
    output = clean_for_export(data, feature_id_column)
    if output.crs is None:
        raise GeoDataError(
            "GeoJSON export needs a known CRS so coordinates can be written as WGS 84. "
            "Confirm the source CRS, then export again."
        )
    try:
        output = output.to_crs("EPSG:4326")
        return output.to_json(drop_id=True, na="null").encode("utf-8")
    except Exception as exc:
        raise GeoDataError(f"Could not export GeoJSON: {exc}") from exc


def to_geopackage_bytes(
    data: gpd.GeoDataFrame,
    feature_id_column: str,
    *,
    preserve_feature_id: bool = False,
) -> bytes:
    output = data.copy() if preserve_feature_id else clean_for_export(data, feature_id_column)
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cleaned_data.gpkg"
            output.to_file(path, layer="cleaned_data", driver="GPKG", engine="pyogrio")
            return path.read_bytes()
    except Exception as exc:
        raise GeoDataError(f"Could not export GeoPackage: {exc}") from exc
