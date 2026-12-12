"""Local-first Geo Data Quality Checker MVP."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import json

import streamlit as st
import pandas as pd
from streamlit_folium import st_folium

from geo_quality.batch import (
    MAX_BATCH_BYTES,
    MAX_BATCH_FILES,
    aggregate_batch_findings,
    batch_report_csv_bytes,
    batch_report_json_bytes,
    run_batch_scan,
)
from geo_quality.checks import run_checks
from geo_quality.history import RevisionHistory
from geo_quality.io import (
    GeoDataError,
    list_vector_layers,
    load_vector_data,
    load_csv_points,
    read_csv_table,
    to_geojson_bytes,
    to_geopackage_bytes,
)
from geo_quality.mapping import make_issue_map
from geo_quality.projects import PROJECT_BUNDLE_MAX_BYTES, create_project_bundle, load_project_bundle
from geo_quality.reporting import build_report, report_csv_bytes, report_json_bytes
from geo_quality.rule_assistant import draft_rules_from_text
from geo_quality.repairs import compare_geometry_changes, preview_repairs
from geo_quality.rules import empty_rule_set, parse_rule_set, run_custom_rules
from geo_quality.spatial_checks import run_spatial_checks

APP_DIR = Path(__file__).resolve().parent
SAMPLE_PATH = APP_DIR / "sample_data" / "demo_issues.geojson"
MAX_UPLOAD_MB = 100
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

st.set_page_config(
    page_title="Geo Data Quality Checker",
    page_icon="🗺️",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _init_state() -> None:
    defaults: dict[str, Any] = {
        "original_data": None,
        "working_data": None,
        "source_name": "",
        "source_bytes": None,
        "layer_name": "",
        "feature_id_column": "",
        "repair_audit": [],
        "revision_history": None,
        "repair_preview": None,
        "repair_preview_audit": None,
        "export_gpkg_bytes": None,
        "project_bundle_bytes": None,
        "clear_repair_form": False,
        "custom_rule_set": empty_rule_set(),
        "custom_rule_editor": json.dumps(empty_rule_set(), indent=2),
        "offline_rule_prompt": "",
        "offline_rule_draft": None,
        "offline_rule_added_message": False,
        "offline_rule_added_error": "",
        "spatial_issues": [],
        "boundary_data": None,
        "boundary_layer_name": "",
        "batch_pending_files": [],
        "batch_cursor": 0,
        "batch_running": False,
        "batch_cancelled": False,
        "batch_rule_set": empty_rule_set(),
        "batch_results": None,
        "batch_sources": {},
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _set_loaded_data(name: str, content: bytes, layer: str | None) -> None:
    loaded = load_vector_data(name, content, layer)
    _store_loaded_data(name, layer or "Vector features", loaded, content)


def _set_loaded_csv(name: str, content: bytes, x_column: str, y_column: str, crs: str) -> None:
    loaded = load_csv_points(name, content, x_column, y_column, crs)
    _store_loaded_data(name, f"CSV points ({x_column}, {y_column}) · {crs}", loaded, content)


def _store_loaded_data(name: str, layer: str, loaded: Any, source_content: bytes | None = None) -> None:
    feature_id_column = loaded.attrs.get("gdc_feature_id_column", "__gdc_feature_id")
    st.session_state.original_data = loaded.copy()
    st.session_state.working_data = loaded.copy()
    st.session_state.source_name = name
    st.session_state.source_bytes = source_content
    st.session_state.layer_name = layer
    st.session_state.feature_id_column = feature_id_column
    st.session_state.repair_audit = []
    st.session_state.revision_history = RevisionHistory(loaded)
    st.session_state.repair_preview = None
    st.session_state.repair_preview_audit = None
    st.session_state.export_gpkg_bytes = None
    st.session_state.project_bundle_bytes = None
    st.session_state.boundary_data = None
    st.session_state.boundary_layer_name = ""
    st.session_state.spatial_issues = []
    st.session_state.choose_empty = False
    st.session_state.choose_duplicates = False
    st.session_state.choose_invalid = False
    st.session_state.choose_missing = False


def _store_project_data(project: dict[str, Any]) -> None:
    st.session_state.original_data = project["original_data"].copy()
    st.session_state.working_data = project["working_data"].copy()
    st.session_state.source_name = project["source_name"]
    st.session_state.source_bytes = project["source_bytes"]
    st.session_state.layer_name = project["source_layer"]
    st.session_state.feature_id_column = project["feature_id_column"]
    st.session_state.repair_audit = [dict(item) for item in project["audit_log"]]
    st.session_state.revision_history = RevisionHistory(project["original_data"])
    if project["audit_log"] or not project["working_data"].equals(project["original_data"]):
        st.session_state.revision_history.commit(project["working_data"], project["audit_log"])
    st.session_state.repair_preview = None
    st.session_state.repair_preview_audit = None
    st.session_state.export_gpkg_bytes = None
    st.session_state.project_bundle_bytes = None
    st.session_state.custom_rule_set = project["rule_set"]
    st.session_state.custom_rule_editor = json.dumps(project["rule_set"], indent=2)
    st.session_state.spatial_issues = []
    st.session_state.boundary_data = None
    st.session_state.boundary_layer_name = ""
    st.session_state.clear_repair_form = False
    st.session_state.choose_empty = False
    st.session_state.choose_duplicates = False
    st.session_state.choose_invalid = False
    st.session_state.choose_missing = False


def _issue_label(issue: dict[str, Any]) -> str:
    return f"{issue['title']} ({issue['count']:,})"


def _human_bytes(size: int) -> str:
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _clear_preview() -> None:
    st.session_state.repair_preview = None
    st.session_state.repair_preview_audit = None


def _copy_offline_rule_draft_to_editor() -> None:
    draft = st.session_state.offline_rule_draft
    if not draft:
        return
    try:
        combined = json.loads(st.session_state.custom_rule_editor)
        if not isinstance(combined, dict) or not isinstance(combined.get("rules"), list):
            raise ValueError("The current rule editor must contain an object with a rules array.")
    except (json.JSONDecodeError, ValueError) as exc:
        st.session_state.offline_rule_added_error = f"Fix the current rule JSON before adding the draft: {exc}"
        st.session_state.offline_rule_added_message = False
        return

    existing_ids = {rule.get("id") for rule in combined["rules"] if isinstance(rule, dict)}
    for rule in draft["rules"]:
        new_rule = dict(rule)
        base_id = new_rule["id"]
        suffix = 2
        while new_rule["id"] in existing_ids:
            new_rule["id"] = f"{base_id}-{suffix}"
            suffix += 1
        existing_ids.add(new_rule["id"])
        combined["rules"].append(new_rule)
    st.session_state.custom_rule_editor = json.dumps(combined, indent=2, ensure_ascii=False)
    st.session_state.project_bundle_bytes = None
    st.session_state.offline_rule_added_message = True
    st.session_state.offline_rule_added_error = ""


def _batch_display_rows(batch_result: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "File": row["file"],
            "Layer": row["layer"],
            "Status": row["status"],
            "Features": row["feature_count"],
            "Finding categories": row["finding_categories"],
            "Finding instances": row["finding_instances"],
            "Findings": "; ".join(f"{item['title']} ({item['count']})" for item in row["findings"]),
            "Error": row["error"],
        }
        for row in batch_result["rows"]
    ]


def _render_batch_results() -> None:
    result = st.session_state.batch_results
    if not result:
        return
    with st.expander("Latest batch scan", expanded=True):
        if result["cancelled"]:
            st.warning(f"Batch scan stopped after {result['completed_files']} of {result['total_files']} files.")
        elif result["completed_files"] == result["total_files"]:
            st.success(f"Scanned {result['completed_files']} of {result['total_files']} files.")
        else:
            st.info(f"Scanned {result['completed_files']} of {result['total_files']} files so far.")

        if result["rows"]:
            st.dataframe(
                _batch_display_rows(result),
                width="stretch",
                hide_index=True,
                alt="Batch scan summary by source file and vector layer, with issue counts and errors.",
            )
        else:
            st.caption("No files have been scanned yet.")

        if result["recurring_findings"]:
            st.markdown("**Recurring findings across scanned layers**")
            st.dataframe(
                result["recurring_findings"],
                width="stretch",
                hide_index=True,
                alt="Combined issue totals showing how many scanned layers contain each finding.",
            )
        json_col, csv_col = st.columns(2)
        json_col.download_button(
            "Download batch JSON report",
            data=batch_report_json_bytes(result),
            file_name="batch_quality_report.json",
            mime="application/json",
            width="stretch",
        )
        csv_col.download_button(
            "Download batch CSV report",
            data=batch_report_csv_bytes(result),
            file_name="batch_quality_report.csv",
            mime="text/csv",
            width="stretch",
        )

        openable = [key for key in result["sources"] if key in st.session_state.batch_sources]
        if openable:
            selected_key = st.selectbox(
                "Open a scanned layer for map inspection and repair",
                options=openable,
                format_func=lambda key: (
                    f"{st.session_state.batch_sources[key]['name']} · "
                    f"{st.session_state.batch_sources[key]['layer']}"
                ),
                key="batch_open_source",
            )
            if st.button("Open selected layer", key="open_batch_source"):
                source = st.session_state.batch_sources[selected_key]
                _set_loaded_data(source["name"], source["content"], source["layer"])
                st.rerun()


_init_state()
if st.session_state.clear_repair_form:
    for widget_key in ("choose_empty", "choose_duplicates", "choose_invalid", "choose_missing"):
        st.session_state[widget_key] = False
    st.session_state.clear_repair_form = False

with st.sidebar:
    st.header("Load a dataset")
    st.caption(f"Supported: GeoJSON, GeoPackage, zipped Shapefile, KML/KMZ, and CSV coordinates · Maximum upload: {MAX_UPLOAD_MB} MB")
    uploaded_file = st.file_uploader(
        "Choose a vector file",
        type=["geojson", "json", "gpkg", "zip", "kml", "kmz", "csv"],
        max_upload_size=MAX_UPLOAD_MB,
        help="When you run the app locally, processing stays on your computer. A hosted deployment processes uploads on its server.",
    )

    uploaded_content: bytes | None = None
    layer_choices: list[str] = []
    upload_error: str | None = None
    if uploaded_file is not None:
        uploaded_content = uploaded_file.getvalue()
        if len(uploaded_content) > MAX_UPLOAD_BYTES:
            upload_error = f"This file is {_human_bytes(len(uploaded_content))}. The current limit is {MAX_UPLOAD_MB} MB."
        elif Path(uploaded_file.name).suffix.lower() == ".csv":
            try:
                csv_table = read_csv_table(uploaded_file.name, uploaded_content)
                coordinate_options = ["Select a column", *[str(column) for column in csv_table.columns]]
                x_column = st.selectbox("X / longitude column", coordinate_options, key="csv_x_column")
                y_column = st.selectbox("Y / latitude column", coordinate_options, key="csv_y_column")
                crs_options = ["Select the coordinate system", "EPSG:4326", "EPSG:3857", "Other"]
                csv_crs_choice = st.selectbox("Coordinate reference system", crs_options, key="csv_crs_choice")
                csv_crs = st.text_input("CRS identifier", key="csv_custom_crs") if csv_crs_choice == "Other" else csv_crs_choice
                if st.button(
                    "Load CSV points",
                    type="primary",
                    width="stretch",
                    disabled=x_column == "Select a column" or y_column == "Select a column" or x_column == y_column or csv_crs in {"Select the coordinate system", "Other", ""},
                ):
                    try:
                        _set_loaded_csv(uploaded_file.name, uploaded_content, x_column, y_column, csv_crs)
                    except GeoDataError as exc:
                        st.error(str(exc))
            except GeoDataError as exc:
                st.error(str(exc))
        else:
            try:
                layer_choices = list_vector_layers(uploaded_file.name, uploaded_content)
            except GeoDataError as exc:
                upload_error = str(exc)

    if upload_error:
        st.error(upload_error)

    selected_layer: str | None = None
    if layer_choices:
        if uploaded_file and Path(uploaded_file.name).suffix.lower() == ".gpkg":
            selected_layer = st.selectbox("GeoPackage layer", layer_choices)
        else:
            selected_layer = layer_choices[0]
        if Path(uploaded_file.name).suffix.lower() != ".csv":
            if st.button(
                "Load dataset",
                type="primary",
                disabled=uploaded_content is None or bool(upload_error),
                width="stretch",
            ):
                try:
                    _set_loaded_data(uploaded_file.name, uploaded_content or b"", selected_layer)
                    st.success("Dataset loaded.")
                except GeoDataError as exc:
                    st.error(str(exc))

    st.divider()
    if st.button("Load demo dataset", width="stretch", icon=":material/science:"):
        try:
            _set_loaded_data(SAMPLE_PATH.name, SAMPLE_PATH.read_bytes(), None)
        except (OSError, GeoDataError) as exc:
            st.error(f"Could not load the bundled demo: {exc}")

    with st.expander("Open a saved project", expanded=False, icon=":material/folder_open:"):
        project_file = st.file_uploader(
            "Choose a .gdcproj bundle",
            type=["gdcproj"],
            key="saved_project_file",
            max_upload_size=PROJECT_BUNDLE_MAX_BYTES // (1024 * 1024),
        )
        if st.button("Open project", key="open_saved_project", disabled=project_file is None):
            try:
                project = load_project_bundle(project_file.getvalue())
                _store_project_data(project)
                st.success(f"Opened project: {project['source_name']}")
            except GeoDataError as exc:
                st.error(str(exc))

    with st.expander("Batch scan", expanded=False):
        st.caption(
            "Scan up to 20 files (250 MB total) with the same active rule set. "
            "Batch scans are read-only; CSV needs coordinate choices and is scanned individually."
        )
        batch_rule_file = st.file_uploader(
            "Optional portable rule-set JSON",
            type=["json"],
            key="batch_rule_set_file",
            max_upload_size=1,
        )
        if st.button("Use uploaded batch rule set", key="use_batch_rule_set", disabled=batch_rule_file is None):
            try:
                st.session_state.batch_rule_set = parse_rule_set(
                    batch_rule_file.getvalue(), [], validate_fields=False
                )
                st.session_state.custom_rule_set = st.session_state.batch_rule_set
                st.session_state.custom_rule_editor = json.dumps(st.session_state.batch_rule_set, indent=2)
                st.session_state.project_bundle_bytes = None
                st.success(f"Active rule set: {st.session_state.batch_rule_set['name']}")
            except ValueError as exc:
                st.error(str(exc))

        batch_uploads = st.file_uploader(
            "Choose files for a batch scan",
            type=["geojson", "json", "gpkg", "zip", "kml", "kmz"],
            accept_multiple_files=True,
            key="batch_files",
            max_upload_size=MAX_UPLOAD_MB,
        )
        batch_inputs = [(item.name, item.getvalue()) for item in batch_uploads]
        batch_total_bytes = sum(len(content) for _, content in batch_inputs)
        batch_input_error = ""
        if len(batch_inputs) > MAX_BATCH_FILES:
            batch_input_error = f"Select no more than {MAX_BATCH_FILES} files."
        elif batch_total_bytes > MAX_BATCH_BYTES:
            batch_input_error = "The selected files exceed the 250 MB combined limit."
        if batch_input_error:
            st.error(batch_input_error)
        if st.button(
            "Start batch scan",
            key="start_batch_scan",
            type="primary",
            width="stretch",
            disabled=not batch_inputs or bool(batch_input_error) or st.session_state.batch_running,
        ):
            st.session_state.batch_pending_files = batch_inputs
            st.session_state.batch_cursor = 0
            st.session_state.batch_running = True
            st.session_state.batch_cancelled = False
            st.session_state.batch_rule_set = json.loads(json.dumps(st.session_state.custom_rule_set))
            st.session_state.batch_sources = {}
            st.session_state.batch_results = {
                "rows": [],
                "sources": {},
                "recurring_findings": [],
                "completed_files": 0,
                "total_files": len(batch_inputs),
                "cancelled": False,
            }
            st.rerun()

        if st.session_state.batch_running:
            cursor = st.session_state.batch_cursor
            total_files = len(st.session_state.batch_pending_files)
            st.progress(cursor / total_files if total_files else 0, text=f"{cursor} of {total_files} files scanned")
            controls = st.columns(2)
            if controls[0].button(
                f"Scan next file ({cursor + 1} of {total_files})",
                key=f"scan_batch_file_{cursor}",
                width="stretch",
            ):
                file_name, file_content = st.session_state.batch_pending_files[cursor]
                next_result = run_batch_scan(
                    [(file_name, file_content)],
                    st.session_state.batch_rule_set,
                )
                current_result = st.session_state.batch_results
                source_key_map: dict[str, str] = {}
                for layer_index, (old_key, source) in enumerate(next_result["sources"].items(), start=1):
                    new_key = f"batch-{cursor + 1:03d}-layer-{layer_index:03d}"
                    source_key_map[old_key] = new_key
                    current_result["sources"][new_key] = source
                    st.session_state.batch_sources[new_key] = source
                for row in next_result["rows"]:
                    updated_row = dict(row)
                    updated_row["source_key"] = source_key_map.get(row["source_key"], "")
                    current_result["rows"].append(updated_row)
                st.session_state.batch_cursor += 1
                current_result["completed_files"] = st.session_state.batch_cursor
                current_result["recurring_findings"] = aggregate_batch_findings(current_result["rows"])
                if st.session_state.batch_cursor >= total_files:
                    st.session_state.batch_running = False
                st.rerun()
            if controls[1].button("Cancel remaining files", key="cancel_batch_scan", width="stretch"):
                st.session_state.batch_running = False
                st.session_state.batch_cancelled = True
                st.session_state.batch_results["cancelled"] = True
                st.rerun()

    st.caption("No API key or paid data service is used. The map has no external basemap tiles.")


_render_batch_results()
data = st.session_state.working_data
original_data = st.session_state.original_data

st.html(
    """
    <style>
    .st-key-gdc_header {
        background-image:
            linear-gradient(105deg, rgba(15, 118, 110, 0.045) 0%, transparent 66%),
            radial-gradient(ellipse 170px 82px at 91% 48%, transparent 51%, rgba(15, 118, 110, 0.14) 52%, rgba(15, 118, 110, 0.14) 52.6%, transparent 53.6%),
            radial-gradient(ellipse 270px 132px at 91% 48%, transparent 52%, rgba(15, 118, 110, 0.11) 53%, rgba(15, 118, 110, 0.11) 53.5%, transparent 54.5%),
            radial-gradient(ellipse 370px 182px at 91% 48%, transparent 53%, rgba(15, 118, 110, 0.085) 54%, rgba(15, 118, 110, 0.085) 54.5%, transparent 55.5%),
            radial-gradient(ellipse 470px 232px at 91% 48%, transparent 54%, rgba(15, 118, 110, 0.065) 55%, rgba(15, 118, 110, 0.065) 55.5%, transparent 56.5%);
        background-repeat: no-repeat;
    }
    </style>
    """
)

with st.container(key="gdc_header", border=True):
    with st.container(horizontal=True, vertical_alignment="center"):
        with st.container(gap=None):
            st.title("Geo Data Quality Checker", icon=":material/map:", anchor=False)
            st.caption("Inspect vector data, review findings, and preview repairs on a separate working copy.")
        if data is None:
            st.badge("No dataset loaded", icon=":material/folder_open:", color="gray")
        else:
            st.badge(f"{len(data):,} features loaded", icon=":material/check_circle:", color="green")

if data is None:
    with st.container(key="gdc_empty_state", border=True):
        st.header("Start a quality review")
        st.write("Choose a vector file in the sidebar, or try the included sample to explore the checks and repair preview.")
        if st.button("Try the demo dataset", key="load_demo_empty_state", type="primary", icon=":material/science:"):
            try:
                _set_loaded_data(SAMPLE_PATH.name, SAMPLE_PATH.read_bytes(), None)
                st.rerun()
            except (OSError, GeoDataError) as exc:
                st.error(f"Could not load the bundled demo: {exc}")
        st.caption("Supports GeoJSON, GeoPackage, zipped Shapefile, KML/KMZ, and CSV coordinates. No API key is needed.")
    st.stop()

feature_id_column = st.session_state.feature_id_column
all_fields = [column for column in data.columns if column not in {data.geometry.name, feature_id_column}]

geometry_types = sorted({str(value) for value in data.geometry[~data.geometry.isna()].geom_type.dropna().unique()})
with st.container(key="dataset_overview", border=True):
    st.header("Dataset overview")
    st.caption(f"Source: {st.session_state.source_name} · Layer: {st.session_state.layer_name or 'Vector features'} · Original preserved; edits use a working copy.")
    with st.container(horizontal=True, gap="small"):
        st.metric("Features", f"{len(data):,}", icon=":material/data_object:", border=True)
        st.metric("Geometry types", ", ".join(geometry_types) if geometry_types else "None", icon=":material/polyline:", border=True)
        st.metric("Coordinate system", data.crs.to_string() if data.crs is not None else "Unknown", icon=":material/public:", border=True)

if data.crs is None:
    st.warning(
        "The app will not guess a CRS. Map display and geographic bounds checks are unavailable until you confirm the correct CRS in your GIS software.",
        title="CRS is not set",
        icon=":material/location_off:",
    )
elif data.crs.is_geographic:
    st.info(
        "Longitude and latitude limits are checked for plausibility; this does not confirm that the declared CRS is correct.",
        title="Geographic coordinate system",
        icon=":material/public:",
    )

with st.container(key="required_fields_panel", border=True):
    st.header("Required fields")
    st.caption("Select attributes that must contain a value. Checks include null and whitespace-only values.")
    required_fields = st.multiselect(
        "Fields that should not be blank",
        options=all_fields,
        help="Choose one or more attributes to include in the required-value check.",
        on_change=lambda: st.session_state.update({"project_bundle_bytes": None}),
    )

with st.expander("Custom validation rules", expanded=False, icon=":material/rule:"):
    st.caption("Rule sets are portable JSON files. Checks are deterministic and need no external model or data service.")
    rule_file = st.file_uploader("Load a rule-set JSON file", type=["json"], key="custom_rule_file", max_upload_size=1)
    if st.button("Load selected rule set", key="load_custom_rule_set", disabled=rule_file is None):
        try:
            loaded_rules = parse_rule_set(rule_file.getvalue(), all_fields)
            st.session_state.custom_rule_set = loaded_rules
            st.session_state.custom_rule_editor = json.dumps(loaded_rules, indent=2)
            st.session_state.project_bundle_bytes = None
            st.success(f"Loaded rule set: {loaded_rules['name']}")
        except ValueError as exc:
            st.error(str(exc))

    st.text_area(
        "Edit rule-set JSON",
        key="custom_rule_editor",
        height=250,
        help="Supported kinds: required, allowed_values, numeric_range, geometry_type, min_area, max_area, min_length, max_length.",
    )
    if st.button("Apply custom rules", key="apply_custom_rule_set"):
        try:
            st.session_state.custom_rule_set = parse_rule_set(st.session_state.custom_rule_editor, all_fields)
            st.session_state.project_bundle_bytes = None
            st.success(f"Applied {len(st.session_state.custom_rule_set['rules'])} custom rule(s).")
        except ValueError as exc:
            st.error(str(exc))

    with st.expander("Draft rules from a description (offline)", expanded=False, icon=":material/edit_note:"):
        st.caption(
            "No AI model or network call is used. Recognized phrases become editable JSON; review every draft before applying it."
        )
        st.text_area(
            "Describe rules, one per line",
            key="offline_rule_prompt",
            height=110,
            help="Examples: asset_id is required · status must be one of active, retired · population between 0 and 1000000 · geometry type must be Polygon",
        )
        if st.button("Draft validation rules", key="draft_offline_rules"):
            draft, draft_errors = draft_rules_from_text(st.session_state.offline_rule_prompt, all_fields)
            st.session_state.offline_rule_draft = draft if not draft_errors else None
            st.session_state.offline_rule_added_message = False
            st.session_state.offline_rule_added_error = ""
            if draft_errors:
                for error in draft_errors:
                    st.error(error)
            elif not draft["rules"]:
                st.info("Enter at least one supported rule description.")
            else:
                st.success(f"Drafted {len(draft['rules'])} rule(s). Review the JSON before using it.")
        if st.session_state.offline_rule_draft:
            draft = st.session_state.offline_rule_draft
            st.code(json.dumps(draft, indent=2, ensure_ascii=False), language="json")
            st.button(
                "Add draft to the rule editor",
                key="copy_offline_rule_draft",
                on_click=_copy_offline_rule_draft_to_editor,
            )
            if st.session_state.offline_rule_added_message:
                st.info("Draft copied to the editor. Review it, then select Apply custom rules.")
            if st.session_state.offline_rule_added_error:
                st.error(st.session_state.offline_rule_added_error)

    rule_download = json.dumps(st.session_state.custom_rule_set, indent=2).encode("utf-8")
    st.download_button(
        "Download active rule set",
        data=rule_download,
        file_name="validation_rules.json",
        mime="application/json",
        width="stretch",
    )
    st.markdown(
        'Example: `{"kind":"numeric_range","field":"population","min":0,"max":1000000}`. '
        "Area and length thresholds use the layer's projected CRS units."
    )

with st.expander("Advanced spatial checks", expanded=False, icon=":material/travel_explore:"):
    st.caption("Polygon gaps need a polygon boundary layer. Distance and area thresholds use the dataset CRS units.")
    boundary_file = st.file_uploader(
        "Optional polygon boundary file",
        type=["geojson", "json", "gpkg", "zip", "kml", "kmz"],
        max_upload_size=MAX_UPLOAD_MB,
        key="boundary_file",
    )
    boundary_layer_choices: list[str] = []
    if boundary_file is not None:
        boundary_content = boundary_file.getvalue()
        if len(boundary_content) > MAX_UPLOAD_BYTES:
            st.error(f"Boundary file exceeds the {MAX_UPLOAD_MB} MB limit.")
        else:
            try:
                boundary_layer_choices = list_vector_layers(boundary_file.name, boundary_content)
            except GeoDataError as exc:
                st.error(str(exc))
    if boundary_layer_choices:
        boundary_layer = st.selectbox("Boundary layer", boundary_layer_choices, key="boundary_layer_choice")
        if st.button("Load boundary layer", key="load_boundary_layer"):
            try:
                st.session_state.boundary_data = load_vector_data(
                    boundary_file.name,
                    boundary_file.getvalue(),
                    boundary_layer,
                )
                st.session_state.boundary_layer_name = f"{boundary_file.name} · {boundary_layer}"
                st.success(f"Loaded boundary layer: {st.session_state.boundary_layer_name}")
            except GeoDataError as exc:
                st.error(str(exc))
    if st.session_state.boundary_data is not None:
        st.caption(f"Active boundary: **{st.session_state.boundary_layer_name}**")

    spatial_cols = st.columns(3)
    line_tolerance = spatial_cols[0].number_input("Line endpoint tolerance (layer units)", min_value=0.0, value=1.0, step=0.5)
    min_sliver_area = spatial_cols[1].number_input("Small-overlap threshold (square layer units)", min_value=0.0, value=1.0, step=1.0)
    min_gap_area = spatial_cols[2].number_input("Minimum gap area (square layer units)", min_value=0.0, value=1.0, step=1.0)
    if st.button("Run spatial checks", key="run_spatial_checks", type="primary"):
        st.session_state.spatial_issues = run_spatial_checks(
            data,
            feature_id_column,
            boundary=st.session_state.boundary_data,
            line_tolerance=line_tolerance,
            min_sliver_area=min_sliver_area,
            min_gap_area=min_gap_area,
        )
        st.session_state.project_bundle_bytes = None
        if data.crs is None or data.crs.is_geographic:
            st.warning("Spatial checks require a known projected CRS. No distance or area check was run.")
    if st.session_state.spatial_issues:
        st.caption("Spatial checks have run. Re-run them after applying repairs or replacing the data.")

issues = run_checks(data, required_fields, feature_id_column)
try:
    validated_rules = parse_rule_set(json.dumps(st.session_state.custom_rule_set), all_fields)
    issues.extend(run_custom_rules(data, validated_rules, feature_id_column))
except ValueError as exc:
    st.warning(f"Custom rules need attention for this dataset: {exc}")
issues.extend(st.session_state.spatial_issues)
finding_count = sum(1 for issue in issues if issue["count"] > 0)
issue_total = sum(issue["count"] for issue in issues)

with st.container(key="quality_summary", border=True):
    st.header("Quality findings")
    with st.container(horizontal=True, gap="small"):
        st.metric("Finding categories", f"{finding_count:,}", icon=":material/category:", border=True)
        st.metric("Finding instances", f"{issue_total:,}", icon=":material/report:", border=True)
        st.metric("Repairs applied", f"{len(st.session_state.repair_audit):,}", icon=":material/task_alt:", border=True)

visible_issues = [issue for issue in issues if issue["count"] > 0]
issue_options = ["All features"] + [issue["key"] for issue in visible_issues]
issue_by_key = {issue["key"]: issue for issue in visible_issues}
selected_issue_key = st.selectbox(
    "Highlight a finding on the map",
    options=issue_options,
    format_func=lambda key: "All features" if key == "All features" else _issue_label(issue_by_key[key]),
)
selected_issue = issue_by_key.get(selected_issue_key)

left_col, right_col = st.columns([1.25, 1], gap="large")
with left_col:
    with st.container(key="map_panel", border=True):
        st.subheader("Map preview")
        if data.crs is None:
            st.info("Map hidden because the layer CRS is unknown. Confirm the correct CRS in your GIS software, then upload the updated file.")
        elif (~data.geometry.isna() & ~data.geometry.is_empty).any():
            try:
                map_object = make_issue_map(data, feature_id_column=feature_id_column, selected_issue=selected_issue)
                if selected_issue:
                    st.caption(
                        f"{selected_issue['count']:,} feature(s) flagged for {selected_issue['title']}. "
                        f"{selected_issue['description']}"
                    )
                else:
                    st.caption(f"Showing {len(data):,} features from {st.session_state.layer_name}.")
                st_folium(map_object, height=500, use_container_width=True, returned_objects=[])
                st.caption("No basemap tiles are used. Use the feature table below to inspect attributes.")
            except Exception as exc:
                st.warning(f"Could not render the map for this layer: {exc}")
        else:
            st.info("There are no geometries to display.")

with right_col:
    with st.container(key="findings_panel", border=True):
        st.subheader("Findings by category")
        if not visible_issues:
            st.success("No issues were found by the selected checks.", icon=":material/check_circle:")
        severity_labels = {"error": "Error", "warning": "Warning", "info": "Info"}
        severity_colors = {"error": "red", "warning": "orange", "info": "blue"}
        severity_icons = {"error": ":material/error:", "warning": ":material/warning:", "info": ":material/info:"}
        for issue in visible_issues:
            severity = issue["severity"] if issue["severity"] in severity_labels else "info"
            with st.expander(
                f"{severity_labels[severity]} · {issue['title']} · {issue['count']:,}",
                expanded=False,
                icon=severity_icons[severity],
            ):
                st.badge(severity_labels[severity], color=severity_colors[severity], icon=severity_icons[severity])
                st.write(issue["description"])
                if issue["details"]:
                    st.caption("; ".join(issue["details"][:5]))
                if issue["examples"]:
                    st.caption("Example feature IDs: " + ", ".join(issue["examples"]))

with st.expander("Inspect feature attributes", expanded=False, icon=":material/table_view:"):
    geometry_label = f"{data.geometry.name} (WKT)"
    while geometry_label in data.columns:
        geometry_label = f"_{geometry_label}"
    display_data = pd.DataFrame(data.drop(columns=[feature_id_column, data.geometry.name], errors="ignore").copy())
    session_id_label = "GDC session ID"
    while session_id_label in display_data.columns:
        session_id_label = f"_{session_id_label}"
    display_data.insert(0, session_id_label, data[feature_id_column].astype(str))
    display_data.insert(1, geometry_label, data.geometry.to_wkt())
    st.dataframe(
        display_data,
        width="stretch",
        hide_index=True,
        alt="Feature attribute table for the loaded vector dataset, including generated session IDs.",
    )

st.divider()
st.header("Repair preview")
st.caption("Choose fixes, inspect their effects, then apply them to the working copy. The uploaded source stays untouched.")
issue_counts = {issue["key"]: issue["count"] for issue in issues}
with st.form("repair_form"):
    repair_cols = st.columns(2)
    with repair_cols[0]:
        choose_empty = st.checkbox("Remove missing or empty geometries", key="choose_empty", disabled=issue_counts.get("empty_geometry", 0) == 0)
        choose_duplicates = st.checkbox("Remove exact duplicate geometries", key="choose_duplicates", disabled=issue_counts.get("duplicate_geometry", 0) == 0)
    with repair_cols[1]:
        choose_invalid = st.checkbox("Attempt to repair invalid geometries", key="choose_invalid", disabled=issue_counts.get("invalid_geometry", 0) == 0)
        choose_missing = st.checkbox(
            "Drop rows missing values in required fields",
            key="choose_missing",
            disabled=not required_fields or not any(issue_counts.get(f"missing_field::{field}", 0) for field in required_fields),
        )
    preview_clicked = st.form_submit_button("Preview selected repairs", type="primary", icon=":material/preview:")

if preview_clicked:
    if not any([choose_empty, choose_duplicates, choose_invalid, choose_missing]):
        st.warning("Select at least one available repair to preview.")
    else:
        preview_data, preview_audit = preview_repairs(
            data,
            remove_empty=choose_empty,
            remove_duplicates=choose_duplicates,
            repair_invalid=choose_invalid,
            drop_missing_required=choose_missing,
            required_fields=required_fields,
        )
        st.session_state.repair_preview = preview_data
        st.session_state.repair_preview_audit = preview_audit

if st.session_state.repair_preview is not None:
    preview_data = st.session_state.repair_preview
    preview_audit = st.session_state.repair_preview_audit or []
    st.subheader("Before and after")
    geometry_changes = compare_geometry_changes(data, preview_data, feature_id_column)
    preview_cols = st.columns(4)
    preview_cols[0].metric("Features before", f"{len(data):,}")
    preview_cols[1].metric("Features after", f"{len(preview_data):,}")
    preview_cols[2].metric("Rows removed", f"{len(data) - len(preview_data):,}")
    preview_cols[3].metric("Geometries changed", f"{len(geometry_changes['changed_geometry_ids']):,}")
    if preview_audit:
        st.dataframe(
            preview_audit,
            width="stretch",
            hide_index=True,
            alt="Repair preview showing each selected operation and its affected feature count.",
        )
    else:
        st.info("The selected operations would not change any features.")
    change_cols = st.columns(2)
    if geometry_changes["removed_feature_ids"]:
        change_cols[0].dataframe(
            {"Removed feature ID": geometry_changes["removed_feature_ids"][:500]},
            width="stretch",
            hide_index=True,
            alt="Stable feature IDs that will be removed by this repair preview.",
        )
        if len(geometry_changes["removed_feature_ids"]) > 500:
            change_cols[0].caption("Showing the first 500 removed IDs.")
    if geometry_changes["changed_geometry_ids"]:
        change_cols[1].dataframe(
            {"Changed geometry ID": geometry_changes["changed_geometry_ids"][:500]},
            width="stretch",
            hide_index=True,
            alt="Stable feature IDs whose normalized geometry changes in this repair preview.",
        )
        if len(geometry_changes["changed_geometry_ids"]) > 500:
            change_cols[1].caption("Showing the first 500 changed geometry IDs.")

    st.subheader("Geometry comparison")
    if data.crs is None:
        st.info("The comparison maps are unavailable because the dataset CRS is unknown.")
    else:
        before_ids = sorted(set(geometry_changes["removed_feature_ids"] + geometry_changes["changed_geometry_ids"]))
        before_issue = {"title": "Removed or changed features", "feature_ids": before_ids} if before_ids else None
        after_issue = (
            {"title": "Changed geometries", "feature_ids": geometry_changes["changed_geometry_ids"]}
            if geometry_changes["changed_geometry_ids"]
            else None
        )
        before_map_col, after_map_col = st.columns(2)
        with before_map_col:
            st.caption("Before repairs")
            if len(data) and (~data.geometry.isna() & ~data.geometry.is_empty).any():
                st_folium(
                    make_issue_map(data, feature_id_column=feature_id_column, selected_issue=before_issue),
                    height=350,
                    use_container_width=True,
                    returned_objects=[],
                    key="repair_comparison_before",
                )
            else:
                st.info("No geometry is available to display before repairs.")
        with after_map_col:
            st.caption("After repairs")
            if len(preview_data) and (~preview_data.geometry.isna() & ~preview_data.geometry.is_empty).any():
                st_folium(
                    make_issue_map(preview_data, feature_id_column=feature_id_column, selected_issue=after_issue),
                    height=350,
                    use_container_width=True,
                    returned_objects=[],
                    key="repair_comparison_after",
                )
            else:
                st.info("No geometry will remain after these repairs.")
    button_cols = st.columns([1, 1, 4])
    if button_cols[0].button("Apply preview", type="primary"):
        next_audit = st.session_state.repair_audit + preview_audit
        if st.session_state.revision_history is None:
            st.session_state.revision_history = RevisionHistory(original_data)
        st.session_state.revision_history.commit(preview_data, next_audit)
        st.session_state.working_data = preview_data.copy()
        st.session_state.repair_audit = next_audit
        st.session_state.export_gpkg_bytes = None
        st.session_state.project_bundle_bytes = None
        st.session_state.spatial_issues = []
        st.session_state.clear_repair_form = True
        _clear_preview()
        st.rerun()
    if button_cols[1].button("Cancel preview"):
        _clear_preview()
        st.rerun()

history = st.session_state.revision_history
if history is not None and (history.index > 0 or history.can_redo):
    with st.expander("Repair history", expanded=False, icon=":material/history:"):
        st.caption("Undo and redo keep the original plus the five most recent working-copy versions in this session.")
        st.dataframe(
            st.session_state.repair_audit,
            width="stretch",
            hide_index=True,
            alt="Repair history showing the operations applied to the working copy.",
        )
        history_cols = st.columns(3)
        if history_cols[0].button("Undo last repair", disabled=history is None or not history.can_undo):
            st.session_state.working_data, st.session_state.repair_audit = history.undo()
            st.session_state.clear_repair_form = True
            _clear_preview()
            st.session_state.export_gpkg_bytes = None
            st.session_state.project_bundle_bytes = None
            st.session_state.spatial_issues = []
            st.rerun()
        if history_cols[1].button("Redo repair", disabled=history is None or not history.can_redo):
            st.session_state.working_data, st.session_state.repair_audit = history.redo()
            st.session_state.clear_repair_form = True
            _clear_preview()
            st.session_state.export_gpkg_bytes = None
            st.session_state.project_bundle_bytes = None
            st.session_state.spatial_issues = []
            st.rerun()
        if history_cols[2].button("Revert to original"):
            if history is not None:
                st.session_state.working_data, st.session_state.repair_audit = history.revert_to_original()
            else:
                st.session_state.working_data = original_data.copy()
                st.session_state.repair_audit = []
            st.session_state.clear_repair_form = True
            _clear_preview()
            st.session_state.export_gpkg_bytes = None
            st.session_state.project_bundle_bytes = None
            st.session_state.spatial_issues = []
            st.rerun()

st.header("Export")
st.caption("Download the current working copy, quality reports, or a portable project bundle.")
report = build_report(
    source_name=st.session_state.source_name,
    layer_name=st.session_state.layer_name,
    data=data,
    issues=issues,
    audit_log=st.session_state.repair_audit,
)
with st.container(horizontal=True, gap="small"):
    try:
        geojson_bytes = to_geojson_bytes(data, feature_id_column)
        st.download_button(
            "Download GeoJSON",
            data=geojson_bytes,
            file_name="cleaned_data.geojson",
            mime="application/geo+json",
            icon=":material/download:",
            width="content",
        )
    except GeoDataError as exc:
        st.error(str(exc))

    if st.session_state.export_gpkg_bytes is None:
        if st.button("Prepare GeoPackage export", icon=":material/package_2:", width="content"):
            try:
                st.session_state.export_gpkg_bytes = to_geopackage_bytes(data, feature_id_column)
            except GeoDataError as exc:
                st.session_state.export_gpkg_bytes = None
                st.error(f"GeoPackage export unavailable: {exc}")
    else:
        st.download_button(
            "Download GeoPackage",
            data=st.session_state.export_gpkg_bytes,
            file_name="cleaned_data.gpkg",
            mime="application/geopackage+sqlite3",
            icon=":material/download:",
            width="content",
        )

    st.download_button(
        "Download JSON report",
        data=report_json_bytes(report),
        file_name="quality_report.json",
        mime="application/json",
        icon=":material/data_object:",
        width="content",
    )
    st.download_button(
        "Download CSV report",
        data=report_csv_bytes(report),
        file_name="quality_report.csv",
        mime="text/csv",
        icon=":material/table_view:",
        width="content",
    )

with st.container(horizontal=True, gap="small"):
    if st.button("Prepare shareable project", icon=":material/archive:", width="content"):
        try:
            st.session_state.project_bundle_bytes = create_project_bundle(
                source_name=st.session_state.source_name,
                source_layer=st.session_state.layer_name,
                source_bytes=st.session_state.source_bytes or b"",
                original_data=original_data,
                working_data=data,
                feature_id_column=feature_id_column,
                rule_set=st.session_state.custom_rule_set,
                audit_log=st.session_state.repair_audit,
                report=report,
            )
        except GeoDataError as exc:
            st.session_state.project_bundle_bytes = None
            st.error(str(exc))
    if st.session_state.project_bundle_bytes is not None:
        st.download_button(
            "Download .gdcproj bundle",
            data=st.session_state.project_bundle_bytes,
            file_name="geo_quality_project.gdcproj",
            mime="application/vnd.gdc.project+zip",
            icon=":material/download:",
            width="content",
        )
    else:
        st.caption("The project bundle includes the source, both data copies, active rules, repair history, and quality report.")

with st.expander("About these checks", expanded=False, icon=":material/info:"):
    st.markdown(
        """
        - **Missing/empty geometry:** flags features with a null or empty shape.
        - **Invalid geometry:** checks Shapely validity and includes reasons when available.
        - **Exact duplicates:** compares normalized geometry representations; it does not compare attributes.
        - **Required fields:** checks only the fields you selected, including blank strings.
        - **Mixed geometry:** reports a layer containing multiple geometry types; this may be intentional.
        - **Geographic bounds:** runs only when the file declares a geographic CRS. It does not verify that CRS metadata is correct.
        - **Unknown CRS:** never inferred by this app. Standard GeoJSON is interpreted as WGS 84 by its format convention; this warning is more commonly relevant to formats such as GeoPackage.
        """
    )
