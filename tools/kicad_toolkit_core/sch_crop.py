"""Sidecar Schematic Crop Renderer (Zero Writes to `.kicad_sch`).

Renders a crisp zoomed-in PNG crop around any schematic reference/bbox using
`kicad-cli sch export pdf` -> PyMuPDF (`fitz`) staged exclusively in `%TEMP%`.
Returns coordinate projection metadata so `SidecarCropViewer` (`wx.Panel`) can draw
live color-coded `wx.DC` callouts and highlight boxes directly over the bitmap.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from tools.kicad_common.kicad_env import find_kicad_cli
from tools.kicad_common.sexp import children, parse, value

_PAPER_SIZES_MM: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A": (279.4, 215.9),
    "B": (431.8, 279.4),
    "USLetter": (279.4, 215.9),
}


def get_crop_cache_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "kicad_toolkit_sidecar_crops"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _inspect_sheet_paper_and_refs(sch_path: Path) -> tuple[tuple[float, float], dict[str, tuple[float, float]]]:
    paper_w, paper_h = 297.0, 210.0
    refs: dict[str, tuple[float, float]] = {}
    try:
        sch_ast = parse(sch_path.read_text(encoding="utf-8", errors="replace"))
        for p in children(sch_ast, "paper"):
            if len(p) >= 2:
                pname = value(p[1])
                if pname == "User" and len(p) >= 4:
                    paper_w, paper_h = float(value(p[2])), float(value(p[3]))
                elif pname in _PAPER_SIZES_MM:
                    paper_w, paper_h = _PAPER_SIZES_MM[pname]
                    if len(p) >= 3 and value(p[2]).lower() == "portrait":
                        paper_w, paper_h = paper_h, paper_w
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
                refs[ref] = (float(value(at_nodes[0][1])), float(value(at_nodes[0][2])))
    except Exception:
        pass
    return (paper_w, paper_h), refs


def _find_fitz_python() -> str | None:
    """If `fitz` isn't in current interpreter (e.g. KiCad's bundled Python), locate a system Python with fitz."""
    try:
        import fitz  # noqa: F401
        return sys.executable
    except ImportError:
        pass
    for cand in (shutil.which("python"), shutil.which("python3")):
        if cand and Path(cand).resolve() != Path(sys.executable).resolve():
            try:
                r = subprocess.run([cand, "-c", "import fitz"], capture_output=True, timeout=5, check=False)
                if r.returncode == 0:
                    return cand
            except Exception:
                pass
    return None


def render_sidecar_crop(
    sch_path: str | Path,
    *,
    focus_refs: list[str] | None = None,
    crop_bbox_mm: list[float] | None = None,
    margin_mm: float = 18.0,
    dpi: int = 160,
    page: int = 1,
    out_png: str | Path | None = None,
) -> dict[str, Any]:
    """Render a sidecar PNG crop in `%TEMP%` without writing anything to the project directory."""
    sp = Path(sch_path).expanduser().resolve()
    if not sp.is_file():
        return {"ok": False, "error": f"Schematic file not found: {sp}"}

    kcli = find_kicad_cli()
    if not kcli:
        return {"ok": False, "error": "kicad-cli not found; cannot export schematic PDF."}

    (paper_w, paper_h), ref_pos = _inspect_sheet_paper_and_refs(sp)

    # Compute crop bbox in mm
    bbox = crop_bbox_mm
    matched_refs: dict[str, tuple[float, float]] = {}
    if focus_refs:
        for r in focus_refs:
            if r in ref_pos:
                matched_refs[r] = ref_pos[r]
        if matched_refs and bbox is None:
            xs = [p[0] for p in matched_refs.values()]
            ys = [p[1] for p in matched_refs.values()]
            bbox = [
                max(0.0, min(xs) - margin_mm),
                max(0.0, min(ys) - margin_mm),
                min(paper_w, max(xs) + margin_mm),
                min(paper_h, max(ys) + margin_mm),
            ]
    if bbox is None:
        bbox = [0.0, 0.0, paper_w, paper_h]

    cache_dir = get_crop_cache_dir()
    stat = sp.stat()
    key = hashlib.sha1(f"{sp}|{stat.st_mtime_ns}|{stat.st_size}".encode()).hexdigest()[:12]
    pdf_path = cache_dir / f"{sp.stem}_{key}.pdf"

    if not pdf_path.is_file():
        proc = subprocess.run(
            [kcli, "sch", "export", "pdf", "--no-background-color", "-o", str(pdf_path), str(sp)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0 or not pdf_path.is_file():
            return {"ok": False, "error": (proc.stderr or proc.stdout or "kicad-cli PDF export failed")[:400]}

    crop_key = hashlib.sha1(f"{key}|{page}|{dpi}|{bbox}".encode()).hexdigest()[:10]
    png_path = Path(out_png).expanduser().resolve() if out_png else (cache_dir / f"{sp.stem}_crop_{crop_key}.png")
    png_path.parent.mkdir(parents=True, exist_ok=True)

    # Render PDF crop via PyMuPDF (in-process or via helper Python)
    w_px = h_px = 0
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        pidx = max(0, min(page - 1, len(doc) - 1))
        pg = doc[pidx]
        mm_to_pt = 72.0 / 25.4
        clip = fitz.Rect(
            bbox[0] * mm_to_pt,
            bbox[1] * mm_to_pt,
            bbox[2] * mm_to_pt,
            bbox[3] * mm_to_pt,
        )
        clip = clip & pg.rect
        if clip.is_empty:
            clip = pg.rect
        mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
        pix = pg.get_pixmap(matrix=mat, clip=clip, alpha=False)
        pix.save(str(png_path))
        w_px, h_px = int(pix.width), int(pix.height)
        actual_bbox_mm = [
            round(clip.x0 / mm_to_pt, 3),
            round(clip.y0 / mm_to_pt, 3),
            round(clip.x1 / mm_to_pt, 3),
            round(clip.y1 / mm_to_pt, 3),
        ]
        doc.close()
    except ImportError:
        py_exe = _find_fitz_python()
        if not py_exe:
            return {"ok": False, "error": "PyMuPDF (fitz) is not installed in Python environment."}
        helper = (
            "import fitz, json, sys\n"
            "pdf, out, pg_i, dpi, b0, b1, b2, b3 = sys.argv[1:9]\n"
            "doc = fitz.open(pdf); pg = doc[max(0, min(int(pg_i)-1, len(doc)-1))]\n"
            "s = 72.0 / 25.4\n"
            "clip = fitz.Rect(float(b0)*s, float(b1)*s, float(b2)*s, float(b3)*s) & pg.rect\n"
            "if clip.is_empty: clip = pg.rect\n"
            "pix = pg.get_pixmap(matrix=fitz.Matrix(float(dpi)/72.0, float(dpi)/72.0), clip=clip, alpha=False)\n"
            "pix.save(out)\n"
            "print(json.dumps({'w': pix.width, 'h': pix.height, 'bbox': [clip.x0/s, clip.y0/s, clip.x1/s, clip.y1/s]}))\n"
        )
        r = subprocess.run(
            [py_exe, "-c", helper, str(pdf_path), str(png_path), str(page), str(dpi), *(str(v) for v in bbox)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if r.returncode != 0 or not png_path.is_file():
            return {"ok": False, "error": (r.stderr or r.stdout or "PyMuPDF crop failed")[:300]}
        import json as _json

        meta = _json.loads(r.stdout.strip())
        w_px, h_px = int(meta["w"]), int(meta["h"])
        actual_bbox_mm = [round(float(v), 3) for v in meta["bbox"]]

    # Project matched refs into pixel coords on the cropped PNG for wx.DC overlays
    bw = max(actual_bbox_mm[2] - actual_bbox_mm[0], 1e-3)
    bh = max(actual_bbox_mm[3] - actual_bbox_mm[1], 1e-3)
    ref_px: dict[str, list[int]] = {}
    for r, (rx, ry) in matched_refs.items():
        px = int(round((rx - actual_bbox_mm[0]) / bw * w_px))
        py = int(round((ry - actual_bbox_mm[1]) / bh * h_px))
        ref_px[r] = [px, py]

    return {
        "ok": True,
        "sch_path": str(sp),
        "pdf_path": str(pdf_path),
        "png_path": str(png_path),
        "crop_bbox_mm": actual_bbox_mm,
        "image_size_px": [w_px, h_px],
        "ref_positions_px": ref_px,
    }
