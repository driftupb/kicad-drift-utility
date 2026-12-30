"""High-level UI <-> KiCad IPC controller shared across PCB plugins."""

from __future__ import annotations

from typing import Any

from tools.kicad_toolkit_core.pcb_ipc import OverlayMarker, PcbIpcClient


class UiIpcBridge:
    """Connects wxPython frames to `PcbIpcClient` with live read/write and two-way selection sync."""

    def __init__(
        self,
        board_override: Any | None = None,
        socket_path: str | None = None,
        *,
        auto_connect: bool = True,
    ) -> None:
        self.client = PcbIpcClient(board_override=board_override, socket_path=socket_path)
        if board_override is None and auto_connect:
            self.client.connect()

    @property
    def is_connected(self) -> bool:
        return self.client.is_connected

    @property
    def active_board_name(self) -> str:
        return self.client.info.board_name

    @property
    def active_board_path(self) -> str:
        return self.client.info.board_path

    @property
    def status_label(self) -> str:
        info = self.client.info
        if info.connected:
            return f"LIVE IPC ({info.kicad_version})"
        return "Offline / Not Connected"

    def reconnect(self) -> bool:
        return self.client.connect().connected

    def extract_live_rich_board(self) -> dict[str, Any]:
        return self.client.extract_live_rich_board()

    def get_selected_via_uuids(self) -> set[str]:
        return self.client.get_selected_via_uuids()

    def get_selected_refs(self) -> set[str]:
        return self.client.get_selected_refs()

    def highlight_refs(self, refs: list[str]) -> int:
        return self.client.select_refs(refs)

    def highlight_vias(self, uuids: list[str]) -> int:
        return self.client.select_vias_by_uuid(uuids)

    def delete_vias(self, uuids: list[str], *, refill_zones: bool = False) -> int:
        return self.client.delete_vias_by_uuid(uuids, refill_zones=refill_zones)

    def apply_fanout_live(
        self,
        tracks: list[dict[str, Any]],
        vias: list[dict[str, Any]],
        zones: list[dict[str, Any]] | None = None,
        *,
        fill_zones: bool = True,
    ) -> dict[str, Any]:
        return self.client.apply_fanout_live(tracks, vias, zones, fill_zones=fill_zones)

    def apply_silkscreen_live(
        self,
        refdes_updates: list[dict[str, Any]],
        silk_lines: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.client.apply_silkscreen_live(refdes_updates, silk_lines)

    def apply_netclasses_live(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        return self.client.apply_netclasses_live(rows)

    def show_fanout_preview(self, pad_candidates: list[dict[str, Any]]) -> dict[str, Any]:
        """Render color-tagged preview markers for Green (will_fanout), Gray (skipped), Yellow (blocked)."""
        markers: list[OverlayMarker] = []
        for c in pad_candidates:
            px, py = c.get("pad_xy", [0.0, 0.0])
            status = c.get("status", "skipped")
            tag = {"will_fanout": "GREEN", "skipped": "GRAY", "blocked": "YELLOW"}.get(status, "GRAY")
            markers.append(
                OverlayMarker(
                    kind="circle",
                    x1_mm=float(px),
                    y1_mm=float(py),
                    radius_mm=0.45,
                    tag=f"{tag}:{c.get('ref', '')}.{c.get('pad', '')}",
                )
            )
            if status == "will_fanout" and c.get("via_xy"):
                vx, vy = c["via_xy"]
                markers.append(
                    OverlayMarker(
                        kind="line",
                        x1_mm=float(px),
                        y1_mm=float(py),
                        x2_mm=float(vx),
                        y2_mm=float(vy),
                        tag=f"STUB:{c.get('ref', '')}",
                    )
                )
        return self.client.render_preview_overlays(markers)

    def show_refdes_preview(self, placements: list[dict[str, Any]], arrows: list[dict[str, Any]]) -> dict[str, Any]:
        """Render proposed RefDes boxes & leader arrows on `User.Comments` before commit."""
        markers: list[OverlayMarker] = []
        for p in placements:
            x, y = float(p.get("x", 0.0)), float(p.get("y", 0.0))
            markers.append(
                OverlayMarker(
                    kind="text",
                    x1_mm=x,
                    y1_mm=y,
                    text=str(p.get("ref", "")),
                    tag="REFDES_PREVIEW",
                )
            )
        for a in arrows:
            markers.append(
                OverlayMarker(
                    kind="line",
                    x1_mm=float(a.get("x1", 0.0)),
                    y1_mm=float(a.get("y1", 0.0)),
                    x2_mm=float(a.get("x2", 0.0)),
                    y2_mm=float(a.get("y2", 0.0)),
                    tag="ARROW_PREVIEW",
                )
            )
        return self.client.render_preview_overlays(markers)

    def clear_markers(self) -> dict[str, Any]:
        return self.client.clear_overlays()
