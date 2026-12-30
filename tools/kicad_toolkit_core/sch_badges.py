"""Tagged Non-Electrical Schematic Badge Engine for KiCad 9/10 `.kicad_sch`.

Emits ONLY pure graphical non-electrical elements:
  - `(text_box ...)` with color-coded stroke/fill (`red`, `amber`, `teal`, `purple`)
  - Optional subtle `(rectangle ...)` / `(polyline ...)` highlight frame

Zero wires, junctions, pins, symbols, or labels are ever touched -> **Guaranteed Zero Netlist Drift**.
Every injected element UUID is tracked in `<project_dir>/.kicad_toolkit_overlays.json` for
deterministic Dismiss Single and Clear All operations.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.kicad_common.sexp import children, dump, parse, quoted, value

OVERLAY_STATE_FILENAME = ".kicad_toolkit_overlays.json"
BADGE_TAG_PREFIX = "[TK]"

# Color palettes: (border_rgba, fill_rgba, text_rgba)
BADGE_COLORS: dict[str, tuple[tuple[int, int, int, float], tuple[int, int, int, float], tuple[int, int, int, float]]] = {
    "red": ((210, 38, 48, 1.0), (255, 235, 238, 0.94), (150, 18, 28, 1.0)),
    "amber": ((217, 119, 6, 1.0), (255, 248, 225, 0.94), (146, 64, 14, 1.0)),
    "teal": ((13, 148, 136, 1.0), (224, 247, 244, 0.94), (17, 94, 89, 1.0)),
    "purple": ((124, 58, 237, 1.0), (243, 232, 255, 0.94), (91, 33, 182, 1.0)),
}


@dataclass
class SchematicBadgeSpec:
    """Specification for one non-electrical visual badge to inject into a `.kicad_sch`."""

    sheet_path: str | Path
    text: str
    color: str = "amber"  # "red" | "amber" | "teal" | "purple"
    category: str = "audit"  # "audit" | "telemetry" | "signal" | "diff" | "cubemx"
    severity: str = "warning"  # "error" | "warning" | "info"
    target_ref: str = ""
    target_pin: str = ""
    x_mm: float | None = None
    y_mm: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    include_frame: bool = True
    frame_bbox_mm: list[float] | None = None
    leader_target_xy: list[float] | None = None
    badge_id: str | None = None


def _state_file(project_dir: str | Path) -> Path:
    return Path(project_dir).expanduser().resolve() / OVERLAY_STATE_FILENAME


def _load_state(project_dir: str | Path) -> dict[str, Any]:
    sf = _state_file(project_dir)
    if sf.is_file():
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("badges"), list):
                return data
        except Exception:
            pass
    return {"version": 1, "badges": []}


def _save_state(project_dir: str | Path, state: dict[str, Any]) -> None:
    sf = _state_file(project_dir)
    if not state.get("badges"):
        try:
            sf.unlink(missing_ok=True)
        except OSError:
            pass
        return
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _find_symbol_positions(sch_ast: list[Any]) -> dict[str, tuple[float, float]]:
    """Map schematic symbol Reference -> `(x, y)` coordinates in mm."""
    pos: dict[str, tuple[float, float]] = {}
    for sym in children(sch_ast, "symbol"):
        ref = ""
        for prop in children(sym, "property"):
            if len(prop) >= 3 and value(prop[1]) == "Reference":
                ref = value(prop[2]).strip()
                break
        if not ref or ref.startswith("#"):
            continue
        at_nodes = children(sym, "at")
        if at_nodes and len(at_nodes[0]) >= 3:
            try:
                pos[ref] = (float(value(at_nodes[0][1])), float(value(at_nodes[0][2])))
            except ValueError:
                pass
    return pos


def _make_text_box_node(
    text: str,
    x_mm: float,
    y_mm: float,
    w_mm: float,
    h_mm: float,
    color_key: str,
    node_uuid: str,
) -> list[Any]:
    border, fill, txt_col = BADGE_COLORS.get(color_key, BADGE_COLORS["amber"])
    return [
        "text_box",
        quoted(text),
        ["exclude_from_sim", "no"],
        ["at", f"{x_mm:.4f}", f"{y_mm:.4f}", "0"],
        ["size", f"{w_mm:.4f}", f"{h_mm:.4f}"],
        ["margins", "0.8", "0.8", "0.8", "0.8"],
        [
            "stroke",
            ["width", "0.25"],
            ["type", "solid"],
            ["color", str(border[0]), str(border[1]), str(border[2]), f"{border[3]:.2f}"],
        ],
        [
            "fill",
            ["type", "color"],
            ["color", str(fill[0]), str(fill[1]), str(fill[2]), f"{fill[3]:.2f}"],
        ],
        [
            "effects",
            [
                "font",
                ["size", "1.27", "1.27"],
                ["color", str(txt_col[0]), str(txt_col[1]), str(txt_col[2]), f"{txt_col[3]:.2f}"],
            ],
            ["justify", "left", "top"],
        ],
        ["uuid", quoted(node_uuid)],
    ]


def _make_rect_node(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    color_key: str,
    node_uuid: str,
) -> list[Any]:
    border, _, _ = BADGE_COLORS.get(color_key, BADGE_COLORS["amber"])
    return [
        "rectangle",
        ["start", f"{x0:.4f}", f"{y0:.4f}"],
        ["end", f"{x1:.4f}", f"{y1:.4f}"],
        [
            "stroke",
            ["width", "0.3"],
            ["type", "dash"],
            ["color", str(border[0]), str(border[1]), str(border[2]), f"{border[3]:.2f}"],
        ],
        ["fill", ["type", "none"]],
        ["uuid", quoted(node_uuid)],
    ]


def _make_polyline_node(
    pts: list[tuple[float, float]],
    color_key: str,
    node_uuid: str,
) -> list[Any]:
    border, _, _ = BADGE_COLORS.get(color_key, BADGE_COLORS["amber"])
    xy_nodes = [["xy", f"{px:.4f}", f"{py:.4f}"] for px, py in pts]
    return [
        "polyline",
        ["pts", *xy_nodes],
        [
            "stroke",
            ["width", "0.2"],
            ["type", "dot"],
            ["color", str(border[0]), str(border[1]), str(border[2]), f"{border[3]:.2f}"],
        ],
        ["uuid", quoted(node_uuid)],
    ]


def _node_uuid(node: list[Any]) -> str:
    for ch in children(node, "uuid"):
        if len(ch) >= 2:
            return value(ch[1])
    return ""


def _insert_before_sheet_instances(sch_ast: list[Any], new_nodes: list[list[Any]]) -> None:
    """Insert graphical nodes cleanly before `(sheet_instances ...)` (or at end)."""
    insert_idx = len(sch_ast)
    for idx, item in enumerate(sch_ast):
        if isinstance(item, list) and item and item[0] == "sheet_instances":
            insert_idx = idx
            break
    for offset, nd in enumerate(new_nodes):
        sch_ast.insert(insert_idx + offset, nd)


def inject_badges(
    project_dir: str | Path,
    badges: list[SchematicBadgeSpec],
) -> dict[str, Any]:
    """Inject one or more color-coded non-electrical badges into `.kicad_sch` files."""
    pdir = Path(project_dir).expanduser().resolve()
    state = _load_state(pdir)

    by_sheet: dict[Path, list[SchematicBadgeSpec]] = {}
    for b in badges:
        sp = Path(b.sheet_path).expanduser().resolve()
        if not sp.is_file():
            raise FileNotFoundError(f"Schematic sheet not found: {sp}")
        by_sheet.setdefault(sp, []).append(b)

    injected_records: list[dict[str, Any]] = []
    for sp, sheet_badges in by_sheet.items():
        raw_text = sp.read_text(encoding="utf-8")
        sch_ast = parse(raw_text)
        sym_pos = _find_symbol_positions(sch_ast)
        nodes_to_add: list[list[Any]] = []

        # Track vertical stacking offset per anchor so multiple badges on same ref don't overlap
        stack_count: dict[str, int] = {}

        for b in sheet_badges:
            bid = b.badge_id or f"tk_{uuid.uuid4().hex[:10]}"
            color = b.color if b.color in BADGE_COLORS else "amber"

            anchor_x = b.x_mm
            anchor_y = b.y_mm
            if anchor_x is None or anchor_y is None:
                if b.target_ref and b.target_ref in sym_pos:
                    sx, sy = sym_pos[b.target_ref]
                    anchor_x = sx + 5.08
                    anchor_y = sy - 5.08
                else:
                    anchor_x = 25.4
                    anchor_y = 25.4

            stack_key = b.target_ref or f"{anchor_x:.1f},{anchor_y:.1f}"
            k = stack_count.get(stack_key, 0)
            stack_count[stack_key] = k + 1
            by = anchor_y + k * 7.62

            display_text = b.text if BADGE_TAG_PREFIX in b.text else f"{BADGE_TAG_PREFIX} {b.text}"
            lines = display_text.splitlines() or [display_text]
            max_chars = max(len(ln) for ln in lines)
            w_mm = b.width_mm if b.width_mm is not None else max(18.0, min(72.0, max_chars * 1.18 + 4.0))
            h_mm = b.height_mm if b.height_mm is not None else max(5.5, len(lines) * 2.8 + 2.6)

            uuids: list[str] = []

            tb_uuid = str(uuid.uuid4())
            nodes_to_add.append(_make_text_box_node(display_text, anchor_x, by, w_mm, h_mm, color, tb_uuid))
            uuids.append(tb_uuid)

            if b.include_frame:
                if b.frame_bbox_mm and len(b.frame_bbox_mm) == 4:
                    fx0, fy0, fx1, fy1 = b.frame_bbox_mm
                elif b.target_ref and b.target_ref in sym_pos:
                    sx, sy = sym_pos[b.target_ref]
                    fx0, fy0, fx1, fy1 = sx - 5.08, sy - 5.08, sx + 5.08, sy + 5.08
                else:
                    fx0, fy0, fx1, fy1 = anchor_x - 1.27, by - 1.27, anchor_x + w_mm + 1.27, by + h_mm + 1.27
                rect_uuid = str(uuid.uuid4())
                nodes_to_add.append(_make_rect_node(fx0, fy0, fx1, fy1, color, rect_uuid))
                uuids.append(rect_uuid)

            if b.leader_target_xy and len(b.leader_target_xy) == 2:
                lx, ly = float(b.leader_target_xy[0]), float(b.leader_target_xy[1])
                pl_uuid = str(uuid.uuid4())
                nodes_to_add.append(_make_polyline_node([(anchor_x, by + h_mm * 0.5), (lx, ly)], color, pl_uuid))
                uuids.append(pl_uuid)

            rec = {
                "badge_id": bid,
                "sheet_path": str(sp),
                "uuids": uuids,
                "color": color,
                "category": b.category,
                "severity": b.severity,
                "target_ref": b.target_ref,
                "target_pin": b.target_pin,
                "text": b.text,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            injected_records.append(rec)
            state["badges"].append(rec)

        _insert_before_sheet_instances(sch_ast, nodes_to_add)
        sp.write_text(dump(sch_ast) + "\n", encoding="utf-8")

    _save_state(pdir, state)
    return {
        "ok": True,
        "injected_count": len(injected_records),
        "total_active": len(state["badges"]),
        "badges": injected_records,
    }


def _strip_uuids_from_sheet(sheet_path: Path, uuids_to_remove: set[str], *, strip_tagged_fallback: bool = False) -> int:
    if not sheet_path.is_file():
        return 0
    sch_ast = parse(sheet_path.read_text(encoding="utf-8"))
    graphic_tags = {"text_box", "rectangle", "polyline", "text"}
    kept: list[Any] = []
    removed = 0
    for item in sch_ast:
        if isinstance(item, list) and item and item[0] in graphic_tags:
            uid = _node_uuid(item)
            if uid and uid in uuids_to_remove:
                removed += 1
                continue
            if strip_tagged_fallback and item[0] in ("text_box", "text") and len(item) >= 2:
                if BADGE_TAG_PREFIX in value(item[1]):
                    removed += 1
                    continue
        kept.append(item)
    if removed > 0:
        sheet_path.write_text(dump(kept) + "\n", encoding="utf-8")
    return removed


def dismiss_badge(project_dir: str | Path, badge_id: str) -> dict[str, Any]:
    """Remove a single tracked badge by `badge_id` without touching any other elements."""
    pdir = Path(project_dir).expanduser().resolve()
    state = _load_state(pdir)
    remaining: list[dict[str, Any]] = []
    target: dict[str, Any] | None = None
    for b in state["badges"]:
        if b.get("badge_id") == badge_id and target is None:
            target = b
        else:
            remaining.append(b)
    if target is None:
        return {"ok": False, "error": f"Badge '{badge_id}' not found.", "total_active": len(state["badges"])}

    sp = Path(target["sheet_path"])
    removed_nodes = _strip_uuids_from_sheet(sp, set(target.get("uuids") or []))
    state["badges"] = remaining
    _save_state(pdir, state)
    return {
        "ok": True,
        "badge_id": badge_id,
        "removed_nodes": removed_nodes,
        "total_active": len(remaining),
    }


def clear_all_badges(
    project_dir: str | Path,
    *,
    category: str | None = None,
    extra_sheet_paths: list[str | Path] | None = None,
) -> dict[str, Any]:
    """Remove all tracked overlays (or all overlays of one `category`) across all sheets."""
    pdir = Path(project_dir).expanduser().resolve()
    state = _load_state(pdir)
    uuids_by_sheet: dict[Path, set[str]] = {}
    remaining: list[dict[str, Any]] = []
    cleared_badges = 0

    for b in state["badges"]:
        if category is not None and b.get("category") != category:
            remaining.append(b)
            continue
        sp = Path(b["sheet_path"]).expanduser().resolve()
        uuids_by_sheet.setdefault(sp, set()).update(b.get("uuids") or [])
        cleared_badges += 1

    if category is None and extra_sheet_paths:
        for esp in extra_sheet_paths:
            uuids_by_sheet.setdefault(Path(esp).expanduser().resolve(), set())

    total_nodes_removed = 0
    for sp, uids in uuids_by_sheet.items():
        total_nodes_removed += _strip_uuids_from_sheet(
            sp,
            uids,
            strip_tagged_fallback=(category is None),
        )

    state["badges"] = remaining
    _save_state(pdir, state)
    return {
        "ok": True,
        "cleared_badges": cleared_badges,
        "removed_nodes": total_nodes_removed,
        "sheets_touched": len(uuids_by_sheet),
        "total_active": len(remaining),
    }


def list_active_badges(project_dir: str | Path) -> dict[str, Any]:
    """Return all currently pinned overlays tracked for `project_dir`."""
    state = _load_state(project_dir)
    badges = state.get("badges", [])
    by_cat: dict[str, int] = {}
    for b in badges:
        c = b.get("category", "other")
        by_cat[c] = by_cat.get(c, 0) + 1
    return {
        "ok": True,
        "total_active": len(badges),
        "by_category": by_cat,
        "badges": badges,
    }
