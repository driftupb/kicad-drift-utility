"""Standalone Inter-Sheet Global Label Cross-Reference (`From Sh. XX / To Sh. YY`) engine.

Works directly on existing `.kicad_sch` hierarchies on disk (complementing
`kicad_sch_author_mcp.annotate_sheet_xrefs` which operates on an in-memory AuthorSession).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from tools.kicad_common.sexp import children, dump, parse, quoted, value

XREF_PREFIX = "[XREF] "


def _collect_sheets(root: Path) -> list[Path]:
    from tools.kicad_sch_edit_mcp.patch import collect_hierarchy_sheets

    return collect_hierarchy_sheets(root)


def _sheet_page_number(sch_ast: list[Any], fallback_idx: int) -> int:
    for si in children(sch_ast, "sheet_instances"):
        for p in children(si, "path"):
            for pg in children(p, "page"):
                if len(pg) >= 2:
                    raw = value(pg[1]).strip()
                    if raw.isdigit():
                        return int(raw)
    return fallback_idx


def _extract_global_labels(sch_ast: list[Any]) -> list[dict[str, Any]]:
    labels: list[dict[str, Any]] = []
    for gl in children(sch_ast, "global_label"):
        if len(gl) < 2:
            continue
        name = value(gl[1]).strip()
        shape = "bidirectional"
        for sh in children(gl, "shape"):
            if len(sh) >= 2:
                shape = value(sh[1]).strip().lower()
        x, y, rot = 0.0, 0.0, 0
        for at in children(gl, "at"):
            if len(at) >= 3:
                x = float(value(at[1]))
                y = float(value(at[2]))
                if len(at) >= 4:
                    try:
                        rot = int(round(float(value(at[3]))))
                    except ValueError:
                        rot = 0
        labels.append({"name": name, "shape": shape, "x": x, "y": y, "rot": rot})
    return labels


def preview_sheet_xrefs(root_sch_path: str | Path) -> dict[str, Any]:
    """Compute preview table of global label inter-sheet cross-references across all sheets."""
    root = Path(root_sch_path).expanduser().resolve()
    sheets = _collect_sheets(root)
    occ: dict[str, list[dict[str, Any]]] = {}

    for idx, sp in enumerate(sheets, start=1):
        try:
            ast_root = parse(sp.read_text(encoding="utf-8"))
        except Exception:
            continue
        page = _sheet_page_number(ast_root, idx)
        for gl in _extract_global_labels(ast_root):
            occ.setdefault(gl["name"], []).append(
                {
                    "sheet_path": str(sp),
                    "sheet_name": sp.name,
                    "page": page,
                    **gl,
                }
            )

    xrefs: list[dict[str, Any]] = []
    for net_name, items in sorted(occ.items()):
        pages_by_sheet = {it["sheet_path"]: it["page"] for it in items}
        if len(pages_by_sheet) < 2:
            continue
        for it in items:
            other_pages = sorted({p for s, p in pages_by_sheet.items() if s != it["sheet_path"]})
            if not other_pages:
                continue
            prefix = "From Sh." if it["shape"] == "input" else ("To Sh." if it["shape"] == "output" else "Sh.")
            txt = f"{prefix} {', '.join(f'{p:02d}' for p in other_pages)}"
            just = "right" if (it["rot"] % 360) == 180 else "left"
            xrefs.append(
                {
                    "net": net_name,
                    "sheet_path": it["sheet_path"],
                    "sheet_name": it["sheet_name"],
                    "page": it["page"],
                    "shape": it["shape"],
                    "xref_text": txt,
                    "x": round(it["x"], 4),
                    "y": round(it["y"] - 2.54, 4),
                    "justify": just,
                }
            )

    return {
        "ok": True,
        "root_sch": str(root),
        "sheet_count": len(sheets),
        "xref_count": len(xrefs),
        "xrefs": xrefs,
    }


def _strip_existing_xrefs(sch_ast: list[Any]) -> tuple[list[Any], int]:
    kept: list[Any] = []
    removed = 0
    for item in sch_ast:
        if isinstance(item, list) and item and item[0] == "text" and len(item) >= 2:
            t = value(item[1])
            if t.startswith(XREF_PREFIX):
                removed += 1
                continue
        kept.append(item)
    return kept, removed


def apply_sheet_xrefs(root_sch_path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Preview or apply inter-sheet cross-reference `(text ...)` notes across all sheets."""
    prev = preview_sheet_xrefs(root_sch_path)
    if dry_run:
        prev["dry_run"] = True
        prev["applied_count"] = 0
        return prev

    by_sheet: dict[Path, list[dict[str, Any]]] = {}
    for xr in prev["xrefs"]:
        by_sheet.setdefault(Path(xr["sheet_path"]), []).append(xr)

    applied = 0
    for sp, items in by_sheet.items():
        sch_ast = parse(sp.read_text(encoding="utf-8"))
        sch_ast, _ = _strip_existing_xrefs(sch_ast)
        insert_idx = len(sch_ast)
        for i, node in enumerate(sch_ast):
            if isinstance(node, list) and node and node[0] == "sheet_instances":
                insert_idx = i
                break
        for offset, xr in enumerate(items):
            txt_node = [
                "text",
                quoted(f"{XREF_PREFIX}{xr['xref_text']}"),
                ["exclude_from_sim", "no"],
                ["at", f"{xr['x']:.4f}", f"{xr['y']:.4f}", "0"],
                [
                    "effects",
                    ["font", ["size", "1.0", "1.0"], ["color", "80", "90", "110", "1"]],
                    ["justify", xr["justify"]],
                ],
                ["uuid", quoted(str(uuid.uuid4()))],
            ]
            sch_ast.insert(insert_idx + offset, txt_node)
            applied += 1
        sp.write_text(dump(sch_ast) + "\n", encoding="utf-8")

    prev["dry_run"] = False
    prev["applied_count"] = applied
    return prev


def remove_sheet_xrefs(root_sch_path: str | Path) -> dict[str, Any]:
    """Remove all `[XREF]` annotations across the schematic hierarchy."""
    root = Path(root_sch_path).expanduser().resolve()
    sheets = _collect_sheets(root)
    total_removed = 0
    for sp in sheets:
        sch_ast = parse(sp.read_text(encoding="utf-8"))
        kept, rem = _strip_existing_xrefs(sch_ast)
        if rem > 0:
            sp.write_text(dump(kept) + "\n", encoding="utf-8")
            total_removed += rem
    return {"ok": True, "removed_count": total_removed, "sheet_count": len(sheets)}
