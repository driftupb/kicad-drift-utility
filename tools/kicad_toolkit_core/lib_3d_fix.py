"""One-click `${KIPRJMOD}` 3D model path portability fixer for Plugin 3 (Library & 3D Hygiene)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from tools.kicad_sch_lib_mcp.config import infer_kiprjmod, resolve_model_path

_MODEL_PATH_RE = re.compile(r'(\(model\s+)"([^"]+)"')


def convert_3d_links_to_kiprjmod(
    pretty_dir: str | Path,
    kiprjmod_dir: str | Path | None = None,
    *,
    footprint_names: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Convert working non-portable absolute 3D model paths in `.kicad_mod` files to `${KIPRJMOD}` relative paths."""
    pdir = Path(pretty_dir).expanduser().resolve()
    if not pdir.is_dir():
        return {"ok": False, "error": f"Footprint library directory not found: {pdir}"}

    proj_root = Path(kiprjmod_dir).expanduser().resolve() if kiprjmod_dir else infer_kiprjmod(pdir)
    if proj_root is None:
        proj_root = pdir.parent

    allowed = set(footprint_names) if footprint_names else None
    changes: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for mod_file in sorted(pdir.glob("*.kicad_mod")):
        if allowed is not None and mod_file.stem not in allowed and mod_file.name not in allowed:
            continue
        text = mod_file.read_text(encoding="utf-8")
        file_changed = False

        def _repl(m: re.Match[str]) -> str:
            nonlocal file_changed
            prefix, raw = m.group(1), m.group(2)
            # Already portable?
            if raw.startswith("${KIPRJMOD}") or raw.startswith("${KICAD"):
                return m.group(0)
            resolved_str, exists_on_disk, _is_abs = resolve_model_path(raw, proj_root)
            resolved = Path(resolved_str)
            if not exists_on_disk or not resolved.is_file():
                skipped.append({"footprint": mod_file.stem, "raw_path": raw, "reason": "missing_target"})
                return m.group(0)
            try:
                rel = os.path.relpath(str(resolved), str(proj_root)).replace("\\", "/")
            except ValueError:
                # Different drive letters on Windows
                skipped.append({"footprint": mod_file.stem, "raw_path": raw, "reason": "different_drive"})
                return m.group(0)
            new_path = f"${{KIPRJMOD}}/{rel}"
            changes.append(
                {
                    "footprint": mod_file.stem,
                    "file": str(mod_file),
                    "old_path": raw,
                    "new_path": new_path,
                }
            )
            file_changed = True
            return f'{prefix}"{new_path}"'

        new_text = _MODEL_PATH_RE.sub(_repl, text)
        if file_changed and not dry_run:
            mod_file.write_text(new_text, encoding="utf-8")

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "kiprjmod_dir": str(proj_root),
        "converted_count": len(changes),
        "changes": changes,
        "skipped": skipped,
    }
