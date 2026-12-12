# Demo script

1. Start the app and choose **Load sample data**.
2. Under **Required fields**, choose fields and select `asset_id`.
3. Point out the self-crossing polygon, duplicate point, null geometry, empty polygon, and out-of-range coordinate.
4. Choose **Invalid geometry** in the map highlight menu and inspect the affected feature.
5. Preview **Attempt to repair invalid geometries** and explain that the source file is not changed.
6. Apply the preview and show that the app reruns the findings on the working copy.
7. Preview and apply duplicate and empty-geometry removal separately, then show the repair history.
8. Download the cleaned GeoJSON; open **More exports** to download the JSON report.
9. Explain that a missing CRS is never guessed. GeoJSON uses WGS 84 by format convention; this warning applies to inputs such as a GeoPackage whose layer does not declare a CRS.
