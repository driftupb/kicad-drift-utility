"""KiCad 9/10 IPC API (`kicad-python` / `kipy`) client wrapper & Canvas Overlay Manager.

Provides:
- Safe lazy connection to KiCad 9/10 IPC socket (`KICAD_API_SOCKET`) with clean offline fallback.
- Atomic single-undo transaction context (`atomic_commit` -> `begin_commit` / `push_commit` / `drop_commit`).
- Live PCB selection & focus (`select_items`, `select_refs`, `select_vias_by_uuid`).
- Tagged `PCB_GROUP` canvas preview markers (`_toolkit_overlay`) on `User.Comments` / `User.Eco1`
  with guaranteed one-click cleanup.
- Injectable transport/board interface (`MockIpcBoard`) for deterministic headless unit testing.
"""

from __future__ import annotations

import os
import uuid as _uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

OVERLAY_GROUP_NAME = "_toolkit_overlay"
DEFAULT_OVERLAY_LAYER = "User.Comments"


@dataclass
class OverlayMarker:
    """A temporary visual preview shape to render on KiCad's PCB canvas."""

    kind: str  # "rect" | "circle" | "line" | "text"
    layer: str = DEFAULT_OVERLAY_LAYER
    x1_mm: float = 0.0
    y1_mm: float = 0.0
    x2_mm: float = 0.0
    y2_mm: float = 0.0
    radius_mm: float = 0.5
    stroke_mm: float = 0.15
    text: str = ""
    tag: str = ""


class MockIpcBoard:
    """In-memory mock of `kipy.board.Board` for headless unit & GUI smoke testing."""

    def __init__(self, name: str = "mock_board.kicad_pcb", items: list[dict[str, Any]] | None = None) -> None:
        self.name = name
        self.items: dict[str, dict[str, Any]] = {}
        for it in items or []:
            uid = it.get("id") or it.get("uuid") or str(_uuid.uuid4())
            rec = dict(it)
            rec["id"] = uid
            self.items[uid] = rec
        self.groups: dict[str, dict[str, Any]] = {}
        self.selection: list[str] = []
        self.commits: list[dict[str, Any]] = []
        self._active_commit: dict[str, Any] | None = None

    def begin_commit(self) -> dict[str, Any]:
        c = {"id": str(_uuid.uuid4()), "state": "open", "description": ""}
        self._active_commit = c
        return c

    def push_commit(self, commit: dict[str, Any], message: str = "") -> None:
        commit["state"] = "pushed"
        commit["description"] = message
        self.commits.append(commit)
        self._active_commit = None

    def drop_commit(self, commit: dict[str, Any]) -> None:
        commit["state"] = "dropped"
        self.commits.append(commit)
        self._active_commit = None

    def get_items(self) -> list[dict[str, Any]]:
        return list(self.items.values())

    def get_footprints(self) -> list[dict[str, Any]]:
        return [it for it in self.items.values() if it.get("type") == "footprint"]

    def get_vias(self) -> list[dict[str, Any]]:
        return [it for it in self.items.values() if it.get("type") == "via"]

    def get_groups(self) -> list[dict[str, Any]]:
        return list(self.groups.values())

    def clear_selection(self) -> None:
        self.selection.clear()

    def add_to_selection(self, items: list[Any]) -> None:
        for it in items:
            uid = it["id"] if isinstance(it, dict) else getattr(it, "id", str(it))
            if uid not in self.selection:
                self.selection.append(uid)

    def create_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        created: list[dict[str, Any]] = []
        for it in items:
            rec = dict(it)
            uid = rec.get("id") or str(_uuid.uuid4())
            rec["id"] = uid
            if rec.get("type") == "group":
                self.groups[uid] = rec
            else:
                self.items[uid] = rec
            created.append(rec)
        return created

    def remove_items(self, items: list[Any]) -> int:
        removed = 0
        for it in items:
            uid = it["id"] if isinstance(it, dict) else getattr(it, "id", str(it))
            if uid in self.items:
                del self.items[uid]
                removed += 1
            if uid in self.groups:
                del self.groups[uid]
                removed += 1
            if uid in self.selection:
                self.selection.remove(uid)
        return removed


@dataclass
class IpcConnectionInfo:
    connected: bool
    mode: str  # "ipc" | "mock" | "offline"
    kicad_version: str = ""
    board_name: str = ""
    socket_path: str = ""
    error: str = ""


class PcbIpcClient:
    """High-level KiCad 9/10 IPC API bridge with atomic commits, selection, and overlay groups."""

    def __init__(self, board_override: Any | None = None, socket_path: str | None = None) -> None:
        self._socket_path = socket_path or os.environ.get("KICAD_API_SOCKET") or ""
        self._kicad: Any = None
        self._board: Any = board_override
        self._is_mock = board_override is not None
        self._info = IpcConnectionInfo(
            connected=board_override is not None,
            mode="mock" if board_override is not None else "offline",
            kicad_version="10.0-mock" if board_override is not None else "",
            board_name=getattr(board_override, "name", "") if board_override is not None else "",
            socket_path=self._socket_path,
        )

    @property
    def info(self) -> IpcConnectionInfo:
        return self._info

    @property
    def is_connected(self) -> bool:
        return self._info.connected and self._board is not None

    @property
    def board(self) -> Any:
        return self._board

    def connect(self, socket_path: str | None = None) -> IpcConnectionInfo:
        """Connect to a live KiCad 9/10 IPC instance if `kipy` and socket are available."""
        if self._is_mock and self._board is not None:
            return self._info
        sock = socket_path or self._socket_path or os.environ.get("KICAD_API_SOCKET") or ""
        try:
            import kipy  # type: ignore

            kwargs = {"socket_path": sock} if sock else {}
            client = kipy.KiCad(**kwargs)
            ver = str(client.get_version())
            board = client.get_board()
            self._kicad = client
            self._board = board
            self._info = IpcConnectionInfo(
                connected=True,
                mode="ipc",
                kicad_version=ver,
                board_name=getattr(board, "name", ""),
                socket_path=sock,
            )
        except ImportError:
            self._info = IpcConnectionInfo(
                connected=False,
                mode="offline",
                socket_path=sock,
                error="kicad-python (kipy) not installed — running in file-backed mode.",
            )
        except Exception as exc:
            self._info = IpcConnectionInfo(
                connected=False,
                mode="offline",
                socket_path=sock,
                error=f"KiCad IPC unavailable ({exc}) — running in file-backed mode.",
            )
        return self._info

    @contextmanager
    def atomic_commit(self, description: str = "KiCad Toolkit Action") -> Iterator[Any]:
        """Wrap board edits in a single atomic KiCad undo/redo commit."""
        if not self.is_connected:
            yield None
            return
        commit = self._board.begin_commit()
        try:
            yield commit
        except Exception:
            try:
                self._board.drop_commit(commit)
            except Exception:
                pass
            raise
        else:
            if hasattr(self._board, "push_commit"):
                self._board.push_commit(commit, description)
            elif hasattr(commit, "push"):
                commit.push()

    def select_refs(self, refs: list[str]) -> int:
        """Select footprints by reference designator live on the PCB canvas."""
        if not self.is_connected or not refs:
            return 0
        wanted = set(refs)
        matches: list[Any] = []
        for fp in self._board.get_footprints():
            ref = fp.get("ref") if isinstance(fp, dict) else getattr(getattr(fp, "reference_field", None), "text", "")
            if hasattr(ref, "value"):
                ref = ref.value
            if str(ref) in wanted:
                matches.append(fp)
        self._board.clear_selection()
        if matches:
            self._board.add_to_selection(matches)
        return len(matches)

    def select_vias_by_uuid(self, uuids: list[str]) -> int:
        """Select vias by UUID live on the PCB canvas (used by Via Stitch Undoer)."""
        if not self.is_connected or not uuids:
            return 0
        wanted = set(uuids)
        matches: list[Any] = []
        vias = self._board.get_vias() if hasattr(self._board, "get_vias") else self._board.get_items()
        for v in vias:
            vid = v.get("id") or v.get("uuid") if isinstance(v, dict) else str(getattr(v, "id", ""))
            if vid in wanted:
                matches.append(v)
        self._board.clear_selection()
        if matches:
            self._board.add_to_selection(matches)
        return len(matches)

    def delete_vias_by_uuid(self, uuids: list[str], commit_label: str = "Remove Stitching Vias") -> int:
        """Delete vias atomically via IPC inside a single undo commit."""
        if not self.is_connected or not uuids:
            return 0
        wanted = set(uuids)
        vias = self._board.get_vias() if hasattr(self._board, "get_vias") else self._board.get_items()
        targets = []
        for v in vias:
            vid = v.get("id") or v.get("uuid") if isinstance(v, dict) else str(getattr(v, "id", ""))
            if vid in wanted:
                targets.append(v)
        if not targets:
            return 0
        with self.atomic_commit(commit_label):
            res = self._board.remove_items(targets)
            return int(res) if isinstance(res, int) else len(targets)

    # ------------------------------------------------------------------
    # Tagged PCB_GROUP Preview Overlays on User.Comments
    # ------------------------------------------------------------------
    def _build_overlay_items(self, markers: list[OverlayMarker]) -> list[Any]:
        if self._is_mock:
            return [
                {
                    "type": "graphic_overlay",
                    "group": OVERLAY_GROUP_NAME,
                    "kind": m.kind,
                    "layer": m.layer,
                    "x1_mm": m.x1_mm,
                    "y1_mm": m.y1_mm,
                    "x2_mm": m.x2_mm,
                    "y2_mm": m.y2_mm,
                    "radius_mm": m.radius_mm,
                    "stroke_mm": m.stroke_mm,
                    "text": m.text,
                    "tag": m.tag,
                }
                for m in markers
            ]
        # Real kipy graphic construction (KiCad 9/10 IPC protobuf types)
        from kipy.board_types import BoardCircle, BoardRectangle, BoardSegment, BoardText  # type: ignore
        from kipy.geometry import Vector2  # type: ignore
        from kipy.proto.board.board_types_pb2 import BoardLayer  # type: ignore

        layer_map = {
            "User.Comments": BoardLayer.BL_Cmts_User,
            "User.Eco1": BoardLayer.BL_Eco1_User,
            "User.Eco2": BoardLayer.BL_Eco2_User,
        }
        out: list[Any] = []
        for m in markers:
            lid = layer_map.get(m.layer, BoardLayer.BL_Cmts_User)
            if m.kind == "circle":
                shp = BoardCircle()
                shp.layer = lid
                shp.center = Vector2.from_xy_mm(m.x1_mm, m.y1_mm)
                shp.radius_point = Vector2.from_xy_mm(m.x1_mm + m.radius_mm, m.y1_mm)
                out.append(shp)
            elif m.kind == "rect":
                shp = BoardRectangle()
                shp.layer = lid
                shp.top_left = Vector2.from_xy_mm(m.x1_mm, m.y1_mm)
                shp.bottom_right = Vector2.from_xy_mm(m.x2_mm, m.y2_mm)
                out.append(shp)
            elif m.kind == "text":
                txt = BoardText()
                txt.layer = lid
                txt.value = m.text
                txt.position = Vector2.from_xy_mm(m.x1_mm, m.y1_mm)
                out.append(txt)
            else:
                seg = BoardSegment()
                seg.layer = lid
                seg.start = Vector2.from_xy_mm(m.x1_mm, m.y1_mm)
                seg.end = Vector2.from_xy_mm(m.x2_mm, m.y2_mm)
                out.append(seg)
        return out

    def render_preview_overlays(
        self,
        markers: list[OverlayMarker],
        *,
        group_name: str = OVERLAY_GROUP_NAME,
        replace_existing: bool = True,
    ) -> dict[str, Any]:
        """Render temporary preview markers on `User.Comments` inside one tagged `PCB_GROUP`."""
        if not self.is_connected:
            return {"ok": False, "mode": self._info.mode, "marker_count": 0}
        if replace_existing:
            self.clear_overlays(group_name=group_name)
        if not markers:
            return {"ok": True, "group": group_name, "marker_count": 0}

        built = self._build_overlay_items(markers)
        with self.atomic_commit(f"Render {group_name} Preview"):
            created = self._board.create_items(built)
            if self._is_mock:
                grp = {
                    "type": "group",
                    "name": group_name,
                    "member_ids": [c["id"] for c in created],
                }
                self._board.create_items([grp])
            else:
                try:
                    from kipy.board_types import Group  # type: ignore

                    grp = Group()
                    grp.name = group_name
                    for it in created:
                        if hasattr(grp, "add_item"):
                            grp.add_item(it)
                    self._board.create_items([grp])
                except Exception:
                    pass
        return {"ok": True, "group": group_name, "marker_count": len(created)}

    def clear_overlays(self, group_name: str = OVERLAY_GROUP_NAME) -> dict[str, Any]:
        """Remove all temporary markers belonging to `group_name` in one atomic commit."""
        if not self.is_connected:
            return {"ok": False, "removed": 0}
        removed = 0
        with self.atomic_commit(f"Clear {group_name} Markers"):
            if self._is_mock:
                target_groups = [g for g in self._board.get_groups() if g.get("name") == group_name]
                member_ids: set[str] = set()
                for g in target_groups:
                    member_ids.update(g.get("member_ids") or [])
                to_del = [
                    it for it in self._board.get_items()
                    if it["id"] in member_ids or it.get("group") == group_name
                ]
                removed += self._board.remove_items(to_del)
                removed += self._board.remove_items(target_groups)
            else:
                target_groups = [
                    g for g in self._board.get_groups()
                    if getattr(g, "name", "") == group_name
                ]
                for g in target_groups:
                    members = list(g.items) if hasattr(g, "items") else []
                    if members:
                        self._board.remove_items(members)
                        removed += len(members)
                    self._board.remove_items([g])
                    removed += 1
        return {"ok": True, "group": group_name, "removed": removed}
