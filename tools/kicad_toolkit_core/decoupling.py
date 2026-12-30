"""Smart Decoupling Fanout & Plane Auto-Detection.

Upgrades `add_decoupling_fanout_and_planes` with:
1. Pre-flight copper layer & zone auto-detection — automatically disables PWR plane
   fanout on 2-layer boards or boards with no dedicated PWR plane.
2. Pre-flight already-connected pad skip — skips any pad that already has a track/arc
   leading to a same-net via, a via-in-pad, or a nearby same-net via inside an
   overlapping copper zone.
3. Dry-run preview returning color-coded per-pad status (`will_fanout` / `skipped` /
   `blocked`) for Plugin 1's live PCB canvas preview.
"""

from __future__ import annotations

import math
from collections import deque
from pathlib import Path
from typing import Any

from tools.kicad_pcb_author_mcp.intent import validate_corridors
from tools.kicad_pcb_author_mcp.pcbnew_ops import apply_board_ops, extract_rich_board

from ._net_helpers import is_gnd_net as _is_gnd_net, ref_prefix as _ref_prefix, segment_hits_box as _segment_hits_box

from .via_stitch import (
    _point_in_pad,
    _point_to_arc_dist,
    _point_to_segment_dist,
    _track_connects_to_via,
    _via_spanned_layers,
    point_in_polygon,
)


def _point_in_zone(px: float, py: float, zone: dict[str, Any]) -> bool:
    ol = zone.get("outline_mm")
    if ol and len(ol) >= 3:
        return point_in_polygon(px, py, ol)
    bb = zone.get("bbox_mm")
    if bb and len(bb) == 4:
        return bb[0] <= px <= bb[2] and bb[1] <= py <= bb[3]
    return False


def _track_touches_pad(tr: dict[str, Any], pad: dict[str, Any], pad_layer: str) -> bool:
    if (tr.get("layer") or "") != pad_layer:
        return False
    pnet = (pad.get("net") or "").strip()
    tnet = (tr.get("net") or "").strip()
    if pnet and tnet and pnet != tnet:
        return False
    px, py = float(pad["x"]), float(pad["y"])
    pr = 0.5 * max(float(pad.get("w", 0.5)), float(pad.get("h", 0.5)))
    tw = 0.5 * float(tr.get("width_mm", 0.2))
    thresh = pr + tw + 0.05
    if tr.get("is_arc") and "mid_x" in tr and "mid_y" in tr:
        d = _point_to_arc_dist(
            px, py,
            float(tr["x1"]), float(tr["y1"]),
            float(tr["mid_x"]), float(tr["mid_y"]),
            float(tr["x2"]), float(tr["y2"]),
        )
    else:
        d = _point_to_segment_dist(
            px, py,
            float(tr["x1"]), float(tr["y1"]),
            float(tr["x2"]), float(tr["y2"]),
        )
    return d <= thresh


def _tracks_touch(a: dict[str, Any], b: dict[str, Any], tol: float = 0.04) -> bool:
    if a.get("layer") != b.get("layer"):
        return False
    if (a.get("net") or "") != (b.get("net") or ""):
        return False
    rad = 0.5 * float(a.get("width_mm", 0.2)) + 0.5 * float(b.get("width_mm", 0.2)) + tol
    pts_a = [(float(a["x1"]), float(a["y1"])), (float(a["x2"]), float(a["y2"]))]
    for px, py in pts_a:
        if _point_to_segment_dist(px, py, float(b["x1"]), float(b["y1"]), float(b["x2"]), float(b["y2"])) <= rad:
            return True
    pts_b = [(float(b["x1"]), float(b["y1"])), (float(b["x2"]), float(b["y2"]))]
    for px, py in pts_b:
        if _point_to_segment_dist(px, py, float(a["x1"]), float(a["y1"]), float(a["x2"]), float(a["y2"])) <= rad:
            return True
    return False


def _detect_board_planes(
    rich: dict[str, Any],
    *,
    plane_nets: list[str] | None,
    add_gnd_plane_layer: str | None,
    add_pwr_plane_layer: str | None,
    pwr_plane_net: str | None,
    auto_detect_planes: bool,
) -> dict[str, Any]:
    """Auto-detect board layer count and copper planes to avoid illegal/unwanted PWR fanouts."""
    cu_count = int(rich.get("copper_layer_count") or 2)
    cu_layers = list(rich.get("copper_layers") or (["F.Cu", "B.Cu"] if cu_count <= 2 else ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]))
    zones = list(rich.get("zones") or [])

    gnd_zone_layers = sorted(
        {
            l
            for z in zones
            if _is_gnd_net(z.get("net", ""))
            for l in (z.get("layers") or ([z["layer"]] if z.get("layer") else []))
        }
    )
    pwr_zones = [
        z for z in zones
        if z.get("net") and not _is_gnd_net(z.get("net", ""))
    ]
    pwr_zone_layers = sorted(
        {
            l
            for z in pwr_zones
            for l in (z.get("layers") or ([z["layer"]] if z.get("layer") else []))
        }
    )
    pwr_zone_nets = sorted({z["net"] for z in pwr_zones if z.get("net")})

    eff_gnd_layer = add_gnd_plane_layer
    eff_pwr_layer = add_pwr_plane_layer
    eff_pwr_net = pwr_plane_net
    notes: list[str] = []

    if auto_detect_planes:
        # 1. Layer availability check (2-layer boards cannot use In1.Cu / In2.Cu)
        if cu_count <= 2:
            if eff_gnd_layer and eff_gnd_layer not in cu_layers:
                eff_gnd_layer = "B.Cu" if "B.Cu" in cu_layers else None
            if eff_pwr_layer and eff_pwr_layer not in cu_layers:
                eff_pwr_layer = None
                eff_pwr_net = None
                notes.append("No PWR plane detected (2-layer board) — GND fanout only")
            elif not pwr_zone_layers and eff_pwr_layer is not None:
                # On a 2L board, do not auto-pour a PWR plane on F.Cu/B.Cu unless a PWR zone exists
                eff_pwr_layer = None
                eff_pwr_net = None
                notes.append("No PWR plane detected (2-layer board) — GND fanout only")
        else:
            # 4+ layer board
            if eff_gnd_layer and eff_gnd_layer not in cu_layers:
                eff_gnd_layer = cu_layers[1] if len(cu_layers) > 2 else None
            if eff_pwr_layer and eff_pwr_layer not in cu_layers:
                eff_pwr_layer = None
                eff_pwr_net = None
                notes.append("No PWR plane detected — GND fanout only")
            elif eff_pwr_layer is not None:
                # Check if target PWR layer is already occupied by a GND zone (e.g., 4L Sig-GND-GND-Sig stackup)
                zones_on_pwr_layer = [
                    z for z in zones
                    if eff_pwr_layer in (z.get("layers") or ([z["layer"]] if z.get("layer") else []))
                ]
                if zones_on_pwr_layer and all(_is_gnd_net(z.get("net", "")) for z in zones_on_pwr_layer):
                    eff_pwr_layer = None
                    eff_pwr_net = None
                    notes.append(
                        f"Layer {add_pwr_plane_layer} is already poured as GND — no PWR plane detected (GND fanout only)"
                    )

    # Determine target nets to fan out
    if plane_nets is not None:
        target_nets = {n.upper() for n in plane_nets if n}
        if not eff_pwr_net and not pwr_zone_nets and cu_count <= 2 and auto_detect_planes:
            # Keep only GND nets when no PWR plane exists on 2L unless caller explicitly opted out of auto_detect
            gnd_only = {n for n in target_nets if _is_gnd_net(n) or n == "GND"}
            if gnd_only:
                target_nets = gnd_only
    else:
        target_nets = {"GND"}
        if eff_pwr_net:
            target_nets.add(eff_pwr_net.upper())
        elif pwr_zone_nets:
            for pn in pwr_zone_nets:
                target_nets.add(pn.upper())

    if eff_pwr_net and eff_pwr_layer:
        target_nets.add(eff_pwr_net.upper())

    has_pwr_plane = bool((eff_pwr_layer and eff_pwr_net) or pwr_zone_layers)
    has_gnd_plane = bool(eff_gnd_layer or gnd_zone_layers)
    if not has_pwr_plane and not notes:
        notes.append("No PWR plane detected — GND fanout only")

    return {
        "copper_layer_count": cu_count,
        "copper_layers": cu_layers,
        "existing_gnd_zone_layers": gnd_zone_layers,
        "existing_pwr_zone_layers": pwr_zone_layers,
        "existing_pwr_zone_nets": pwr_zone_nets,
        "has_gnd_plane": has_gnd_plane,
        "has_pwr_plane": has_pwr_plane,
        "effective_gnd_layer": eff_gnd_layer,
        "effective_pwr_layer": eff_pwr_layer,
        "effective_pwr_net": eff_pwr_net,
        "target_plane_nets": sorted(target_nets),
        "note": "; ".join(notes) if notes else f"{cu_count}L board — GND ({eff_gnd_layer or ','.join(gnd_zone_layers)}) + PWR ({eff_pwr_layer or ','.join(pwr_zone_layers)})",
    }


def _check_pad_already_connected(
    pad: dict[str, Any],
    fp_layer: str,
    vias: list[dict[str, Any]],
    tracks: list[dict[str, Any]],
    zones: list[dict[str, Any]],
    copper_layers: list[str],
    nearby_via_radius_mm: float = 2.5,
) -> tuple[bool, str | None]:
    """Check whether `pad` is already connected to a same-net via via track/arc or copper zone.

    Returns `(is_connected, reason)`.
    """
    pnet = (pad.get("net") or "").strip()
    if not pnet:
        return False, None
    px, py = float(pad["x"]), float(pad["y"])

    same_net_vias = [v for v in vias if (v.get("net") or "").strip() == pnet]
    if not same_net_vias:
        return False, None

    # 1. Via-in-pad check
    for v in same_net_vias:
        if _point_in_pad(float(v["x"]), float(v["y"]), pad, margin_mm=0.12):
            return True, "via_in_pad"

    # 2. Track/arc chain from pad to a same-net via
    same_net_tracks = [
        tr for tr in tracks
        if (tr.get("layer") or "") == fp_layer and (tr.get("net") or "").strip() == pnet
    ]
    if same_net_tracks:
        # Seed BFS with tracks touching this pad
        seed_indices = [
            i for i, tr in enumerate(same_net_tracks)
            if _track_touches_pad(tr, pad, fp_layer)
        ]
        if seed_indices:
            visited = set(seed_indices)
            queue = deque(seed_indices)
            while queue:
                idx = queue.popleft()
                tr = same_net_tracks[idx]
                for v in same_net_vias:
                    spanned = _via_spanned_layers(v, copper_layers)
                    if _track_connects_to_via(tr, v, spanned):
                        return True, "already_routed_to_via"
                for j, other in enumerate(same_net_tracks):
                    if j not in visited and _tracks_touch(tr, other):
                        visited.add(j)
                        queue.append(j)

    # 3. Overlapping same-net copper zone on pad layer containing both pad and a nearby same-net via
    matching_zones = [
        z for z in zones
        if (z.get("net") or "").strip() == pnet
        and fp_layer in (z.get("layers") or ([z["layer"]] if z.get("layer") else []))
    ]
    for z in matching_zones:
        if not _point_in_zone(px, py, z):
            continue
        for v in same_net_vias:
            vx, vy = float(v["x"]), float(v["y"])
            if math.hypot(vx - px, vy - py) <= nearby_via_radius_mm and _point_in_zone(vx, vy, z):
                return True, "zone_connected_via"

    return False, None


def plan_decoupling_fanout_from_rich(
    rich: dict[str, Any],
    *,
    cap_refs: list[str] | None = None,
    include_resistors: bool = True,
    plane_nets: list[str] | None = None,
    stub_length_mm: float = 0.72,
    stub_width_mm: float = 0.30,
    via_size_mm: float = 0.55,
    via_drill_mm: float = 0.30,
    add_gnd_plane_layer: str | None = "In1.Cu",
    add_pwr_plane_layer: str | None = "In2.Cu",
    pwr_plane_net: str | None = "+3V3",
    add_perimeter_stitching_mm: float | None = None,
    corridors: list[list[float]] | None = None,
    include_plane_probes: bool = False,
    auto_detect_planes: bool = True,
    skip_already_connected: bool = True,
    nearby_via_radius_mm: float = 2.5,
) -> dict[str, Any]:
    """Compute a complete pre-flight decoupling fanout plan from a rich board snapshot."""
    plane_info = _detect_board_planes(
        rich,
        plane_nets=plane_nets,
        add_gnd_plane_layer=add_gnd_plane_layer,
        add_pwr_plane_layer=add_pwr_plane_layer,
        pwr_plane_net=pwr_plane_net,
        auto_detect_planes=auto_detect_planes,
    )
    target_plane_nets = set(plane_info["target_plane_nets"])
    copper_layers = plane_info["copper_layers"]

    reserved = validate_corridors(corridors)
    footprints = sorted(rich.get("footprints", []), key=lambda fp: fp["ref"])
    existing_vias = list(rich.get("vias", []))
    existing_tracks = list(rich.get("tracks", []))
    existing_zones_list = list(rich.get("zones", []))

    def _matches_plane_net(net_name: str) -> bool:
        if not net_name:
            return False
        if _is_gnd_net(net_name) and "GND" in target_plane_nets:
            return True
        leaf = net_name.rsplit("/", 1)[-1].upper()
        return leaf in target_plane_nets or net_name.upper() in target_plane_nets

    # Obstacle list (pads + existing vias) for clearance-maximizing via selection
    obstacles: list[tuple[float, float, float, str]] = []
    for fp in footprints:
        for p in fp.get("pads", []):
            r = 0.5 * max(p["w"], p["h"])
            obstacles.append((p["x"], p["y"], r, p.get("net", "")))
    for v in existing_vias:
        obstacles.append((v["x"], v["y"], 0.5 * v["size_mm"], v.get("net", "")))

    cap_filter = set(cap_refs) if cap_refs else None
    allowed_prefixes = ("C", "R") if include_resistors else ("C",)
    tracks_to_add: list[dict[str, Any]] = []
    vias_to_add: list[dict[str, Any]] = []
    fanned_parts: list[dict[str, Any]] = []
    skipped_pads: list[str] = []
    skipped_already_connected: list[dict[str, Any]] = []
    pad_candidates: list[dict[str, Any]] = []

    board_bb = rich.get("board_bbox_mm")
    via_r = 0.5 * via_size_mm
    min_clr = 0.20

    def _clearance_margin(vx: float, vy: float, net_name: str, self_pad_xy: tuple[float, float]) -> float:
        for l, t, r, b in reserved:
            if l - via_r <= vx <= r + via_r and t - via_r <= vy <= b + via_r:
                return -1.0
        if board_bb:
            edge_m = min(
                (vx - via_r) - (board_bb[0] + 0.40),
                (vy - via_r) - (board_bb[1] + 0.40),
                (board_bb[2] - 0.40) - (vx + via_r),
                (board_bb[3] - 0.40) - (vy + via_r),
            )
            if edge_m < 0.0:
                return edge_m
        best_m = 999.0
        for ox, oy, orad, onet in obstacles:
            if onet == net_name and abs(ox - self_pad_xy[0]) < 1e-3 and abs(oy - self_pad_xy[1]) < 1e-3:
                continue
            d = math.hypot(vx - ox, vy - oy)
            req = via_r + orad + (0.08 if onet == net_name else min_clr)
            m = d - req
            if m < 0.0:
                return m
            if m < best_m:
                best_m = m
        return best_m

    def _try_drop_via(pad: dict[str, Any], other_pad: dict[str, Any], fp_layer: str) -> list[float] | None:
        pad_xy = (pad["x"], pad["y"])
        ux = pad["x"] - other_pad["x"]
        uy = pad["y"] - other_pad["y"]
        base_ang = math.atan2(uy, ux) if math.hypot(ux, uy) > 1e-6 else 0.0
        cand_offsets = [0.0, 90.0, -90.0, 45.0, -45.0, 30.0, -30.0, 60.0, -60.0, 120.0, -120.0, 135.0, -135.0]
        pad_half = 0.5 * max(pad["w"], pad["h"])
        min_step = max(stub_length_mm, pad_half + via_r + 0.22)

        for dist_mul in (1.0, 1.30, 1.65):
            step = min_step * dist_mul
            best_choice: tuple[float, float, float] | None = None
            for off_deg in cand_offsets:
                ang = base_ang + math.radians(off_deg)
                vx = round(pad["x"] + math.cos(ang) * step, 4)
                vy = round(pad["y"] + math.sin(ang) * step, 4)
                if any(_segment_hits_box(*pad_xy, vx, vy, rect, stub_width_mm / 2) for rect in reserved):
                    continue
                margin = _clearance_margin(vx, vy, pad["net"], pad_xy)
                if margin >= 0.0:
                    ortho_bonus = 0.18 if abs(off_deg) in (0.0, 90.0) else (0.08 if abs(off_deg) == 45.0 else 0.0)
                    body_pen = -0.15 if abs(off_deg) > 100.0 else 0.0
                    score = min(margin, 1.0) + ortho_bonus + body_pen
                    if best_choice is None or score > best_choice[0]:
                        best_choice = (score, vx, vy)
            if best_choice is not None:
                _, vx, vy = best_choice
                tracks_to_add.append(
                    {
                        "x1": pad["x"],
                        "y1": pad["y"],
                        "x2": vx,
                        "y2": vy,
                        "width_mm": stub_width_mm,
                        "layer": fp_layer,
                        "net": pad["net"],
                        "locked": True,
                    }
                )
                vias_to_add.append(
                    {
                        "x": vx,
                        "y": vy,
                        "size_mm": via_size_mm,
                        "drill_mm": via_drill_mm,
                        "net": pad["net"],
                        "locked": True,
                    }
                )
                obstacles.append((vx, vy, via_r, pad["net"]))
                return [vx, vy]
        return None

    vias_by_net: dict[str, int] = {}
    for fp in footprints:
        ref = fp["ref"]
        if cap_filter is not None and ref not in cap_filter:
            continue
        if include_plane_probes and _ref_prefix(ref) == "TP":
            pads = fp.get("pads", [])
            if len(pads) != 1 or not pads[0].get("is_smd") or not _matches_plane_net(pads[0].get("net", "")):
                continue
            pad = pads[0]
            net = pad.get("net") or ""
            if skip_already_connected:
                already, reason = _check_pad_already_connected(
                    pad, fp["layer"], existing_vias, existing_tracks, existing_zones_list, copper_layers, nearby_via_radius_mm
                )
                if already:
                    rec = {"ref": ref, "pad": pad["num"], "net": net, "reason": reason, "status": "skipped", "pad_xy": [pad["x"], pad["y"]]}
                    skipped_already_connected.append(rec)
                    pad_candidates.append(rec)
                    continue
            landing = _try_drop_via(pad, pad, fp["layer"])
            if landing is None:
                skipped_pads.append(f"{ref}.{pad['num']}({net})")
                pad_candidates.append({"ref": ref, "pad": pad["num"], "net": net, "reason": "blocked", "status": "blocked", "pad_xy": [pad["x"], pad["y"]]})
            else:
                vias_by_net[net] = vias_by_net.get(net, 0) + 1
                fanned_parts.append({"ref": ref, "vias": {net: landing}})
                pad_candidates.append({"ref": ref, "pad": pad["num"], "net": net, "reason": "fanout", "status": "will_fanout", "pad_xy": [pad["x"], pad["y"]], "via_xy": landing})
            continue

        if _ref_prefix(ref) not in allowed_prefixes:
            continue
        pads = fp.get("pads", [])
        if len(pads) != 2:
            continue
        p0, p1 = pads[0], pads[1]
        part_vias: dict[str, list[float]] = {}
        for pad, opp in ((p0, p1), (p1, p0)):
            net = pad.get("net") or ""
            if not _matches_plane_net(net):
                continue
            # Pre-flight skip check for already-routed or zone-connected pads
            if skip_already_connected:
                already, reason = _check_pad_already_connected(
                    pad, fp["layer"], existing_vias, existing_tracks, existing_zones_list, copper_layers, nearby_via_radius_mm
                )
                if already:
                    rec = {
                        "ref": ref,
                        "pad": pad["num"],
                        "net": net,
                        "status": "skipped",
                        "reason": reason,
                        "pad_xy": [pad["x"], pad["y"]],
                    }
                    skipped_already_connected.append(rec)
                    pad_candidates.append(rec)
                    continue

            vxy = _try_drop_via(pad, opp, fp["layer"])
            if vxy is not None:
                part_vias[net] = vxy
                vias_by_net[net] = vias_by_net.get(net, 0) + 1
                pad_candidates.append(
                    {
                        "ref": ref,
                        "pad": pad["num"],
                        "net": net,
                        "status": "will_fanout",
                        "reason": "new_stub_and_via",
                        "pad_xy": [pad["x"], pad["y"]],
                        "via_xy": vxy,
                    }
                )
            else:
                skipped_pads.append(f"{ref}.{pad['num']}({net})")
                pad_candidates.append(
                    {
                        "ref": ref,
                        "pad": pad["num"],
                        "net": net,
                        "status": "blocked",
                        "reason": "no_clear_slot",
                        "pad_xy": [pad["x"], pad["y"]],
                    }
                )
        if part_vias:
            fanned_parts.append({"ref": ref, "vias": part_vias})

    # Avoid duplicating existing zones on the same (layer, net)
    existing_zone_keys: set[tuple[str, str]] = set()
    for z in existing_zones_list:
        for zl in (z.get("layers") or ([z["layer"]] if z.get("layer") else [])):
            existing_zone_keys.add((zl, z.get("net", "")))

    zones_to_add: list[dict[str, Any]] = []
    eff_gnd = plane_info["effective_gnd_layer"]
    eff_pwr = plane_info["effective_pwr_layer"]
    eff_pwr_net = plane_info["effective_pwr_net"]

    if eff_gnd and (eff_gnd, "GND") not in existing_zone_keys:
        zones_to_add.append(
            {"layer": eff_gnd, "net": "GND", "name": "SOLID_GND", "priority": 0, "edge_inset_mm": 0.35}
        )
    if eff_pwr and eff_pwr_net and (eff_pwr, eff_pwr_net) not in existing_zone_keys:
        zones_to_add.append(
            {"layer": eff_pwr, "net": eff_pwr_net, "name": f"PWR_{eff_pwr_net}", "priority": 0, "edge_inset_mm": 0.40}
        )

    # Optional perimeter GND stitching vias
    stitch_count = 0
    if add_perimeter_stitching_mm and add_perimeter_stitching_mm >= 1.5 and board_bb:
        pitch = float(add_perimeter_stitching_mm)
        inset = 1.2
        x0, y0, x1, y1 = board_bb[0] + inset, board_bb[1] + inset, board_bb[2] - inset, board_bb[3] - inset
        pts: list[tuple[float, float]] = []
        n_x = max(2, int((x1 - x0) / pitch))
        n_y = max(2, int((y1 - y0) / pitch))
        for i in range(n_x + 1):
            px = x0 + (x1 - x0) * i / n_x
            pts.append((px, y0))
            pts.append((px, y1))
        for j in range(1, n_y):
            py = y0 + (y1 - y0) * j / n_y
            pts.append((x0, py))
            pts.append((x1, py))
        for px, py in pts:
            if _clearance_margin(px, py, "GND", (-9999.0, -9999.0)) >= 0.0:
                vias_to_add.append(
                    {"x": round(px, 3), "y": round(py, 3), "size_mm": via_size_mm, "drill_mm": via_drill_mm, "net": "GND", "locked": True}
                )
                obstacles.append((px, py, via_r, "GND"))
                stitch_count += 1

    return {
        "ok": True,
        "plane_detection": plane_info,
        "tracks_to_add": tracks_to_add,
        "vias_to_add": vias_to_add,
        "zones_to_add": zones_to_add,
        "fanned_parts": fanned_parts,
        "vias_by_net": vias_by_net,
        "skipped_caps": skipped_pads,
        "skipped_already_connected": skipped_already_connected,
        "pad_candidates": pad_candidates,
        "perimeter_stitch_vias": stitch_count,
    }


def add_decoupling_fanout_and_planes(
    pcb_path: str | Path,
    *,
    output_pcb: str | Path | None = None,
    cap_refs: list[str] | None = None,
    include_resistors: bool = True,
    plane_nets: list[str] | None = None,
    stub_length_mm: float = 0.72,
    stub_width_mm: float = 0.30,
    via_size_mm: float = 0.55,
    via_drill_mm: float = 0.30,
    add_gnd_plane_layer: str | None = "In1.Cu",
    add_pwr_plane_layer: str | None = "In2.Cu",
    pwr_plane_net: str | None = "+3V3",
    add_perimeter_stitching_mm: float | None = None,
    corridors: list[list[float]] | None = None,
    fill_zones: bool = True,
    include_plane_probes: bool = False,
    auto_detect_planes: bool = True,
    skip_already_connected: bool = True,
    nearby_via_radius_mm: float = 2.5,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Smart decoupling fanout & planes with automatic plane detection and already-routed pad skip."""
    rich = extract_rich_board(pcb_path, include_tracks=True)
    plan = plan_decoupling_fanout_from_rich(
        rich,
        cap_refs=cap_refs,
        include_resistors=include_resistors,
        plane_nets=plane_nets,
        stub_length_mm=stub_length_mm,
        stub_width_mm=stub_width_mm,
        via_size_mm=via_size_mm,
        via_drill_mm=via_drill_mm,
        add_gnd_plane_layer=add_gnd_plane_layer,
        add_pwr_plane_layer=add_pwr_plane_layer,
        pwr_plane_net=pwr_plane_net,
        add_perimeter_stitching_mm=add_perimeter_stitching_mm,
        corridors=corridors,
        include_plane_probes=include_plane_probes,
        auto_detect_planes=auto_detect_planes,
        skip_already_connected=skip_already_connected,
        nearby_via_radius_mm=nearby_via_radius_mm,
    )

    out_pcb_str: str | None = None
    if not dry_run:
        res = apply_board_ops(
            pcb_path,
            {
                "tracks": plan["tracks_to_add"],
                "vias": plan["vias_to_add"],
                "zones": plan["zones_to_add"],
                "fill_zones": fill_zones,
            },
            output_pcb=output_pcb,
            force=force,
        )
        out_pcb_str = res["output_pcb"]

    fanned_parts = plan["fanned_parts"]
    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "output_pcb": out_pcb_str,
        "fanout_complete": not plan["skipped_caps"],
        "plane_detection": plan["plane_detection"],
        "fanned_decoupling_caps": sum(p["ref"].startswith("C") for p in fanned_parts),
        "fanned_parts": len(fanned_parts),
        "vias_by_net": plan["vias_by_net"],
        "skipped_caps": plan["skipped_caps"],
        "skipped_already_connected": plan["skipped_already_connected"],
        "skipped_already_connected_count": len(plan["skipped_already_connected"]),
        "pad_candidates": plan["pad_candidates"],
        "added_tracks": len(plan["tracks_to_add"]),
        "added_vias": len(plan["vias_to_add"]),
        "perimeter_stitch_vias": plan["perimeter_stitch_vias"],
        "added_zones": len(plan["zones_to_add"]),
        "details": fanned_parts[:20],
    }
