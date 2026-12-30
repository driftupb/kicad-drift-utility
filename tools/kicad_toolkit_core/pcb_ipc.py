"""KiCad 9/10 IPC API (`kicad-python` / `kipy`) live client & Canvas Overlay Manager.

Provides TRUE live in-memory PCB operations against the active open KiCad board:
- Auto-detects the active open board & project path via KiCad IPC (no manual file picker needed).
- Extracts live footprints, pads, tracks, arcs, vias, copper layers, and zones directly from IPC.
- Fixes protobuf `KIID` UUID extraction (`item.id.value`) for exact selection & deletion matching.
- Two-way selection correlation (`get_selected_via_uuids`, `select_vias_by_uuid`, `get_selected_refs`, `select_refs`).
- Atomic single-undo commits (`begin_commit` / `push_commit` / `drop_commit`) for:
  * Live Via Stitch deletion (`delete_vias_by_uuid`)
  * Live Decoupling Fanout (`apply_fanout_live`: tracks, vias, zones + `refill_zones`)
  * Live Silkscreen RefDes & Leader Arrows (`apply_silkscreen_live`)
  * Live Netclass updates (`apply_netclasses_live`)
  * Tagged `PCB_GROUP` (`_toolkit_overlay`) preview markers on `User.Comments` with one-click cleanup.
- Full `MockIpcBoard` support for deterministic headless unit tests.
"""

from __future__ import annotations

import os
import uuid as _uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

OVERLAY_GROUP_NAME = "_toolkit_overlay"
DEFAULT_OVERLAY_LAYER = "User.Comments"
NM_TO_MM = 1e-6
MM_TO_NM = 1_000_000


def _mm(nm: int | float) -> float:
    return round(float(nm) * NM_TO_MM, 4)


def _nm(mm: float) -> int:
    return int(round(float(mm) * MM_TO_NM))


def extract_item_uuid(item: Any) -> str:
    """Extract plain UUID string from a `kipy` protobuf `KIID`, wrapper item, dict, or string."""
    if item is None:
        return ""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        raw = item.get("id") or item.get("uuid") or ""
        return extract_item_uuid(raw)
    # Protobuf KIID has `.value`
    if hasattr(item, "id"):
        return extract_item_uuid(item.id)
    if hasattr(item, "value") and isinstance(getattr(item, "value"), str):
        return item.value.strip()
    return str(item).strip()


def _extract_net_name(net_obj: Any) -> str:
    if net_obj is None:
        return ""
    if isinstance(net_obj, str):
        return net_obj
    return str(getattr(net_obj, "name", "") or "")


def _extract_fp_ref(fp: Any) -> str:
    if isinstance(fp, dict):
        return str(fp.get("ref", ""))
    rf = getattr(fp, "reference_field", None)
    if rf is not None:
        txt = getattr(rf, "text", None)
        if txt is not None and hasattr(txt, "value"):
            return str(txt.value)
        if hasattr(rf, "value"):
            return str(rf.value)
    return ""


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
    """In-memory mock of `kipy.board.Board` supporting live read/write & two-way selection tests."""

    def __init__(
        self,
        name: str = "mock_board.kicad_pcb",
        items: list[dict[str, Any]] | None = None,
        *,
        project_path: str = "",
        copper_layers: list[str] | None = None,
        board_bbox_mm: list[float] | None = None,
    ) -> None:
        self.name = name
        self.project_path = project_path
        self.copper_layers = list(copper_layers or ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
        self.board_bbox_mm = list(board_bbox_mm or [0.0, 0.0, 60.0, 40.0])
        self.items: dict[str, dict[str, Any]] = {}
        for it in items or []:
            uid = it.get("id") or it.get("uuid") or str(_uuid.uuid4())
            rec = dict(it)
            rec["id"] = uid
            self.items[uid] = rec
        self.groups: dict[str, dict[str, Any]] = {}
        self.selection: list[str] = []
        self.commits: list[dict[str, Any]] = []
        self.zones_refilled: int = 0
        self.netclasses: list[dict[str, Any]] = []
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

    def get_tracks(self) -> list[dict[str, Any]]:
        return [it for it in self.items.values() if it.get("type") in ("track", "arc")]

    def get_zones(self) -> list[dict[str, Any]]:
        return [it for it in self.items.values() if it.get("type") == "zone"]

    def get_groups(self) -> list[dict[str, Any]]:
        return list(self.groups.values())

    def get_selection(self, types: Any = None) -> list[dict[str, Any]]:
        return [self.items[uid] for uid in self.selection if uid in self.items]

    def clear_selection(self) -> None:
        self.selection.clear()

    def add_to_selection(self, items: list[Any]) -> None:
        for it in items:
            uid = extract_item_uuid(it)
            if uid and uid not in self.selection:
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

    def update_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        updated: list[dict[str, Any]] = []
        for it in items:
            uid = extract_item_uuid(it)
            if uid in self.items and isinstance(it, dict):
                self.items[uid].update(it)
                updated.append(self.items[uid])
        return updated

    def remove_items(self, items: list[Any]) -> int:
        removed = 0
        for it in items:
            uid = extract_item_uuid(it)
            if uid in self.items:
                del self.items[uid]
                removed += 1
            if uid in self.groups:
                del self.groups[uid]
                removed += 1
            if uid in self.selection:
                self.selection.remove(uid)
        return removed

    def refill_zones(self, **_kw: Any) -> None:
        self.zones_refilled += 1


@dataclass
class IpcConnectionInfo:
    connected: bool
    mode: str  # "ipc" | "mock" | "offline"
    kicad_version: str = ""
    board_name: str = ""
    board_path: str = ""
    project_path: str = ""
    socket_path: str = ""
    error: str = ""


def detect_open_kicad_project(socket_path: str | None = None) -> dict[str, str]:
    """Auto-detect active KiCad project directory, root `.kicad_sch`, and `.kicad_pcb` via IPC."""
    result = {"project_dir": "", "project_name": "", "sch_path": "", "pcb_path": ""}
    try:
        import kipy  # type: ignore

        kwargs = {"socket_path": socket_path} if socket_path else {}
        kc = kipy.KiCad(**kwargs)
        # Try board first (always available when PCB Editor is open)
        try:
            board = kc.get_board()
            proj = board.get_project()
            pdir = str(getattr(proj, "path", "") or "")
            pname = str(getattr(proj, "name", "") or "")
            bname = str(getattr(board, "name", "") or "")
            if pdir:
                result["project_dir"] = pdir
                result["project_name"] = pname or Path(bname).stem
                if bname:
                    cand_pcb = Path(pdir) / bname
                    if cand_pcb.is_file():
                        result["pcb_path"] = str(cand_pcb)
        except Exception:
            pass

        # Fallback: inspect GetOpenDocuments across document types
        if not result["project_dir"]:
            try:
                from kipy.proto.common.types.base_types_pb2 import DocumentType  # type: ignore

                for dt_name in ("DOCTYPE_SCHEMATIC", "DOCTYPE_PCB", "DOCTYPE_PROJECT"):
                    dt = getattr(DocumentType, dt_name, None)
                    if dt is None:
                        continue
                    try:
                        docs = kc.get_open_documents(dt)
                    except Exception:
                        continue
                    for doc in docs:
                        proj = getattr(doc, "project", None)
                        pdir = str(getattr(proj, "path", "") or "") if proj else ""
                        pname = str(getattr(proj, "name", "") or "") if proj else ""
                        if pdir:
                            result["project_dir"] = pdir
                            result["project_name"] = pname
                            bfile = str(getattr(doc, "board_filename", "") or "")
                            if bfile and (Path(pdir) / bfile).is_file():
                                result["pcb_path"] = str(Path(pdir) / bfile)
                            break
                    if result["project_dir"]:
                        break
            except Exception:
                pass
    except Exception:
        pass

    # Fallback to KiCad recent project in kicad_common.json if IPC couldn't query project dir
    if not result["project_dir"]:
        try:
            import json as _json

            for kver in ("10.0", "9.0"):
                cfg = Path(os.environ.get("APPDATA", "")) / "kicad" / kver / "kicad_common.json"
                if cfg.is_file():
                    data = _json.loads(cfg.read_text(encoding="utf-8"))
                    hist = data.get("session", {}).get("pinned_projects") or []
                    if not hist:
                        hist = data.get("system", {}).get("file_history") or []
                    for entry in hist:
                        p = Path(str(entry))
                        if p.is_file() and p.suffix == ".kicad_pro":
                            result["project_dir"] = str(p.parent)
                            result["project_name"] = p.stem
                            break
                    if result["project_dir"]:
                        break
        except Exception:
            pass

    if result["project_dir"]:
        pdir_p = Path(result["project_dir"])
        stem = result["project_name"]
        if stem and not result["sch_path"]:
            cand = pdir_p / f"{stem}.kicad_sch"
            if cand.is_file():
                result["sch_path"] = str(cand)
        if not result["sch_path"]:
            pro_files = list(pdir_p.glob("*.kicad_pro"))
            if pro_files:
                cand = pro_files[0].with_suffix(".kicad_sch")
                if cand.is_file():
                    result["sch_path"] = str(cand)
        if stem and not result["pcb_path"]:
            cand_p = pdir_p / f"{stem}.kicad_pcb"
            if cand_p.is_file():
                result["pcb_path"] = str(cand_p)

    return result


class PcbIpcClient:
    """High-level KiCad 9/10 IPC API bridge with full live read/write, selection sync, and overlay groups."""

    def __init__(self, board_override: Any | None = None, socket_path: str | None = None) -> None:
        self._socket_path = socket_path or os.environ.get("KICAD_API_SOCKET") or ""
        self._kicad: Any = None
        self._board: Any = board_override
        self._is_mock = board_override is not None
        mock_bpath = ""
        mock_pdir = ""
        if board_override is not None:
            mock_pdir = str(getattr(board_override, "project_path", "") or "")
            if mock_pdir:
                mock_bpath = str(Path(mock_pdir) / getattr(board_override, "name", "mock.kicad_pcb"))
        self._info = IpcConnectionInfo(
            connected=board_override is not None,
            mode="mock" if board_override is not None else "offline",
            kicad_version="10.0-mock" if board_override is not None else "",
            board_name=getattr(board_override, "name", "") if board_override is not None else "",
            board_path=mock_bpath,
            project_path=mock_pdir,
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
        """Connect to the active running KiCad 9/10 PCB Editor over IPC."""
        if self._is_mock and self._board is not None:
            return self._info
        sock = socket_path or self._socket_path or os.environ.get("KICAD_API_SOCKET") or ""
        try:
            import kipy  # type: ignore

            kwargs: dict[str, Any] = {"timeout_ms": 5000}
            if sock:
                kwargs["socket_path"] = sock
            client = kipy.KiCad(**kwargs)
            ver = str(client.get_version())
            board = client.get_board()
            bname = str(getattr(board, "name", "") or "")
            pdir = ""
            try:
                proj = board.get_project()
                pdir = str(getattr(proj, "path", "") or "")
            except Exception:
                pass
            if not pdir:
                try:
                    pdir = str(getattr(getattr(board, "document", None), "project", None).path or "")
                except Exception:
                    pass
            bpath = str(Path(pdir) / bname) if (pdir and bname) else bname

            self._kicad = client
            self._board = board
            self._info = IpcConnectionInfo(
                connected=True,
                mode="ipc",
                kicad_version=ver,
                board_name=bname,
                board_path=bpath,
                project_path=pdir,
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
                error=f"KiCad PCB IPC unavailable ({exc}) — open a board in PCB Editor with KiCad API enabled.",
            )
        return self._info

    @contextmanager
    def atomic_commit(self, description: str = "KiCad Toolkit Action") -> Iterator[Any]:
        """Wrap live board edits in a single atomic KiCad undo/redo commit (`Ctrl+Z`)."""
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

    # ------------------------------------------------------------------
    # Live Board Snapshot Extraction (Direct from Active KiCad PCB via IPC)
    # ------------------------------------------------------------------
    def extract_live_rich_board(self) -> dict[str, Any]:
        """Extract footprints, pads, tracks/arcs, vias, copper layers, and zones LIVE over IPC."""
        if not self.is_connected:
            raise RuntimeError("Not connected to a live KiCad PCB via IPC.")

        if self._is_mock:
            return self._extract_mock_rich_board()

        board = self._board
        from kipy.board_types import ArcTrack  # type: ignore

        layer_cache: dict[int, str] = {}

        def _lname(lid: int) -> str:
            if lid not in layer_cache:
                try:
                    layer_cache[lid] = str(board.get_layer_name(lid))
                except Exception:
                    layer_cache[lid] = str(lid)
            return layer_cache[lid]

        # Enabled copper layers
        cu_count = int(board.get_copper_layer_count())
        copper_layers: list[str] = []
        try:
            for lid in board.get_enabled_layers():
                nm = _lname(lid)
                if nm.endswith(".Cu"):
                    copper_layers.append(nm)
        except Exception:
            pass
        if not copper_layers:
            copper_layers = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, max(1, cu_count - 1))] + ["B.Cu"]

        # Board outline bbox from shapes on Edge.Cuts
        board_bbox: list[float] | None = None
        try:
            edge_pts_x: list[float] = []
            edge_pts_y: list[float] = []
            for shp in board.get_shapes():
                if _lname(shp.layer) != "Edge.Cuts":
                    continue
                bb = shp.bounding_box()
                if bb is not None:
                    edge_pts_x.extend([_mm(bb.pos.x), _mm(bb.pos.x + bb.size.x)])
                    edge_pts_y.extend([_mm(bb.pos.y), _mm(bb.pos.y + bb.size.y)])
            if edge_pts_x and edge_pts_y:
                board_bbox = [min(edge_pts_x), min(edge_pts_y), max(edge_pts_x), max(edge_pts_y)]
        except Exception:
            pass

        # Footprints & pads (world coordinates directly from kipy!)
        footprints_out: list[dict[str, Any]] = []
        for fp in board.get_footprints():
            ref = _extract_fp_ref(fp)
            val_f = getattr(fp, "value_field", None)
            val = str(val_f.text.value) if (val_f and getattr(val_f, "text", None)) else ""
            mpn = ""
            try:
                for tf in getattr(fp, "texts_and_fields", []):
                    fname = str(getattr(tf, "name", "") or "")
                    if fname.upper() in ("MPN", "MFR_PN", "MANUFACTURER_PART_NUMBER", "PARTNUMBER"):
                        mpn = str(getattr(getattr(tf, "text", None), "value", "") or "").strip()
                        if mpn:
                            break
            except Exception:
                pass
            fp_pos = fp.position
            fx, fy = _mm(fp_pos.x), _mm(fp_pos.y)
            fp_layer = _lname(fp.layer)
            fp_rot = round(float(fp.orientation.degrees), 2) if hasattr(fp, "orientation") else 0.0
            fp_id = ""
            try:
                fp_id = str(fp.definition.id.name)
            except Exception:
                pass

            pads_out: list[dict[str, Any]] = []
            defn = getattr(fp, "definition", None)
            raw_pads = list(getattr(defn, "pads", [])) if defn is not None else []
            for p in raw_pads:
                ppos = p.position
                px, py = _mm(ppos.x), _mm(ppos.y)
                pw, ph = 0.6, 0.6
                try:
                    cu_ls = p.padstack.copper_layers
                    if cu_ls:
                        pw = _mm(cu_ls[0].size.x)
                        ph = _mm(cu_ls[0].size.y)
                except Exception:
                    pass
                ptype_str = str(getattr(p, "pad_type", ""))
                is_smd = "SMD" in ptype_str or getattr(p, "pad_type", None) == 2
                is_pth = "PTH" in ptype_str or getattr(p, "pad_type", None) == 1
                pads_out.append(
                    {
                        "num": str(getattr(p, "number", "") or ""),
                        "pad_uuid": extract_item_uuid(p),
                        "net": _extract_net_name(getattr(p, "net", None)),
                        "x": px,
                        "y": py,
                        "w": pw,
                        "h": ph,
                        "is_smd": bool(is_smd),
                        "is_pth": bool(is_pth),
                        "layer": fp_layer,
                    }
                )

            footprints_out.append(
                {
                    "uuid": extract_item_uuid(fp),
                    "ref": ref,
                    "value": val,
                    "mpn": mpn,
                    "fp_id": fp_id,
                    "layer": fp_layer,
                    "x": fx,
                    "y": fy,
                    "rot_deg": fp_rot,
                    "locked": bool(getattr(fp, "locked", False)),
                    "pads": pads_out,
                }
            )

        # Vias
        vias_out: list[dict[str, Any]] = []
        for v in board.get_vias():
            vpos = v.position
            try:
                sz = _mm(v.diameter)
            except Exception:
                sz = 0.6
            try:
                dr = _mm(v.drill_diameter)
            except Exception:
                dr = 0.3
            top_l = copper_layers[0]
            bot_l = copper_layers[-1]
            try:
                vlayers = [_lname(cl.layer) for cl in v.padstack.copper_layers]
                if vlayers:
                    top_l, bot_l = vlayers[0], vlayers[-1]
            except Exception:
                pass
            vias_out.append(
                {
                    "uuid": extract_item_uuid(v),
                    "net": _extract_net_name(v.net),
                    "x": _mm(vpos.x),
                    "y": _mm(vpos.y),
                    "size_mm": sz,
                    "drill_mm": dr,
                    "top_layer": top_l,
                    "bottom_layer": bot_l,
                    "locked": bool(v.locked),
                }
            )

        # Tracks & Arcs
        tracks_out: list[dict[str, Any]] = []
        for tr in board.get_tracks():
            is_arc = isinstance(tr, ArcTrack) or hasattr(tr, "mid")
            td: dict[str, Any] = {
                "uuid": extract_item_uuid(tr),
                "net": _extract_net_name(tr.net),
                "layer": _lname(tr.layer),
                "width_mm": _mm(tr.width),
                "x1": _mm(tr.start.x),
                "y1": _mm(tr.start.y),
                "x2": _mm(tr.end.x),
                "y2": _mm(tr.end.y),
                "is_arc": bool(is_arc),
                "locked": bool(tr.locked),
            }
            if is_arc and hasattr(tr, "mid"):
                td["mid_x"] = _mm(tr.mid.x)
                td["mid_y"] = _mm(tr.mid.y)
            tracks_out.append(td)

        # Copper Zones
        zones_out: list[dict[str, Any]] = []
        for z in board.get_zones():
            if hasattr(z, "is_rule_area") and z.is_rule_area():
                continue
            zlayers = [_lname(l) for l in getattr(z, "layers", [])]
            outline_pts: list[list[float]] = []
            try:
                ol = z.outline
                if ol is not None and hasattr(ol, "outline") and hasattr(ol.outline, "nodes"):
                    for nd in ol.outline.nodes:
                        pt = getattr(nd, "point", nd)
                        outline_pts.append([_mm(pt.x), _mm(pt.y)])
            except Exception:
                pass
            zbb = None
            try:
                bb = z.bounding_box()
                if bb is not None:
                    zbb = [_mm(bb.pos.x), _mm(bb.pos.y), _mm(bb.pos.x + bb.size.x), _mm(bb.pos.y + bb.size.y)]
            except Exception:
                pass
            if not zbb and outline_pts:
                xs = [p[0] for p in outline_pts]
                ys = [p[1] for p in outline_pts]
                zbb = [min(xs), min(ys), max(xs), max(ys)]
            zones_out.append(
                {
                    "uuid": extract_item_uuid(z),
                    "name": str(getattr(z, "name", "") or ""),
                    "net": _extract_net_name(getattr(z, "net", None)),
                    "layer": zlayers[0] if zlayers else "",
                    "layers": zlayers,
                    "bbox_mm": zbb,
                    "outline_mm": outline_pts,
                    "is_filled": bool(getattr(z, "filled", False)),
                }
            )

        return {
            "source": "ipc_live",
            "board_bbox_mm": board_bbox,
            "copper_layer_count": cu_count,
            "copper_layers": copper_layers,
            "zones": zones_out,
            "footprints": footprints_out,
            "vias": vias_out,
            "tracks": tracks_out,
            "track_count": len(tracks_out),
        }

    def _extract_mock_rich_board(self) -> dict[str, Any]:
        b = self._board
        fps = []
        for fp in b.get_footprints():
            fps.append(
                {
                    "uuid": fp["id"],
                    "ref": fp.get("ref", ""),
                    "value": fp.get("value", ""),
                    "mpn": fp.get("mpn", ""),
                    "fp_id": fp.get("fp_id", "C_0603"),
                    "layer": fp.get("layer", "F.Cu"),
                    "x": float(fp.get("x", 0.0)),
                    "y": float(fp.get("y", 0.0)),
                    "rot_deg": float(fp.get("rot_deg", 0.0)),
                    "locked": bool(fp.get("locked", False)),
                    "pads": list(fp.get("pads", [])),
                }
            )
        vias = []
        for v in b.get_vias():
            vias.append(
                {
                    "uuid": v["id"],
                    "net": v.get("net", ""),
                    "x": float(v.get("x", 0.0)),
                    "y": float(v.get("y", 0.0)),
                    "size_mm": float(v.get("size_mm", 0.6)),
                    "drill_mm": float(v.get("drill_mm", 0.3)),
                    "top_layer": v.get("top_layer", b.copper_layers[0]),
                    "bottom_layer": v.get("bottom_layer", b.copper_layers[-1]),
                    "locked": bool(v.get("locked", False)),
                }
            )
        tracks = []
        for t in b.get_tracks():
            tracks.append(
                {
                    "uuid": t["id"],
                    "net": t.get("net", ""),
                    "layer": t.get("layer", "F.Cu"),
                    "width_mm": float(t.get("width_mm", 0.25)),
                    "x1": float(t.get("x1", 0.0)),
                    "y1": float(t.get("y1", 0.0)),
                    "x2": float(t.get("x2", 0.0)),
                    "y2": float(t.get("y2", 0.0)),
                    "is_arc": bool(t.get("is_arc", False)),
                    "locked": bool(t.get("locked", False)),
                }
            )
        zones = []
        for z in b.get_zones():
            zones.append(
                {
                    "uuid": z["id"],
                    "name": z.get("name", ""),
                    "net": z.get("net", ""),
                    "layer": z.get("layer", "In1.Cu"),
                    "layers": list(z.get("layers", [z.get("layer", "In1.Cu")])),
                    "bbox_mm": z.get("bbox_mm"),
                    "outline_mm": z.get("outline_mm", []),
                    "is_filled": bool(z.get("is_filled", True)),
                }
            )
        return {
            "source": "ipc_mock",
            "board_bbox_mm": b.board_bbox_mm,
            "copper_layer_count": len(b.copper_layers),
            "copper_layers": list(b.copper_layers),
            "zones": zones,
            "footprints": fps,
            "vias": vias,
            "tracks": tracks,
            "track_count": len(tracks),
        }

    # ------------------------------------------------------------------
    # Two-Way Selection Sync (PCB Canvas <-> Plugin Tables)
    # ------------------------------------------------------------------
    def get_selected_via_uuids(self) -> set[str]:
        """Return UUID strings of all vias currently selected on the KiCad PCB canvas."""
        if not self.is_connected:
            return set()
        if self._is_mock:
            return {it["id"] for it in self._board.get_selection() if it.get("type") == "via"}
        try:
            from kipy.proto.common.types.enums_pb2 import KiCadObjectType  # type: ignore

            sel = self._board.get_selection(types=[KiCadObjectType.KOT_PCB_VIA])
        except Exception:
            sel = self._board.get_selection()
        out: set[str] = set()
        for it in sel:
            if type(it).__name__ == "Via" or (isinstance(it, dict) and it.get("type") == "via"):
                uid = extract_item_uuid(it)
                if uid:
                    out.add(uid)
        return out

    def get_selected_refs(self) -> set[str]:
        """Return reference designators of footprints currently selected on the KiCad PCB canvas."""
        if not self.is_connected:
            return set()
        sel = self._board.get_selection()
        refs: set[str] = set()
        for it in sel:
            ref = _extract_fp_ref(it)
            if ref:
                refs.add(ref)
        return refs

    def select_refs(self, refs: list[str]) -> int:
        """Select footprints by reference designator live on the PCB canvas."""
        if not self.is_connected:
            return 0
        self._board.clear_selection()
        if not refs:
            return 0
        wanted = set(refs)
        matches = [fp for fp in self._board.get_footprints() if _extract_fp_ref(fp) in wanted]
        if matches:
            self._board.add_to_selection(matches)
        return len(matches)

    def select_vias_by_uuid(self, uuids: list[str]) -> int:
        """Select vias by UUID string live on the PCB canvas (handles protobuf `KIID.value`)."""
        if not self.is_connected:
            return 0
        self._board.clear_selection()
        if not uuids:
            return 0
        wanted = {str(u).strip() for u in uuids if u}
        vias = self._board.get_vias() if hasattr(self._board, "get_vias") else self._board.get_items()
        matches = [v for v in vias if extract_item_uuid(v) in wanted]
        if matches:
            self._board.add_to_selection(matches)
        return len(matches)

    # ------------------------------------------------------------------
    # Live Atomic Board Edits (Single Ctrl+Z Undo!)
    # ------------------------------------------------------------------
    def delete_vias_by_uuid(
        self,
        uuids: list[str],
        *,
        commit_label: str = "Remove Stitching Vias",
        refill_zones: bool = False,
    ) -> int:
        """Delete vias atomically on the active open board inside a single `Ctrl+Z` commit."""
        if not self.is_connected or not uuids:
            return 0
        wanted = {str(u).strip() for u in uuids if u}
        vias = self._board.get_vias() if hasattr(self._board, "get_vias") else self._board.get_items()
        targets = [v for v in vias if extract_item_uuid(v) in wanted]
        if not targets:
            return 0
        with self.atomic_commit(commit_label):
            res = self._board.remove_items(targets)
        if refill_zones and hasattr(self._board, "refill_zones"):
            self._board.refill_zones(block=True)
        return int(res) if isinstance(res, int) else len(targets)

    def apply_fanout_live(
        self,
        tracks: list[dict[str, Any]],
        vias: list[dict[str, Any]],
        zones: list[dict[str, Any]] | None = None,
        *,
        fill_zones: bool = True,
        commit_label: str = "Smart Decoupling Fanout",
    ) -> dict[str, Any]:
        """Create fanout stubs, vias, and optional planes LIVE on the active PCB in 1 undo step."""
        if not self.is_connected:
            return {"ok": False, "error": "Not connected to live KiCad PCB."}
        zones = zones or []
        if self._is_mock:
            items: list[dict[str, Any]] = []
            for t in tracks:
                items.append({"type": "track", **t})
            for v in vias:
                items.append({"type": "via", **v})
            for z in zones:
                items.append({"type": "zone", **z})
            with self.atomic_commit(commit_label):
                self._board.create_items(items)
            if fill_zones:
                self._board.refill_zones()
            return {"ok": True, "added_tracks": len(tracks), "added_vias": len(vias), "added_zones": len(zones)}

        from kipy.board_types import Track, Via, Zone  # type: ignore
        from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode, Vector2  # type: ignore
        from kipy.proto.board.board_types_pb2 import ViaType  # type: ignore

        board = self._board
        nets_by_name = {n.name: n for n in board.get_nets()}
        to_create: list[Any] = []

        for tspec in tracks:
            tr = Track()
            tr.start = Vector2.from_xy_mm(float(tspec["x1"]), float(tspec["y1"]))
            tr.end = Vector2.from_xy_mm(float(tspec["x2"]), float(tspec["y2"]))
            tr.width = _nm(float(tspec.get("width_mm", 0.30)))
            tr.layer = board.get_layer_by_name(str(tspec.get("layer", "F.Cu")))
            nobj = nets_by_name.get(str(tspec.get("net", "")))
            if nobj is not None:
                tr.net = nobj
            tr.locked = bool(tspec.get("locked", True))
            to_create.append(tr)

        for vspec in vias:
            v = Via()
            v.position = Vector2.from_xy_mm(float(vspec["x"]), float(vspec["y"]))
            v.type = ViaType.VT_THROUGH
            v.diameter = _nm(float(vspec.get("size_mm", 0.55)))
            v.drill_diameter = _nm(float(vspec.get("drill_mm", 0.30)))
            nobj = nets_by_name.get(str(vspec.get("net", "")))
            if nobj is not None:
                v.net = nobj
            v.locked = bool(vspec.get("locked", True))
            to_create.append(v)

        for zspec in zones:
            pts = zspec.get("polygon_mm")
            if not pts:
                rich_bb = self.extract_live_rich_board().get("board_bbox_mm")
                if rich_bb:
                    ins = float(zspec.get("edge_inset_mm", 0.35))
                    pts = [
                        [rich_bb[0] + ins, rich_bb[1] + ins],
                        [rich_bb[2] - ins, rich_bb[1] + ins],
                        [rich_bb[2] - ins, rich_bb[3] - ins],
                        [rich_bb[0] + ins, rich_bb[3] - ins],
                    ]
            if not pts or len(pts) < 3:
                continue
            z = Zone()
            z.name = str(zspec.get("name", ""))
            z.layers = [board.get_layer_by_name(str(zspec["layer"]))]
            nobj = nets_by_name.get(str(zspec.get("net", "")))
            if nobj is not None:
                z.net = nobj
            z.clearance = _nm(float(zspec.get("clearance_mm", 0.20)))
            z.min_thickness = _nm(float(zspec.get("min_thickness_mm", 0.20)))
            z.priority = int(zspec.get("priority", 0))
            pl = PolyLine()
            pl.closed = True
            for px, py in pts:
                pl.append(PolyLineNode.from_xy_mm(float(px), float(py)))
            pwh = PolygonWithHoles()
            pwh.outline = pl
            z.outline = pwh
            to_create.append(z)

        with self.atomic_commit(commit_label):
            if to_create:
                board.create_items(to_create)
        if fill_zones and hasattr(board, "refill_zones"):
            board.refill_zones(block=True)
        return {"ok": True, "added_tracks": len(tracks), "added_vias": len(vias), "added_zones": len(zones)}

    def apply_silkscreen_live(
        self,
        refdes_updates: list[dict[str, Any]],
        silk_lines: list[dict[str, Any]],
        *,
        commit_label: str = "Place Silkscreen RefDes & Arrows",
    ) -> dict[str, Any]:
        """Update footprint RefDes positions & add silkscreen leader arrows LIVE in 1 undo step."""
        if not self.is_connected:
            return {"ok": False, "error": "Not connected to live KiCad PCB."}
        if self._is_mock:
            with self.atomic_commit(commit_label):
                by_ref = {fp.get("ref"): fp for fp in self._board.get_footprints()}
                to_upd = []
                for r in refdes_updates:
                    fp = by_ref.get(r.get("ref"))
                    if fp:
                        fp["ref_xy"] = [r.get("x"), r.get("y")]
                        to_upd.append(fp)
                self._board.update_items(to_upd)
                self._board.create_items([{"type": "silk_line", **ln} for ln in silk_lines])
            return {"ok": True, "updated_refdes": len(refdes_updates), "added_arrows": len(silk_lines)}

        from kipy.board_types import BoardSegment  # type: ignore
        from kipy.geometry import Angle, Vector2  # type: ignore

        board = self._board
        by_ref = {_extract_fp_ref(fp): fp for fp in board.get_footprints()}
        to_update: list[Any] = []
        for rspec in refdes_updates:
            fp = by_ref.get(str(rspec.get("ref", "")))
            if fp is None:
                continue
            rf = fp.reference_field
            if "x" in rspec and "y" in rspec:
                rf.text.position = Vector2.from_xy_mm(float(rspec["x"]), float(rspec["y"]))
            if "angle_deg" in rspec and rspec["angle_deg"] is not None:
                rf.text.attributes.angle = Angle.from_degrees(float(rspec["angle_deg"]))
            if rspec.get("annotation_layer"):
                rf.layer = board.get_layer_by_name(str(rspec["annotation_layer"]))
            if "visible" in rspec and rspec["visible"] is not None:
                rf.visible = bool(rspec["visible"])
            to_update.append(fp)

        segs: list[Any] = []
        for lspec in silk_lines:
            seg = BoardSegment()
            seg.layer = board.get_layer_by_name(str(lspec.get("layer", "F.SilkS")))
            seg.start = Vector2.from_xy_mm(float(lspec["x1"]), float(lspec["y1"]))
            seg.end = Vector2.from_xy_mm(float(lspec["x2"]), float(lspec["y2"]))
            if hasattr(seg, "attributes") and hasattr(seg.attributes, "stroke"):
                seg.attributes.stroke.width = _nm(float(lspec.get("width_mm", 0.12)))
            segs.append(seg)

        with self.atomic_commit(commit_label):
            if to_update:
                board.update_items(to_update)
            if segs:
                board.create_items(segs)
        return {"ok": True, "updated_refdes": len(to_update), "added_arrows": len(segs)}

    def apply_netclasses_live(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        """Push netclass track width / diff gap / clearance LIVE to the active KiCad project."""
        if not self.is_connected:
            return {"ok": False, "error": "Not connected to live KiCad PCB."}
        if self._is_mock:
            self._board.netclasses = list(rows)
            return {"ok": True, "updated_netclasses": len(rows)}

        from kipy.project_types import NetClass  # type: ignore

        proj = self._board.get_project()
        existing = {nc.name: nc for nc in proj.get_net_classes()}
        ncs: list[Any] = []
        for row in rows:
            name = str(row.get("name", "")).strip()
            if not name:
                continue
            nc = existing.get(name) or NetClass(name=name)
            if row.get("track_width_mm"):
                nc.track_width = _nm(float(row["track_width_mm"]))
            if row.get("clearance_mm"):
                nc.clearance = _nm(float(row["clearance_mm"]))
            if row.get("diff_gap_mm") and float(row["diff_gap_mm"]) > 0:
                nc.diff_pair_gap = _nm(float(row["diff_gap_mm"]))
                if row.get("track_width_mm"):
                    nc.diff_pair_track_width = _nm(float(row["track_width_mm"]))
            ncs.append(nc)
        if ncs:
            proj.set_net_classes(ncs)
        return {"ok": True, "updated_netclasses": len(ncs)}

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
        from kipy.board_types import BoardCircle, BoardRectangle, BoardSegment, BoardText  # type: ignore
        from kipy.geometry import Vector2  # type: ignore

        out: list[Any] = []
        for m in markers:
            lid = self._board.get_layer_by_name(m.layer)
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
                    if hasattr(grp, "items"):
                        grp.items = list(created)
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
