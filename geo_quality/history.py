"""Small in-session undo/redo history for repaired GeoDataFrames."""

from __future__ import annotations

from typing import Any

import geopandas as gpd


class RevisionHistory:
    """Keep a bounded number of full working-copy snapshots."""

    def __init__(self, original: gpd.GeoDataFrame, *, max_states: int = 6) -> None:
        if max_states < 2:
            raise ValueError("History must keep the original and at least one later state.")
        self.max_states = max_states
        self.snapshots: list[dict[str, Any]] = [{"data": original.copy(), "audit": []}]
        self.index = 0

    @property
    def can_undo(self) -> bool:
        return self.index > 0

    @property
    def can_redo(self) -> bool:
        return self.index < len(self.snapshots) - 1

    def commit(self, data: gpd.GeoDataFrame, audit: list[dict[str, Any]]) -> None:
        self.snapshots = self.snapshots[: self.index + 1]
        self.snapshots.append({"data": data.copy(), "audit": [dict(item) for item in audit]})
        if len(self.snapshots) > self.max_states:
            self.snapshots.pop(0)
        self.index = len(self.snapshots) - 1

    def undo(self) -> tuple[gpd.GeoDataFrame, list[dict[str, Any]]]:
        if self.can_undo:
            self.index -= 1
        return self.current()

    def redo(self) -> tuple[gpd.GeoDataFrame, list[dict[str, Any]]]:
        if self.can_redo:
            self.index += 1
        return self.current()

    def revert_to_original(self) -> tuple[gpd.GeoDataFrame, list[dict[str, Any]]]:
        self.index = 0
        return self.current()

    def current(self) -> tuple[gpd.GeoDataFrame, list[dict[str, Any]]]:
        state = self.snapshots[self.index]
        return state["data"].copy(), [dict(item) for item in state["audit"]]
