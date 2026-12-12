# GeoQA

A local-first Streamlit app for finding, inspecting, and reporting quality problems in vector data. It offers previewable repairs on a separate working copy. No API key, paid service, or external basemap tiles are required.

## Run locally

Use Python 3.10 or later. Python 3.12 is recommended.

```powershell
cd E:\internfeel-social\geo-data-quality-checker
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
streamlit run app.py
```

Open the local address printed by Streamlit. The app has no external data service; in local mode, processing happens in the local Python process. Uploads are limited to 100 MB.

## Deploy on Streamlit Community Cloud

The app is configured to run from the repository root with `app.py` as its entrypoint. To deploy it:

1. Push this project to a GitHub repository.
2. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/) with GitHub and connect the repository. Private repositories require granting Community Cloud additional GitHub access.
3. Create an app using the repository, the `main` branch, and `app.py`.
4. In **Advanced settings**, select Python 3.12, then deploy.

Community Cloud rebuilds the app when its GitHub repository changes. The dependency versions are pinned in `requirements.txt` to match the environment used for verification. No Streamlit secrets or external API keys are required. Hosted uploads are processed on Streamlit's server; do not upload sensitive datasets unless that hosting arrangement is appropriate for them.

To run the automated checks:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Supported inputs

- GeoJSON and JSON vector files.
- GeoPackage; select a layer when needed.
- Zipped Shapefile; the archive must include matching `.shp`, `.shx`, and `.dbf` files. `.prj` and `.cpg` are used when provided. Unsafe archive paths and oversized archives are rejected.
- KML and KMZ, depending on the installed GDAL drivers.
- CSV points; select distinct X and Y columns and explicitly confirm the CRS. Invalid or missing coordinate rows are retained with empty geometry so the checker can report them.

The app creates a session-only feature ID for mapping findings across a working session. It does not preserve every provider-specific schema or metadata detail on export.

## Standard checks

- Missing or empty geometry.
- Invalid geometry, with validity reasons where available.
- Exact duplicate geometry, independent of attributes.
- Missing or whitespace-only values in user-selected required fields.
- Mixed geometry types.
- Longitude/latitude plausibility bounds, only when the data declares a geographic CRS. This does not prove the CRS is correct.
- Missing CRS warning. The app never guesses or silently assigns a CRS.

## Custom rules

Rule sets can be edited in the app or imported/exported as portable JSON. Supported rule kinds are:

- `required` and `allowed_values` for attributes.
- `numeric_range` for numeric attributes.
- `geometry_type` for an expected geometry type.
- `min_area` / `max_area` for polygon geometry and `min_length` / `max_length` for line geometry.

Example:

```json
{
  "version": 1,
  "name": "Asset checks",
  "rules": [
    {"id": "population-range", "kind": "numeric_range", "field": "population", "min": 0, "max": 1000000},
    {"id": "status-values", "kind": "allowed_values", "field": "status", "values": ["active", "retired"]}
  ]
}
```

Area and length rules require a known projected CRS and use its units. No unit conversion is inferred.

## Opt-in spatial checks

The **Advanced spatial checks** panel includes:

- Positive-area polygon overlaps and small-area overlaps under a configurable threshold.
- Line features without an endpoint connected to another feature within a configurable tolerance.
- Features not fully covered by a user-provided polygon boundary.
- Uncovered polygon areas inside a user-provided boundary, shown as an overlay.

Area and distance thresholds use the dataset CRS units. These checks require a known projected CRS; a geographic CRS is rejected for planar measurements. Overlaps and network gaps may be intentional, so these checks are opt-in and results need domain review. Coverage gaps are calculated only relative to the supplied boundary and input polygon coverage.

## Repairs and exports

Repairs run on an in-memory working copy. The app previews the expected changes before applying them:

- Remove missing or empty geometries.
- Remove exact duplicate geometries, keeping the first occurrence.
- Attempt to repair invalid shapes with Shapely `make_valid`.
- Drop rows missing selected required-field values.

Applied changes can be reverted to the original upload during the current session. Geometry repair may change a shape or its geometry type; review all output before critical use.

Export the working copy as GeoJSON or GeoPackage, and download a JSON or CSV quality report with findings and repair history. GeoJSON is reprojected to WGS 84; it requires a declared CRS. GeoPackage writing depends on the installed GDAL stack.

## Batch scans and repair history

Batch scan accepts up to 20 GeoJSON/JSON, GeoPackage, zipped Shapefile, KML, or KMZ files with a 250 MB combined limit. It scans one file per step so you can stop before the next file, shows progress and per-layer errors, and provides a combined JSON/CSV report with recurring findings. You can open any successfully scanned layer in the single-dataset view to inspect or repair it. CSV files are excluded from batch scans because their coordinate columns and CRS need per-file choices.

Batch scans never apply repairs. For an individual dataset, the repair preview shows before/after maps, removed feature IDs, and geometries whose normalized shapes change. Undo and redo retain the original plus the five most recent working-copy versions during the session; **Revert to original** remains available.

## Local project handoff and rule drafting

Open **More exports** and select **Prepare project bundle** to create a `.gdcproj` bundle with the uploaded source, original and working copies, active rules, repair history, and a quality report. Download and open the bundle in the app to continue the session on another machine. The app does not sync projects or share them automatically; anyone receiving the file can read its data, so share it through a channel appropriate for the dataset.

The optional offline rule drafter recognizes a small set of explicit patterns for required fields, allowed values, numeric ranges, geometry types, polygon areas, and line lengths. It converts them to editable JSON. It does not use a language model or send data anywhere; review and apply each generated rule set yourself.

## Privacy and deployment

Files are processed by the local Python process when run locally. The app may briefly write uploaded or exported files to a local temporary directory for GDAL-backed I/O. Data and repair history are held in memory for the current session; the app does not persist them automatically. A project bundle is only saved when you explicitly prepare and download it. No remote basemap tiles are requested. Folium's browser assets may still need internet access, depending on the environment.

A hosted Streamlit deployment processes uploads on its server. Review the hosting provider's data and privacy model before uploading sensitive data. This project is not a team service and does not provide authentication, durable storage, or access controls.

## Project layout

```text
app.py                         Streamlit interface and session workflow
geo_quality/io.py              Format loading and export
geo_quality/checks.py          Standard deterministic checks
geo_quality/rules.py           Portable custom validation rules
geo_quality/rule_assistant.py  Deterministic offline rule drafts
geo_quality/spatial_checks.py  Optional topology and network checks
geo_quality/repairs.py         Previewable repair operations
geo_quality/history.py         Bounded undo/redo snapshots
geo_quality/batch.py           Batch scans and combined reports
geo_quality/projects.py        Portable project bundle import/export
geo_quality/reporting.py       JSON and CSV reports
geo_quality/mapping.py         Offline Folium map and issue overlays
sample_data/                   Deliberately messy demo dataset
tests/                         MVP and Phase 1/2/3 checks
PLAN.md                        Product scope and roadmap
```

## Current limits

- The map and repair tools operate on one active dataset at a time; batch results can open a layer into that workflow.
- Batch cancellation happens between files; a file currently being read or checked must finish first.
- No automatic project persistence, live collaboration, team accounts, or database connections. Project bundles are shared manually.
- No AI model is used; rule drafts use explicit offline patterns, and findings remain deterministic.
- Very large or unusually complex files can exceed practical memory or processing limits even below the upload-size cap.
- Geometry repairs do not guarantee preservation of intended meaning.
