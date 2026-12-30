"""Unified facade wrapping existing MCP backends for the 4 KiCad GUI Plugins.

Uses lazy imports for optional solver/heavy MCP modules (`ortools`, `networkx`, `fitz`, etc.)
so all 4 wxPython GUI plugins boot cleanly inside KiCad 9/10's bundled Python environment.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.kicad_common.sexp import children, parse, value

# Always-safe pure-Python core toolkit engines
from .decoupling import add_decoupling_fanout_and_planes, plan_decoupling_fanout_from_rich
from .lib_3d_fix import convert_3d_links_to_kiprjmod
from .pdn_sim import detect_simulators, open_in_simulator_gui, sim_pdn_from_placement
from .sch_badges import (
    SchematicBadgeSpec,
    clear_all_badges,
    dismiss_badge,
    inject_badges,
    list_active_badges,
)
from .sch_crop import render_sidecar_crop
from .sch_xrefs import apply_sheet_xrefs, preview_sheet_xrefs, remove_sheet_xrefs
from .via_stitch import remove_stitching_vias, scan_stitching_vias_from_rich


# ---------------------------------------------------------------------------
# Plugin 1 — Fab & Layout Assistant wrappers
# ---------------------------------------------------------------------------
def list_stackup_presets() -> dict[str, Any]:
    from tools.kicad_pcb_author_mcp.rules import STACKUP_PRESETS

    out = []
    for key, spec in STACKUP_PRESETS.items():
        out.append(
            {
                "id": key,
                "description": spec.get("description", key),
                "board_thickness_mm": spec.get("board_thickness_mm", 1.6),
                "copper_finish": spec.get("copper_finish", "ENIG"),
                "layers": spec.get("layers", []),
                "drc": spec.get("drc", {}),
            }
        )
    return {"ok": True, "presets": out}


def apply_stackup_and_drc_preset(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_author_mcp.rules import apply_stackup_and_drc_preset as _fn
    return _fn(*args, **kwargs)


def setup_pcb_netclasses(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_author_mcp.rules import setup_pcb_netclasses as _fn
    return _fn(*args, **kwargs)


def calc_current_capacity(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_author_mcp.rules import calc_current_capacity as _fn
    return _fn(*args, **kwargs)


def place_refdes_and_arrows(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_author_mcp.silkscreen import place_refdes_and_arrows as _fn
    return _fn(*args, **kwargs)


def extract_rich_board(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_author_mcp.pcbnew_ops import extract_rich_board as _fn
    return _fn(*args, **kwargs)


def list_netclasses(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_mcp.geometry import list_netclasses as _fn
    return _fn(*args, **kwargs)


def summarize_board(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_mcp.geometry import summarize_board as _fn
    return _fn(*args, **kwargs)


def calc_impedance_from_stackup(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_pcb_mcp.impedance import calc_impedance_from_stackup as _fn
    return _fn(*args, **kwargs)


# ---------------------------------------------------------------------------
# Plugin 2 — Schematic EE Inspector wrappers
# ---------------------------------------------------------------------------
def collect_hierarchy_sheets(root_sch: Path) -> list[Path]:
    from tools.kicad_sch_edit_mcp.patch import collect_hierarchy_sheets as _fn
    return _fn(root_sch)


def patch_component_properties(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.patch import patch_component_properties as _fn
    return _fn(*args, **kwargs)


def sync_symbol_from_lib(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.patch import sync_symbol_from_lib as _fn
    return _fn(*args, **kwargs)


def audit_electrical_rules(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.review import audit_electrical_rules as _fn
    return _fn(*args, **kwargs)


def diff_schematic_revisions(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.review import diff_schematic_revisions as _fn
    return _fn(*args, **kwargs)


def detect_subcircuits(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.semantics import detect_subcircuits as _fn
    return _fn(*args, **kwargs)


def extract_power_tree(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.semantics import extract_power_tree as _fn
    return _fn(*args, **kwargs)


def map_sheet_interfaces(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.semantics import map_sheet_interfaces as _fn
    return _fn(*args, **kwargs)


def trace_signal_path(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_edit_mcp.semantics import trace_signal_path as _fn
    return _fn(*args, **kwargs)


def audit_geometry(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_author_mcp.audit import audit_geometry as _fn
    return _fn(*args, **kwargs)


def diff_netlists(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_author_mcp.audit import diff_netlists as _fn
    return _fn(*args, **kwargs)


def query_sheet_layout(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_author_mcp.audit import query_sheet_layout as _fn
    return _fn(*args, **kwargs)


def audit_schematic_constraints(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_lib_mcp.sch_verify import audit_schematic_constraints as _fn
    return _fn(*args, **kwargs)


# ---------------------------------------------------------------------------
# Plugin 3 — Library & 3D Hygiene wrappers
# ---------------------------------------------------------------------------
def check_3d_links(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_lib_mcp.lib_inspect import check_3d_links as _fn
    return _fn(*args, **kwargs)


def search_symbols(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_lib_mcp.lib_inspect import search_symbols as _fn
    return _fn(*args, **kwargs)


def search_footprints(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_lib_mcp.lib_inspect import search_footprints as _fn
    return _fn(*args, **kwargs)


def lint_symbol_library(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_lib_mcp.librarian_tools import lint_symbol_library as _fn
    return _fn(*args, **kwargs)


def clone_kicad_stock_part(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.kicad_sch_lib_mcp.librarian_tools import clone_kicad_stock_part as _fn
    return _fn(*args, **kwargs)


# ---------------------------------------------------------------------------
# Plugin 4 — STM32CubeMX Pin Bridge wrappers
# ---------------------------------------------------------------------------
def compare_kicad_with_ioc2(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from tools.cubemx2_mcp.kicad_compare import compare_kicad_with_ioc2 as _fn
    return _fn(*args, **kwargs)


# ---------------------------------------------------------------------------
# Shared UI-oriented helper queries
# ---------------------------------------------------------------------------
def collect_project_components(root_sch_path: str | Path) -> list[dict[str, Any]]:
    """Collect component properties across an entire schematic hierarchy for the Bulk Property Grid."""
    root = Path(root_sch_path).expanduser().resolve()
    sheets = collect_hierarchy_sheets(root)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for sp in sheets:
        try:
            sch_ast = parse(sp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for sym in children(sch_ast, "symbol"):
            lib_id = ""
            for li in children(sym, "lib_id"):
                if len(li) >= 2:
                    lib_id = value(li[1])
            props: dict[str, str] = {}
            for p in children(sym, "property"):
                if len(p) >= 3:
                    props[value(p[1])] = value(p[2])
            ref = props.get("Reference", "").strip()
            if not ref or ref.startswith("#"):
                continue
            dnp = any(len(n) >= 2 and value(n[1]) == "yes" for n in children(sym, "dnp"))
            in_bom = not any(len(n) >= 2 and value(n[1]) == "no" for n in children(sym, "in_bom"))
            key = (ref, str(sp))
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "ref": ref,
                    "sheet": sp.name,
                    "sheet_path": str(sp),
                    "lib_id": lib_id,
                    "Value": props.get("Value", ""),
                    "Footprint": props.get("Footprint", ""),
                    "MPN": props.get("MPN", props.get("Mfr_PN", "")),
                    "Datasheet": props.get("Datasheet", ""),
                    "DNP": dnp,
                    "In BOM": in_bom,
                }
            )
    rows.sort(key=lambda r: (r["ref"], r["sheet"]))
    return rows


def find_embedded_lib_symbols(root_sch_path: str | Path) -> list[dict[str, Any]]:
    """List embedded `lib_symbols` across sheets so users can sync them from `.kicad_sym`."""
    root = Path(root_sch_path).expanduser().resolve()
    sheets = collect_hierarchy_sheets(root)
    by_lib_id: dict[str, dict[str, Any]] = {}
    for sp in sheets:
        try:
            sch_ast = parse(sp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for ls in children(sch_ast, "lib_symbols"):
            for sym in children(ls, "symbol"):
                if len(sym) >= 2:
                    lid = value(sym[1])
                    rec = by_lib_id.setdefault(lid, {"lib_id": lid, "sheets": []})
                    if sp.name not in rec["sheets"]:
                        rec["sheets"].append(sp.name)
    return sorted(by_lib_id.values(), key=lambda r: r["lib_id"])


def discover_cubemx_files(start_dir: str | Path, max_depth: int = 4) -> list[str]:
    """Auto-discover `.ioc` and `.ioc2` files in the workspace / parent project directories."""
    base = Path(start_dir).expanduser().resolve()
    search_roots = [base]
    if base.parent != base:
        search_roots.append(base.parent)
    if base.parent.parent != base.parent:
        search_roots.append(base.parent.parent)

    found: list[str] = []
    seen: set[Path] = set()
    for sr in search_roots:
        if not sr.is_dir():
            continue
        for pat in ("*.ioc2", "*.ioc"):
            for p in sr.rglob(pat):
                try:
                    if len(p.relative_to(sr).parts) > max_depth:
                        continue
                except ValueError:
                    continue
                rp = p.resolve()
                if rp not in seen and rp.is_file():
                    seen.add(rp)
                    found.append(str(rp))
        if found:
            break
    return sorted(found)
