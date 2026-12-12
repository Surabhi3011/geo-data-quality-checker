# Geo Data Quality Checker — Build Plan

## 1. Product idea

Build a local-first web app that helps GIS analysts inspect a vector dataset, understand data quality problems, and export a corrected copy. The app should make spatial errors visible and explainable instead of silently changing data.

**Working name:** Geo Data Quality Checker  
**One-line pitch:** Upload a geospatial file, find data problems on a map, review safe repairs, and export a cleaned copy with a quality report.

## 2. Target user and problem

The first user is a GIS analyst, data analyst, or operations team member who receives vector files from multiple sources. Before analysis, they often need to discover issues such as invalid shapes, missing attributes, duplicate features, or an absent coordinate reference system. Today this can mean running several tools and scripts, then manually tracking what was changed.

The MVP should answer three questions quickly:

1. What quality issues are present in this file?
2. Where are the affected features, and why is each issue important?
3. What can I safely fix, and what will the exported file contain?

## 3. Product principles

- **Local-first:** files are processed on the user’s machine; no account, API key, paid data service, or hosted backend is required for the demo.
- **Explain findings:** each issue has a plain-language description, count, severity, and affected-feature view.
- **Never guess spatial metadata:** do not infer or silently assign a coordinate reference system (CRS). Ask the user to confirm a CRS if the file has none.
- **Preview before repair:** show the proposed change and its impact before applying it.
- **Keep the source intact:** edits apply to an in-memory working copy; export creates a new file.
- **Show provenance:** provide a report listing checks, repairs, and unresolved issues.

## 4. MVP scope

### In scope

- Upload one vector dataset at a time.
- Support GeoJSON, JSON, GeoPackage, zipped Shapefile, KML/KMZ, and CSV coordinates. Let the user select a GeoPackage layer; require explicit coordinate fields and CRS for CSV.
- Read the dataset and show its feature count, geometry type(s), CRS, and attribute fields.
- Run a deterministic set of quality checks:
  - Missing or empty geometries.
  - Invalid geometries, with the validation reason where available.
  - Exact duplicate geometries.
  - Missing values in user-selected required fields.
  - Mixed geometry types.
  - Geographic coordinates outside valid longitude/latitude bounds, only when the CRS is known to be geographic.
  - Missing CRS metadata as a warning requiring user review.
- Display the data on an interactive map, with issue categories that can be toggled and affected features highlighted.
- Let users select supported repairs, inspect a before/after summary, and apply them to the working copy:
  - Remove empty geometries.
  - Remove exact duplicate geometries, keeping the first occurrence.
  - Attempt to repair invalid geometries with a geometry repair operation, and report any that remain invalid.
  - Drop rows missing values in selected required fields.
- Export a new GeoJSON or GeoPackage and download a JSON or CSV quality report.
- Import and export custom JSON validation rule sets for required fields, allowed values, numeric ranges, geometry types, and projected-CRS area/length thresholds.
- Run opt-in polygon overlap, small-overlap, line endpoint connectivity, boundary containment, and boundary-relative coverage-gap checks using a known projected CRS.
- Include a small sample dataset with deliberately introduced issues and a short guided demo.

### Out of scope for the two-day MVP

- Satellite imagery, raster analysis, geocoding, external APIs, cloud storage, team accounts, database connections, and large-scale batch processing.
- Automatic CRS detection or silent CRS assignment.
- Batch processing, undo/redo, persistent projects, shared workspaces, and team accounts.
- Arbitrary field transformation, full schema mapping, or a general-purpose GIS editor.
- Production deployment, user authentication, and persistent storage.
- Guaranteed preservation of every provider-specific metadata field on export.

## 5. User journey

1. **Open the app.** A short intro explains local processing and supported formats.
2. **Load data.** The user uploads a supported vector format. For a multi-layer GeoPackage, they choose a layer. For CSV, they select coordinate columns and confirm the CRS.
3. **Review the dataset summary.** Show feature count, geometry type, CRS, field list, and file name. If CRS is absent, explain that geographic bounds checks and reprojection are unavailable until the user supplies the correct CRS.
4. **Choose required fields.** The user can optionally mark fields that should not be blank.
5. **Run checks.** Show progress, then a compact scorecard and issue list.
6. **Inspect an issue.** Selecting a category filters/highlights affected features on the map and reveals example row IDs and the reason for the finding.
7. **Review repairs.** The repair panel lists eligible actions and the expected number of features affected. The user selects actions and previews the result.
8. **Apply and recheck.** Apply the chosen actions to a working copy, rerun checks, and show which issues were fixed and which remain.
9. **Export.** Download the cleaned dataset and a separate report. The source upload remains unchanged.

## 6. Interface outline

### Main screen

- Header: app name, one-line purpose, and a “processed locally” note.
- Upload area with format guidance and sample-data button.
- Dataset summary strip: feature count, geometry type, CRS, selected layer.
- Main workspace in two columns:
  - **Map:** features styled by selected issue; click a feature to inspect its attributes and findings.
  - **Quality panel:** overall summary and issue cards with severity, counts, and “Show on map” actions.
- Bottom or side section: repair choices, preview summary, apply button, export actions, and report download.

### Issue card content

Each card should include a short title, severity, affected count, one-sentence explanation, repair availability, and an action to highlight affected features. Avoid a single unexplained “quality score”; if a score is used, show how it is calculated and keep issue counts visible.

### Severity rules

- **Error:** likely to break or materially distort common GIS operations (for example, invalid or empty geometry).
- **Warning:** requires human judgment (for example, missing CRS or mixed geometry types).
- **Info:** useful cleanup opportunity (for example, exact duplicate geometry or selected-field nulls).

Severity is a usability aid, not a claim that every dataset must satisfy one universal standard.

## 7. Technical approach

### Suggested stack

- **Python** for file handling and spatial checks.
- **Streamlit** for the local browser UI and file downloads.
- **GeoPandas** for vector data loading, attributes, CRS, and export.
- **Shapely** for geometry validation, duplicate comparison, and safe repair attempts.
- **Pyogrio** (through GeoPandas where available) for efficient GDAL-backed file I/O.
- **Folium + streamlit-folium** for the interactive map.
- **Pandas** for tabular summaries and downloadable reports.

Use freely available open-source packages and process files locally. Do not call a hosted LLM, mapping API, tile service that requires a key, or paid data API in the MVP. For a fully offline demo, use a simple neutral basemap or make the map work without a basemap; clearly indicate if an optional online basemap is enabled.

### Suggested project layout

```text
geo-data-quality-checker/
  PLAN.md
  README.md
  requirements.txt
  app.py
  geo_quality/
    __init__.py
    io.py                 # file and layer loading, format validation
    checks.py             # deterministic quality checks
    rules.py              # portable custom validation rules
    rule_assistant.py     # offline rule drafts from explicit phrases
    spatial_checks.py     # opt-in topology and network checks
    repairs.py            # previewable transformations
    history.py            # bounded session undo/redo
    batch.py              # bounded batch scanning and reports
    projects.py            # portable project bundles
    reporting.py           # report and summary generation
    mapping.py            # map styling and issue filtering
  sample_data/
    demo_issues.geojson
    demo_expected_findings.json
  docs/
    demo_script.md
```

Keep the checks and repairs outside the Streamlit page code so they remain understandable and reusable. Prefer small functions with explicit inputs and outputs. Store the original dataset and a separate working copy in session state; do not mutate the original object.

## 8. Data and safety rules

- Set a reasonable upload-size limit and show a useful message when a file is too large or unsupported.
- Validate file type and parsing errors; do not trust only the filename extension.
- For GeoPackage, list vector layers and require a choice when more than one is present.
- Keep a stable feature identifier for the session even if the source has no unique ID; label it as a generated session ID.
- Treat missing CRS as unknown. Never assume WGS84 from coordinate values alone.
- Run the longitude/latitude bounds rule only when the declared CRS is geographic. Clearly label the check as a plausibility check, not proof of correct CRS.
- Geometry repair can alter shape. Show how many geometries changed and how many remain invalid; let the user cancel before export.
- Keep an audit entry for each action: check or repair name, number of affected features, and whether the action was applied.
- Make clear that the exported file is a new output and recommend keeping the original source file.

## 9. Two-day implementation schedule

### Day 1 — Data flow and useful findings

1. Create the Python app structure and dependency list.
2. Build upload and loading for GeoJSON and GeoPackage, including layer selection.
3. Add dataset summary and readable error states.
4. Implement the first deterministic checks: empty/missing geometry, invalid geometry, exact duplicate geometry, selected-field nulls, mixed geometry types, and missing CRS.
5. Create the demo dataset with known examples for each supported finding.
6. Add issue summaries and a simple attribute table.

**Day 1 milestone:** a user can load a sample file, run checks, and understand the findings.

### Day 2 — Map, repair, and shareable demo

1. Add issue filtering and highlighting on the map.
2. Add repair selection and a before/after preview.
3. Apply safe repairs to a working copy and rerun the checks.
4. Add GeoJSON export and GeoPackage export if the local GDAL stack supports it cleanly; keep GeoJSON as the guaranteed export path.
5. Generate a downloadable quality report.
6. Polish labels, empty states, error messages, and sample-data walkthrough.
7. Write a README with setup steps, supported checks, limitations, screenshots, and a short demo script.

**Day 2 milestone:** a user can inspect, repair, recheck, and export a dataset with an audit report.

## 10. Definition of done

The two-day MVP is ready to show when:

- A new user can start it locally using the README instructions without API keys or paid services.
- The sample dataset loads and the app identifies its deliberately planted issues.
- Every finding has a count and an explanation; spatial findings can be located on the map where applicable.
- A user can preview and apply at least empty-geometry removal, exact-duplicate removal, and invalid-geometry repair to a working copy.
- The app reruns checks after repairs and reports remaining issues.
- The user can download a new dataset and a machine-readable report.
- Missing or ambiguous CRS is surfaced clearly and never silently guessed.
- Errors such as unsupported input, unreadable files, and missing layers are explained in the UI.

## 11. Demo narrative for a hiring conversation

Use the bundled messy dataset and walk through one issue end to end: load it, inspect an invalid geometry and its map location, preview the repair count, apply the repair, rerun checks, then export the cleaned file and report. Explain one case the app deliberately refuses to automate (unknown CRS) and why that protects the user from misleading results.

The hiring signal is the complete workflow: geospatial correctness, careful data handling, understandable interaction design, and a clear account of tradeoffs—not just a map screenshot.

## 12. Post-MVP roadmap

The two-day build is a focused proof of value. Add the following features after the demo, prioritizing based on feedback from GIS analysts and the datasets they actually work with.

### Phase 1 — Broaden useful data checks — completed

Implemented in the current app: zipped Shapefile, KML/KMZ and CSV point input; portable JSON rules; projected-CRS polygon overlap and small-overlap checks; line endpoint connectivity; boundary containment and boundary-relative polygon coverage gaps. These checks have automated coverage in `tests/test_phase1.py`. CSV requires explicit coordinates and CRS. Boundary-based gap detection compares polygon coverage only to the supplied boundary; it does not infer the intended coverage model.

1. **Additional input formats**
   - Support zipped Shapefiles, including validation that all required companion files are present.
   - Support KML/KMZ and CSV files with user-selected longitude/latitude or projected coordinate columns.
   - For CSV coordinate imports, require the user to select the coordinate fields and confirm the CRS; do not infer either silently.
   - Add clear format-specific import errors and document any format limitations.

2. **More spatial validation rules**
   - Check gaps, overlaps, and sliver polygons in a selected polygon layer.
   - Check disconnected line segments and basic network connectivity for line layers.
   - Check whether features fall outside a user-provided boundary layer.
   - Let users choose the layers involved and explain the tolerance or assumptions used by each rule.
   - Keep checks opt-in where a finding may be valid for the user’s data model. For example, overlapping polygons may be intentional.

3. **Configurable validation rules**
   - Let users create and save rules for required fields, allowed values, numeric ranges, geometry type, and spatial thresholds.
   - Allow a rule set to be exported/imported as a portable JSON file so teams can reuse it without an account.
   - Show the rule definition, affected feature count, and examples for every result.

### Phase 2 — Scale the workflow — completed

Implemented in the current app: bounded multi-file scans, per-layer and recurring-issue reports, CSV/JSON downloads, opening a scanned layer for repair, incremental progress with cancellation between files, before/after maps and stable changed/removed IDs, and bounded in-session undo/redo. Batch scanning is intentionally read-only and scans one file per user action so the user can stop before the next file. Browser folder access is not included; files are selected explicitly.

4. **Batch processing**
   - Select multiple files and run the same rule set across them.
   - Produce a per-file summary and a combined report that highlights recurring problems.
   - Allow individual files to be opened for map inspection and repair; do not silently apply repairs to an entire batch.
   - Add progress between files, cancellation before the next file, and useful error reporting for files that cannot be read.

5. **Safer repair and review tools**
   - Add a before/after geometry comparison view and show which feature IDs changed.
   - Provide undo/redo within the current session and let users discard all proposed repairs to return to the original input.
   - Add repair options where appropriate, with explicit descriptions of their tradeoffs.
   - Keep an audit trail and rerun all checks after each applied change.

### Phase 3 — Local handoff and assisted workflows — local slice implemented

Implemented for the no-cost, local-first build: portable `.gdcproj` bundles carry the source file, original and current working copies, active rules, repair audit, and quality report; a limited offline helper turns recognized plain-language patterns into editable JSON rules. Project files are shared manually. The app does not sync or persist data automatically, and it does not call an AI service.

6. **Team workflows and data connections**
   - Save and reopen portable project bundles with source and working copies, rules, repair history, and reports. **Implemented.**
   - Share project bundles and rule sets manually; automatic sync and shared workspaces remain future work.
   - Consider connections to common GIS data stores and databases after identifying target users’ actual environments. **Deferred.**
   - Decide between a self-hosted team deployment and a managed service based on customer needs. Hosted collaboration, persistent storage, authentication, and database access may introduce operating costs and security requirements; keep local mode available.
   - Add permissions and access controls before enabling shared editing or access to sensitive datasets.

7. **Optional AI assistance**
   - Offer plain-language explanations of deterministic findings and help users draft validation rules from a description. A deterministic offline rule drafter is implemented for common explicit patterns; it is not generative AI.
   - Keep all geometry checks, counts, and repairs deterministic and inspectable; AI must not be the source of the finding or silently change data.
   - Require user review before saving a generated rule or applying a repair. **Implemented for offline drafts.**
   - Defer hosted AI integration unless users request it; disclose any data transfer and retain the no-API local workflow.

### Roadmap order

Recommended order: **additional formats → configurable rules and high-value spatial checks → repair review and undo → batch processing → local project handoff and offline assistance → hosted collaboration, database connections, or AI only if requested.** The local-first portions of all three phases are implemented. Revisit the deferred hosted work after observing which file types, issue categories, and collaboration needs appear in user interviews or demo feedback.
