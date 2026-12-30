"""High-level UI <-> KiCad IPC controller shared across PCB plugins."""

from __future__ import annotations

from typing import Any

from tools.kicad_toolkit_core.pcb_ipc import OverlayMarker, PcbIpcClient


class UiIpcBridge:
    """Connects wxPython frames to `PcbIpcClient` with safe status reporting."""

    def __init__(self, board_override: Any | None = None, socket_path: str | None = None) -> None:
        self.client = PcbIpcClient(board_override=board_override, socket_path=socket_path)
        if board_override is None:
            self.client.connect()

    @property
    def status_label(self) -> str:
        info = self.client.info
        if info.connected:
            return f"IPC Connected ({info.kicad_version})"
        return "Offline / File Mode"

    def highlight_refs(self, refs: list[str]) -> int:
        return self.client.select_refs(refs)

    def highlight_vias(self, uuids: list[str]) -> int:
        return self.client.select_vias_by_uuid(uuids)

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
