"""Via Stitch Undoer — detect and safely remove pure zone-to-zone stitching vias.

Exposed both interactively in Plugin 1 (Fab & Layout Assistant) and headlessly
as the `kicad_pcb_author.remove_stitching_vias` MCP tool.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from tools.kicad_pcb_author_mcp.pcbnew_ops import apply_board_ops, extract_rich_board
from ._net_helpers import is_gnd_net as _is_gnd_net, ref_prefix as _ref_prefix


def _point_to_segment_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx = x2 - x1
    dy = y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _point_to_arc_dist(
    px: float,
    py: float,
    x1: float,
    y1: float,
    mx: float,
    my: float,
    x2: float,
    y2: float,
) -> float:
    """Compute distance from `(px, py)` to a circular arc defined by `(start, mid, end)`."""
    d_ends = min(
        math.hypot(px - x1, py - y1),
        math.hypot(px - mx, py - my),
        math.hypot(px - x2, py - y2),
    )
    # Solve circumcenter of (x1, y1), (mx, my), (x2, y2)
    denom = 2.0 * (x1 * (my - y2) + mx * (y2 - y1) + x2 * (y1 - my))
    if abs(denom) < 1e-9:
        # Collinear fallback -> straight segment
        return _point_to_segment_dist(px, py, x1, y1, x2, y2)
    ux = (
        (x1 * x1 + y1 * y1) * (my - y2)
        + (mx * mx + my * my) * (y2 - y1)
        + (x2 * x2 + y2 * y2) * (y1 - my)
    ) / denom
    uy = (
        (x1 * x1 + y1 * y1) * (x2 - mx)
        + (mx * mx + my * my) * (x1 - x2)
        + (x2 * x2 + y2 * y2) * (mx - x1)
    ) / denom
    r = math.hypot(x1 - ux, y1 - uy)
    if r <= 1e-6:
        return d_ends

    def _ang(ax: float, ay: float) -> float:
        return math.atan2(ay - uy, ax - ux) % (2.0 * math.pi)

    a1 = _ang(x1, y1)
    am = _ang(mx, my)
    a2 = _ang(x2, y2)
    ap = _ang(px, py)

    # Check whether `ap` lies on the same CCW sweep from a1 -> a2 that contains am
    def _ccw_between(start: float, mid: float, end: float) -> bool:
        span = (end - start) % (2.0 * math.pi)
        rel = (mid - start) % (2.0 * math.pi)
        return rel <= span + 1e-6

    if _ccw_between(a1, am, a2):
        on_arc = _ccw_between(a1, ap, a2)
    else:
        on_arc = _ccw_between(a2, ap, a1)

    if on_arc:
        return min(d_ends, abs(math.hypot(px - ux, py - uy) - r))
    return d_ends


def point_in_polygon(px: float, py: float, polygon: list[list[float]]) -> bool:
    """Ray-casting point-in-polygon check (inclusive of boundary)."""
    n = len(polygon)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i][0], polygon[i][1]
        xj, yj = polygon[j][0], polygon[j][1]
        if _point_to_segment_dist(px, py, xi, yi, xj, yj) <= 1e-4:
            return True
        if ((yi > py) != (yj > py)) and (
            px < (xj - xi) * (py - yi) / ((yj - yi) + 1e-18) + xi
        ):
            inside = not inside
        j = i
    return inside


def _point_in_pad(px: float, py: float, pad: dict[str, Any], margin_mm: float = 0.05) -> bool:
    """Return True if `(px, py)` falls inside footprint pad bounding rectangle."""
    hw = 0.5 * float(pad.get("w", 0.0)) + margin_mm
    hh = 0.5 * float(pad.get("h", 0.0)) + margin_mm
    return abs(px - float(pad["x"])) <= hw and abs(py - float(pad["y"])) <= hh


def _via_spanned_layers(via: dict[str, Any], copper_layers: list[str]) -> set[str]:
    if not copper_layers:
        return {"F.Cu", "B.Cu"}
    top_l = via.get("top_layer") or copper_layers[0]
    bot_l = via.get("bottom_layer") or copper_layers[-1]
    if top_l in copper_layers and bot_l in copper_layers:
        i0 = copper_layers.index(top_l)
        i1 = copper_layers.index(bot_l)
        lo, hi = min(i0, i1), max(i0, i1)
        return set(copper_layers[lo : hi + 1])
    return set(copper_layers)


def _track_connects_to_via(
    tr: dict[str, Any],
    via: dict[str, Any],
    spanned_layers: set[str],
    tol_mm: float = 0.03,
) -> bool:
    """Return True if copper track/arc `tr` electrically attaches to `via`."""
    t_layer = tr.get("layer", "")
    if t_layer and t_layer not in spanned_layers:
        return False
    v_net = (via.get("net") or "").strip()
    t_net = (tr.get("net") or "").strip()
    if v_net and t_net and v_net != t_net:
        return False

    vx, vy = float(via["x"]), float(via["y"])
    vr = 0.5 * float(via.get("size_mm", 0.6))
    tw = 0.5 * float(tr.get("width_mm", 0.2))
    thresh = vr + tw + tol_mm

    if tr.get("is_arc") and "mid_x" in tr and "mid_y" in tr:
        d = _point_to_arc_dist(
            vx,
            vy,
            float(tr["x1"]),
            float(tr["y1"]),
            float(tr["mid_x"]),
            float(tr["mid_y"]),
            float(tr["x2"]),
            float(tr["y2"]),
        )
    else:
        d = _point_to_segment_dist(
            vx,
            vy,
            float(tr["x1"]),
            float(tr["y1"]),
            float(tr["x2"]),
            float(tr["y2"]),
        )
    return d <= thresh


def _normalize_target_nets(target_nets: list[str] | str | None) -> set[str] | None:
    """Normalize target net specification; returns `None` for all-nets wildcard."""
    if target_nets is None:
        return {"GND"}
    if isinstance(target_nets, str):
        s = target_nets.strip()
        if not s or s == "*":
            return None
        return {n.strip().upper() for n in s.split(",") if n.strip()}
    cleaned = [str(n).strip() for n in target_nets if str(n).strip()]
    if not cleaned or "*" in cleaned:
        return None
    return {n.upper() for n in cleaned}


def _net_matches(net_name: str, target_set: set[str] | None) -> bool:
    if target_set is None:
        return True
    if not net_name:
        return False
    nu = net_name.upper()
    leaf = net_name.rsplit("/", 1)[-1].upper()
    if nu in target_set or leaf in target_set:
        return True
    if "GND" in target_set and _is_gnd_net(net_name):
        return True
    return False


def scan_stitching_vias_from_rich(
    rich: dict[str, Any],
    *,
    target_nets: list[str] | str | None = None,
    protect_locked: bool = True,
    protect_thermal_pad_vias: bool = True,
    protect_decoupling_radius_mm: float = 0.0,
    selected_via_uuids: list[str] | None = None,
    scope_bbox_mm: list[float] | None = None,
    scope_polygon_mm: list[list[float]] | None = None,
    exclude_via_uuids: list[str] | None = None,
) -> dict[str, Any]:
    """Classify vias from an already-extracted `rich` board snapshot (pure Python, fast)."""
    target_set = _normalize_target_nets(target_nets)
    copper_layers = rich.get("copper_layers") or ["F.Cu", "B.Cu"]
    vias = rich.get("vias") or []
    tracks = rich.get("tracks") or []
    footprints = rich.get("footprints") or []

    sel_set = set(selected_via_uuids) if selected_via_uuids else None
    excl_set = set(exclude_via_uuids) if exclude_via_uuids else set()

    # Pre-index footprint pads (all pads for thermal/pad-in-via check, cap pads for decoupling radius)
    all_pads: list[tuple[str, dict[str, Any]]] = []
    cap_pads: list[tuple[str, dict[str, Any]]] = []
    for fp in footprints:
        ref = fp.get("ref", "")
        is_cap = _ref_prefix(ref) == "C"
        for pad in fp.get("pads", []):
            all_pads.append((ref, pad))
            if is_cap:
                cap_pads.append((ref, pad))

    # Pre-index tracks by net (and empty-net tracks) for fast connectivity check
    tracks_by_net: dict[str, list[dict[str, Any]]] = {}
    for tr in tracks:
        tracks_by_net.setdefault(tr.get("net") or "", []).append(tr)

    stitching_vias: list[dict[str, Any]] = []
    routed_vias: list[dict[str, Any]] = []
    protected_locked: list[dict[str, Any]] = []
    protected_thermal_pad: list[dict[str, Any]] = []
    protected_decoupling: list[dict[str, Any]] = []
    excluded_by_user: list[dict[str, Any]] = []
    skipped_net_or_scope = 0

    for idx, via in enumerate(vias):
        vnet = via.get("net") or ""
        if not _net_matches(vnet, target_set):
            skipped_net_or_scope += 1
            continue

        vu = via.get("uuid") or f"via_{idx}_{via['x']:.3f}_{via['y']:.3f}"
        vx, vy = float(via["x"]), float(via["y"])

        if sel_set is not None and vu not in sel_set:
            skipped_net_or_scope += 1
            continue
        if scope_bbox_mm is not None:
            x0, y0, x1, y1 = scope_bbox_mm
            if not (x0 <= vx <= x1 and y0 <= vy <= y1):
                skipped_net_or_scope += 1
                continue
        if scope_polygon_mm is not None and len(scope_polygon_mm) >= 3:
            if not point_in_polygon(vx, vy, scope_polygon_mm):
                skipped_net_or_scope += 1
                continue

        via_rec = {
            "uuid": vu,
            "net": vnet,
            "x": round(vx, 4),
            "y": round(vy, 4),
            "size_mm": via.get("size_mm", 0.6),
            "drill_mm": via.get("drill_mm", 0.3),
            "locked": bool(via.get("locked", False)),
            "top_layer": via.get("top_layer", "F.Cu"),
            "bottom_layer": via.get("bottom_layer", "B.Cu"),
        }

        # 1. Check track/arc attachment across spanned copper layers
        spanned = _via_spanned_layers(via, copper_layers)
        cand_tracks = tracks_by_net.get(vnet, [])
        if vnet:
            cand_tracks = cand_tracks + tracks_by_net.get("", [])
        connected_tracks = sum(
            1 for tr in cand_tracks if _track_connects_to_via(tr, via, spanned)
        )
        if connected_tracks > 0:
            via_rec["connected_track_count"] = connected_tracks
            via_rec["reason"] = "connected_to_track"
            routed_vias.append(via_rec)
            continue

        # 2. Safety guard: locked via
        if protect_locked and via_rec["locked"]:
            via_rec["reason"] = "locked"
            protected_locked.append(via_rec)
            continue

        # 3. Safety guard: thermal-pad / via-in-pad
        if protect_thermal_pad_vias:
            hit_pad_ref = None
            for pref, pad in all_pads:
                if _point_in_pad(vx, vy, pad, margin_mm=0.05):
                    hit_pad_ref = f"{pref}.{pad.get('num', '')}"
                    break
            if hit_pad_ref is not None:
                via_rec["reason"] = "thermal_or_in_pad"
                via_rec["pad_ref"] = hit_pad_ref
                protected_thermal_pad.append(via_rec)
                continue

        # 4. Optional safety guard: decoupling-adjacent exclusion radius
        if protect_decoupling_radius_mm and protect_decoupling_radius_mm > 0.0:
            near_cap = None
            min_d = float(protect_decoupling_radius_mm)
            for cref, pad in cap_pads:
                pnet = pad.get("net") or ""
                if vnet and pnet and pnet != vnet:
                    continue
                d = math.hypot(vx - float(pad["x"]), vy - float(pad["y"]))
                if d <= min_d:
                    near_cap = (cref, round(d, 3))
                    break
            if near_cap is not None:
                via_rec["reason"] = "decoupling_adjacent"
                via_rec["near_cap"] = near_cap[0]
                via_rec["distance_mm"] = near_cap[1]
                protected_decoupling.append(via_rec)
                continue

        # 5. User deselection exclusion
        if vu in excl_set:
            via_rec["reason"] = "user_excluded"
            excluded_by_user.append(via_rec)
            continue

        via_rec["reason"] = "pure_zone_stitching"
        stitching_vias.append(via_rec)

    net_label = ", ".join(sorted(target_set)) if target_set else "ALL"
    summary_parts = [f"{len(stitching_vias)} {net_label} stitching vias matched"]
    if protected_locked:
        summary_parts.append(f"{len(protected_locked)} locked protected")
    if protected_thermal_pad:
        summary_parts.append(f"{len(protected_thermal_pad)} thermal/in-pad protected")
    if protected_decoupling:
        summary_parts.append(f"{len(protected_decoupling)} decoupling-adjacent protected")
    if routed_vias:
        summary_parts.append(f"{len(routed_vias)} routed vias kept")

    return {
        "ok": True,
        "target_nets": sorted(target_set) if target_set else ["*"],
        "stitching_vias": stitching_vias,
        "stitching_via_count": len(stitching_vias),
        "routed_vias": routed_vias,
        "routed_via_count": len(routed_vias),
        "protected_locked": protected_locked,
        "protected_locked_count": len(protected_locked),
        "protected_thermal_pad": protected_thermal_pad,
        "protected_thermal_pad_count": len(protected_thermal_pad),
        "protected_decoupling": protected_decoupling,
        "protected_decoupling_count": len(protected_decoupling),
        "excluded_by_user_count": len(excluded_by_user),
        "skipped_other_count": skipped_net_or_scope,
        "summary_text": " | ".join(summary_parts),
    }


def remove_stitching_vias(
    pcb_path: str | Path,
    *,
    target_nets: list[str] | str | None = None,
    output_pcb: str | Path | None = None,
    dry_run: bool = True,
    protect_locked: bool = True,
    protect_thermal_pad_vias: bool = True,
    protect_decoupling_radius_mm: float = 0.0,
    selected_via_uuids: list[str] | None = None,
    scope_bbox_mm: list[float] | None = None,
    scope_polygon_mm: list[list[float]] | None = None,
    exclude_via_uuids: list[str] | None = None,
    refill_zones: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Detect and (when `dry_run=False`) remove pure zone-to-zone stitching vias.

    Args:
        pcb_path: Source `.kicad_pcb` file.
        target_nets: Target net name(s) (default `["GND"]`; pass `"*"` for all nets).
        output_pcb: Destination `.kicad_pcb` path when `dry_run=False` (stages in temp if omitted).
        dry_run: When True (default), returns exact preview classification without modifying disk.
        protect_locked: Skip locked vias (default True).
        protect_thermal_pad_vias: Skip vias whose center falls inside a footprint pad (default True).
        protect_decoupling_radius_mm: Optional radius (mm) around capacitor pads to protect vias.
        selected_via_uuids: Restrict scan to specific via UUIDs (selection scope).
        scope_bbox_mm: Optional `[xmin, ymin, xmax, ymax]` scope filter.
        scope_polygon_mm: Optional zone polygon scope filter.
        exclude_via_uuids: Specific stitching via UUIDs deselected by user to keep.
        refill_zones: Refill copper zones after removing vias (default False).
        force: Override KiCad `.lck` lock check when writing in-place.
    """
    rich = extract_rich_board(pcb_path, include_tracks=True)
    scan = scan_stitching_vias_from_rich(
        rich,
        target_nets=target_nets,
        protect_locked=protect_locked,
        protect_thermal_pad_vias=protect_thermal_pad_vias,
        protect_decoupling_radius_mm=protect_decoupling_radius_mm,
        selected_via_uuids=selected_via_uuids,
        scope_bbox_mm=scope_bbox_mm,
        scope_polygon_mm=scope_polygon_mm,
        exclude_via_uuids=exclude_via_uuids,
    )
    scan["dry_run"] = bool(dry_run)
    scan["source_pcb"] = str(Path(pcb_path).expanduser().resolve())
    scan["deleted_count"] = 0
    scan["output_pcb"] = None

    if dry_run or not scan["stitching_vias"]:
        return scan

    del_uuids = [v["uuid"] for v in scan["stitching_vias"] if v.get("uuid")]
    del_xy = [
        {"x": v["x"], "y": v["y"], "net": v["net"]}
        for v in scan["stitching_vias"]
    ]
    res = apply_board_ops(
        pcb_path,
        {
            "delete_via_uuids": del_uuids,
            "delete_vias_xy": del_xy,
            "fill_zones": refill_zones,
        },
        output_pcb=output_pcb,
        force=force,
    )
    scan["output_pcb"] = res["output_pcb"]
    scan["deleted_count"] = int(res["summary"].get("deleted_vias", 0))
    return scan
