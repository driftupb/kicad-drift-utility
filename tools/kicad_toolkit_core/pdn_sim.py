"""PDN Impedance Inspector backend — QSPICE & LTspice (no ngspice).

Features:
- Auto-detection of QSPICE (`QSPICE64.exe` / `QUX.exe`) and LTspice (`LTspice.exe` / `XVIIx64.exe`)
  plus manual executable path override.
- Tier A local vendor SPICE library indexer & MPN matcher (Murata, TDK, Samsung, Kemet, etc.)
  with DC-bias voltage matching to the target rail voltage.
- Tier B package-class RLC + DC-bias derating fallback explicitly tagged `[Vendor SPICE]` vs `[Est. RLC]`.
- AC impedance `.cir` testbench generation, headless QSPICE / LTspice execution, `.qraw` and `.raw`
  parsing, resonance peak detection, analytical RLC preview fallback, and native GUI launch.
"""

from __future__ import annotations

import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from tools.kicad_pcb_author_mcp.pcbnew_ops import extract_rich_board, get_author_scratch_dir
from tools.kicad_pcb_mcp.impedance import _extract_layer_geometry, microstrip_z0
from tools.kicad_pcb_mcp.sexp_parser import parse_pcb_header

from ._net_helpers import infer_rail_voltage, is_decoupling_cap as _is_decoupling_cap

_C0_MM_PER_NS = 299.792458

# Typical MLCC package ESL (nH), ESR (Ohm), and nominal DC-bias retention factor
MLCC_PKG_PARASITICS: dict[str, tuple[float, float, float]] = {
    "0201": (0.35, 0.080, 0.55),
    "0402": (0.45, 0.035, 0.65),
    "0603": (0.65, 0.025, 0.72),
    "0805": (0.85, 0.018, 0.78),
    "1206": (1.10, 0.012, 0.85),
    "1210": (1.30, 0.010, 0.88),
}


def parse_capacitance_f(val_str: str) -> float | None:
    """Parse common capacitor value strings (`100n`, `10uF`, `4.7u`, `47p`, `0.1uF`) into Farads."""
    if not val_str:
        return None
    s = val_str.strip().replace(",", ".")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([pnuµμm]?)(\d*)[fF]?(?=\s|$)", s, re.I)
    if not m:
        return None
    number, unit, fraction = m.groups()
    if fraction and (not unit or "." in number):
        return None
    num = float(number + ("." + fraction if fraction else ""))
    val = num * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "μ": 1e-6, "m": 1e-3, "": 1e-6}[unit.casefold()]
    return val if 1e-13 <= val <= 1e-1 else None


def infer_package_code(fp_id: str) -> str:
    for code in ("0201", "0402", "0603", "0805", "1206", "1210"):
        if code in (fp_id or ""):
            return code
    return "0603"


def via_inductance_nh(height_mm: float, drill_mm: float = 0.30) -> float:
    """Goldfarb & Pucel / Bogatin via inductance approximation in nH."""
    h = max(height_mm, 0.05)
    d = max(drill_mm, 0.10)
    return 0.2 * h * (math.log((4.0 * h) / d) + 1.0)


# ---------------------------------------------------------------------------
# Simulator Auto-Discovery (QSPICE & LTspice only — NEVER KiCad's ngspice)
# ---------------------------------------------------------------------------
def detect_simulators(
    custom_qspice_path: str | Path | None = None,
    custom_ltspice_path: str | Path | None = None,
) -> dict[str, Any]:
    """Scan standard Windows/env paths for QSPICE and LTspice executables."""
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))

    q_cands: list[Path] = []
    if custom_qspice_path:
        q_cands.append(Path(custom_qspice_path))
    if os.environ.get("QSPICE_EXE"):
        q_cands.append(Path(os.environ["QSPICE_EXE"]))
    q_cands.extend([
        Path(r"C:\Program Files\QSPICE\QSPICE64.exe"),
        Path(r"C:\Program Files\QSPICE\QSPICE80.exe"),
        local_app / "Programs" / "QSPICE" / "QSPICE64.exe",
        local_app / "QSPICE" / "QSPICE64.exe",
    ])
    q_cli: Path | None = next((p for p in q_cands if p.is_file()), None)
    q_gui: Path | None = None
    if q_cli is not None:
        qux = q_cli.parent / "QUX.exe"
        q_gui = qux if qux.is_file() else q_cli

    lt_cands: list[Path] = []
    if custom_ltspice_path:
        lt_cands.append(Path(custom_ltspice_path))
    if os.environ.get("LTSPICE_EXE"):
        lt_cands.append(Path(os.environ["LTSPICE_EXE"]))
    lt_cands.extend([
        Path(r"C:\Program Files\ADI\LTspice\LTspice.exe"),
        local_app / "Programs" / "ADI" / "LTspice" / "LTspice.exe",
        Path(r"C:\Program Files\LTC\LTspiceXVII\XVIIx64.exe"),
        Path(r"C:\Program Files (x86)\LTC\LTspiceIV\scad3.exe"),
    ])
    lt_cli: Path | None = next((p for p in lt_cands if p.is_file()), None)

    preferred = "qspice" if q_cli else ("ltspice" if lt_cli else None)
    return {
        "qspice": {
            "found": q_cli is not None,
            "cli_path": str(q_cli) if q_cli else None,
            "gui_path": str(q_gui) if q_gui else None,
        },
        "ltspice": {
            "found": lt_cli is not None,
            "cli_path": str(lt_cli) if lt_cli else None,
            "gui_path": str(lt_cli) if lt_cli else None,
        },
        "preferred": preferred,
    }


def open_in_simulator_gui(
    cir_path: str | Path,
    engine: str = "auto",
    *,
    custom_qspice_path: str | Path | None = None,
    custom_ltspice_path: str | Path | None = None,
) -> dict[str, Any]:
    """Launch a generated `.cir` testbench in QSPICE (`QUX.exe`) or LTspice GUI."""
    cir = Path(cir_path).expanduser().resolve()
    if not cir.is_file():
        return {"ok": False, "error": f"Testbench not found: {cir}"}
    sims = detect_simulators(custom_qspice_path, custom_ltspice_path)
    chosen = sims["preferred"] if engine == "auto" else engine.lower()
    if chosen not in ("qspice", "ltspice") or not sims[chosen]["found"]:
        return {"ok": False, "error": f"Simulator '{chosen}' is not installed or configured."}
    gui_exe = sims[chosen]["gui_path"] or sims[chosen]["cli_path"]
    subprocess.Popen([gui_exe, str(cir)], cwd=str(cir.parent))
    return {"ok": True, "engine": chosen, "gui_exe": gui_exe, "cir_path": str(cir)}


# ---------------------------------------------------------------------------
# Tier A: Local Vendor SPICE Library Indexer & MPN Matcher
# ---------------------------------------------------------------------------
_SUBCKT_RE = re.compile(r"^\s*\.SUBCKT\s+(\S+)\s+(\S+)\s+(\S+)", re.I | re.M)
_MURATA_PN_RE = re.compile(r"^\*.*?(?:Murata\s+P/N|Part\s*Number|MPN)\s*[:=]\s*([A-Za-z0-9._-]+)", re.I | re.M)
_DC_BIAS_RE = re.compile(r"(?:_DC|DC\s*Bias\s*Voltage\s*[:=]\s*)(\d+(?:[V.]\d+)?)\s*V?", re.I)


def _parse_dc_bias_v(text: str) -> float | None:
    m = _DC_BIAS_RE.search(text)
    if not m:
        return None
    raw = m.group(1).upper().replace("V", ".")
    if raw.endswith("."):
        raw = raw[:-1]
    try:
        return float(raw)
    except ValueError:
        return None


def scan_vendor_spice_models(model_dirs: list[str | Path] | None) -> list[dict[str, Any]]:
    """Index 2-terminal capacitor `.SUBCKT` models in local vendor SPICE folders."""
    if not model_dirs:
        return []
    entries: list[dict[str, Any]] = []
    exts = {".mod", ".lib", ".sub", ".cir", ".sp"}
    seen_files: set[Path] = set()
    for d in model_dirs:
        dp = Path(d).expanduser()
        if not dp.is_dir():
            continue
        for f in sorted(dp.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in exts:
                continue
            rf = f.resolve()
            if rf in seen_files:
                continue
            seen_files.add(rf)
            try:
                head = rf.read_text(encoding="utf-8", errors="replace")[:8192]
            except OSError:
                continue
            sub_matches = list(_SUBCKT_RE.finditer(head))
            if not sub_matches:
                continue
            pn_m = _MURATA_PN_RE.search(head)
            header_mpn = pn_m.group(1).strip() if pn_m else ""
            stem_mpn = re.split(r"_DC|_\d+deg", rf.stem, maxsplit=1, flags=re.I)[0]
            dc_v = _parse_dc_bias_v(rf.stem)
            if dc_v is None:
                dc_v = _parse_dc_bias_v(head)
            for sm in sub_matches:
                sub_name = sm.group(1)
                sub_mpn = header_mpn or re.split(r"_DC|_\d+deg", sub_name, maxsplit=1, flags=re.I)[0] or stem_mpn
                entries.append(
                    {
                        "mpn": sub_mpn.upper(),
                        "subckt": sub_name,
                        "file": str(rf),
                        "dc_bias_v": dc_v,
                    }
                )
    return entries


def _norm_mpn(mpn: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (mpn or "").upper())


def match_vendor_model(
    mpn: str,
    rail_voltage_v: float | None,
    model_index: list[dict[str, Any]],
    mpn_overrides: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Match a capacitor MPN to the best local vendor `.SUBCKT` (preferring closest DC bias)."""
    if not mpn or not model_index:
        return None
    # Explicit user mapping override (MPN -> subckt name or filename)
    if mpn_overrides:
        ov = mpn_overrides.get(mpn) or mpn_overrides.get(mpn.upper())
        if ov:
            ov_u = ov.upper()
            for entry in model_index:
                if entry["subckt"].upper() == ov_u or Path(entry["file"]).name.upper() == ov_u:
                    return entry

    nm = _norm_mpn(mpn)
    if len(nm) < 5:
        return None

    hits: list[tuple[int, dict[str, Any]]] = []
    for entry in model_index:
        em = _norm_mpn(entry["mpn"])
        if not em:
            continue
        if nm == em:
            hits.append((0, entry))
        elif nm.startswith(em) or em.startswith(nm):
            # Murata packaging suffix differences (e.g. KA37D vs KA37)
            if min(len(nm), len(em)) >= 8:
                hits.append((1, entry))
    if not hits:
        return None

    target_v = rail_voltage_v if rail_voltage_v is not None else 3.3

    def _rank(item: tuple[int, dict[str, Any]]) -> tuple[int, float]:
        match_tier, e = item
        dv = abs((e["dc_bias_v"] if e["dc_bias_v"] is not None else 0.0) - target_v)
        return (match_tier, dv)

    hits.sort(key=_rank)
    return hits[0][1]


# ---------------------------------------------------------------------------
# LTspice `.raw` Parser (UTF-16LE / ASCII binary & ASCII data)
# ---------------------------------------------------------------------------
def load_ltspice_raw(raw_path: str | Path) -> dict[str, Any]:
    """Parse an LTspice `.raw` AC/transient output file into `{x_name, var_names, data, is_complex}`."""
    import numpy as np

    path = Path(raw_path).expanduser().resolve()
    blob = path.read_bytes()

    # Detect UTF-16LE header (LTspice XVII / LTspice 24 default on Windows)
    is_utf16 = b"B\x00i\x00n\x00a\x00r\x00y\x00:\x00" in blob[:65536] or b"V\x00a\x00l\x00u\x00e\x00s\x00:\x00" in blob[:65536]
    is_ascii_data = False
    if is_utf16:
        marker_bin = b"B\x00i\x00n\x00a\x00r\x00y\x00:\x00\n\x00"
        marker_val = b"V\x00a\x00l\x00u\x00e\x00s\x00:\x00\n\x00"
        idx = blob.find(marker_bin)
        if idx >= 0:
            header = blob[:idx].decode("utf-16-le", errors="replace")
            payload = blob[idx + len(marker_bin) :]
        else:
            idx = blob.find(marker_val)
            if idx < 0:
                raise ValueError(f"Unrecognized LTspice UTF-16 .raw format: {path}")
            header = blob[:idx].decode("utf-16-le", errors="replace")
            payload = blob[idx + len(marker_val) :]
            is_ascii_data = True
    else:
        idx = blob.find(b"Binary:\n")
        if idx >= 0:
            header = blob[:idx].decode("latin1", errors="replace")
            payload = blob[idx + len(b"Binary:\n") :]
        else:
            idx = blob.find(b"Values:\n")
            if idx < 0:
                raise ValueError(f"No Binary:/Values: marker found in LTspice .raw: {path}")
            header = blob[:idx].decode("latin1", errors="replace")
            payload = blob[idx + len(b"Values:\n") :]
            is_ascii_data = True

    nvars_m = re.search(r"No\.\s*Variables:\s*(\d+)", header)
    npts_m = re.search(r"No\.\s*Points:\s*(\d+)", header)
    flags_m = re.search(r"^Flags:\s*(.*)$", header, re.M)
    if not nvars_m or not npts_m:
        raise ValueError(f"Malformed LTspice .raw header in {path}")
    n_vars = int(nvars_m.group(1))
    n_pts = int(npts_m.group(1))
    flags = [f.strip().lower() for f in (flags_m.group(1) if flags_m else "").split()]
    is_complex = "complex" in flags

    var_names: list[str] = []
    if "Variables:" in header:
        for line in header.split("Variables:", 1)[1].splitlines():
            m = re.match(r"^\s*(\d+)\s+(\S+)", line)
            if m:
                var_names.append(m.group(2).lower())

    out: dict[str, np.ndarray] = {}
    if is_ascii_data:
        text_vals = payload.decode("utf-16-le" if is_utf16 else "latin1", errors="replace")
        cols: list[list[Any]] = [[] for _ in range(n_vars)]
        cur_var = 0
        for line in text_vals.splitlines():
            s = line.strip()
            if not s:
                continue
            if cur_var == 0:
                parts = s.split(None, 1)
                val_s = parts[1] if len(parts) > 1 else parts[0]
            else:
                val_s = s
            if "," in val_s:
                re_s, im_s = val_s.split(",", 1)
                cols[cur_var].append(complex(float(re_s), float(im_s)))
            else:
                cols[cur_var].append(float(val_s))
            cur_var = (cur_var + 1) % n_vars
        for i, vn in enumerate(var_names):
            arr = np.array(cols[i])
            out[vn] = arr.real if i == 0 else arr
    elif is_complex:
        # LTspice complex .raw stores every variable (including frequency) as complex128 (<c16)
        bpp = len(payload) // max(1, n_pts)
        if bpp == n_vars * 16:
            arr = np.frombuffer(payload, dtype="<c16", count=n_pts * n_vars).reshape((n_pts, n_vars))
            out[var_names[0]] = arr[:, 0].real
            for i in range(1, n_vars):
                out[var_names[i]] = arr[:, i]
        elif bpp == 8 + (n_vars - 1) * 16:
            dt = np.dtype([(var_names[0], "<f8")] + [(v, "<c16") for v in var_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: np.array(rec[k], copy=False) for k in dt.names}
        else:
            raise ValueError(f"Unsupported LTspice complex record size: {bpp} bytes/pt for {n_vars} vars")
    else:
        bpp = len(payload) // max(1, n_pts)
        if bpp == n_vars * 8:
            arr = np.frombuffer(payload, dtype="<f8", count=n_pts * n_vars).reshape((n_pts, n_vars))
            for i, vn in enumerate(var_names):
                out[vn] = arr[:, i]
        elif bpp == 8 + (n_vars - 1) * 4:
            dt = np.dtype([(var_names[0], "<f8")] + [(v, "<f4") for v in var_names[1:]])
            rec = np.frombuffer(payload, dtype=dt, count=n_pts)
            out = {k: np.array(rec[k], dtype="<f8") for k in dt.names}
        else:
            raise ValueError(f"Unsupported LTspice real record size: {bpp} bytes/pt for {n_vars} vars")

    return {
        "path": str(path),
        "is_complex": is_complex,
        "x_name": var_names[0] if var_names else "",
        "var_names": var_names,
        "data": out,
    }


# ---------------------------------------------------------------------------
# Analytical RLC Preview (when no simulator is configured)
# ---------------------------------------------------------------------------
def _compute_analytical_pdn_curve(
    caps_info: list[dict[str, Any]],
    *,
    source_resistance_ohm: float,
    source_inductance_nh: float,
    c_plane_pf: float,
    f_start_hz: float,
    f_stop_hz: float,
    n_pts: int = 240,
) -> tuple[Any, Any]:
    import numpy as np

    freqs = np.geomspace(max(f_start_hz, 1.0), max(f_stop_hz, f_start_hz * 10.0), n_pts)
    w = 2.0 * np.pi * freqs
    y_tot = 1.0 / (source_resistance_ohm + 1j * w * source_inductance_nh * 1e-9)
    y_tot = y_tot + 1j * w * (c_plane_pf * 1e-12)
    for c in caps_info:
        l_h = c["l_mount_total_nh"] * 1e-9
        r_ohm = max(c["esr_ohm"], 1e-4)
        c_f = max(c["c_eff_uf"] * 1e-6, 1e-14)
        z_branch = r_ohm + 1j * (w * l_h - 1.0 / (w * c_f))
        y_tot = y_tot + 1.0 / z_branch
    z_mag = np.abs(1.0 / y_tot)
    return freqs, z_mag


def _extract_schematic_mpns(pcb_path: Path) -> dict[str, str]:
    """Best-effort MPN lookup from sibling `.kicad_sch` files when PCB footprints lack MPN."""
    mpns: dict[str, str] = {}
    proj_dir = pcb_path.parent
    try:
        from tools.kicad_common.sexp import children, parse, value
    except Exception:
        return mpns
    for sch in sorted(proj_dir.glob("*.kicad_sch"))[:25]:
        try:
            ast_root = parse(sch.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for sym in children(ast_root, "symbol"):
            ref = ""
            mpn = ""
            for prop in children(sym, "property"):
                if len(prop) >= 3:
                    k = value(prop[1])
                    v = value(prop[2]).strip()
                    if k == "Reference":
                        ref = v
                    elif k in ("MPN", "Mfr_PN", "Manufacturer_Part_Number", "PartNumber"):
                        mpn = v
            if ref and mpn and ref not in mpns:
                mpns[ref] = mpn
    return mpns


def _summarize_z_curve(
    freqs: Any,
    z_mag: Any,
    target_impedance_ohm: float,
) -> dict[str, Any]:
    import numpy as np

    if len(freqs) == 0 or len(z_mag) == 0:
        return {
            "max_z_pdn_ohm": None,
            "max_z_freq_mhz": None,
            "passes_target_z": False,
            "top_resonance_peaks": [],
            "freqs_hz": [],
            "z_mag_ohm": [],
        }
    idx_max = int(np.argmax(z_mag))
    max_z = float(z_mag[idx_max])
    f_max = float(freqs[idx_max])
    peaks: list[dict[str, Any]] = []
    for k in range(2, len(z_mag) - 2):
        if z_mag[k] > z_mag[k - 1] and z_mag[k] >= z_mag[k + 1] and z_mag[k] > target_impedance_ohm * 0.5:
            peaks.append({"freq_mhz": round(float(freqs[k]) / 1e6, 3), "z_ohm": round(float(z_mag[k]), 4)})
    peaks.sort(key=lambda pk: -pk["z_ohm"])

    # Downsample to <= 400 points for compact JSON / fast GUI plotting
    step = max(1, len(freqs) // 400)
    return {
        "max_z_pdn_ohm": round(max_z, 4),
        "max_z_freq_mhz": round(f_max / 1e6, 3),
        "passes_target_z": max_z <= target_impedance_ohm,
        "top_resonance_peaks": peaks[:5],
        "freqs_hz": [round(float(x), 2) for x in freqs[::step]],
        "z_mag_ohm": [round(float(z), 6) for z in z_mag[::step]],
    }


def sim_pdn_from_placement(
    pcb_path: str | Path,
    rail_net: str,
    target_ic_ref: str,
    *,
    target_impedance_ohm: float = 0.5,
    source_inductance_nh: float = 15.0,
    source_resistance_ohm: float = 0.08,
    f_start_hz: float = 1e3,
    f_stop_hz: float = 500e6,
    trace_width_mm: float = 0.30,
    via_drill_mm: float = 0.30,
    ref_gnd_layer: str = "In1.Cu",
    out_cir: str | Path | None = None,
    run_qspice: bool = True,
    simulator: str = "auto",
    custom_qspice_path: str | Path | None = None,
    custom_ltspice_path: str | Path | None = None,
    vendor_model_dirs: list[str | Path] | None = None,
    mpn_model_map: dict[str, str] | None = None,
    plot_png: str | Path | None = None,
) -> dict[str, Any]:
    """Extract PDN parasitics, resolve Tier-A Vendor SPICE vs Tier-B RLC models, emit `.cir`,
    and optionally run AC impedance sweep in QSPICE or LTspice (never KiCad's ngspice).
    """
    pcb_p = Path(pcb_path).expanduser().resolve()
    rich = extract_rich_board(pcb_p)
    hdr = parse_pcb_header(pcb_p)
    stackup_layers = hdr.get("stackup", {}).get("layers", [])

    fp_by_ref = {fp["ref"]: fp for fp in rich["footprints"]}
    if target_ic_ref not in fp_by_ref:
        raise ValueError(f"Target IC '{target_ic_ref}' not found in {pcb_p}")
    ic_fp = fp_by_ref[target_ic_ref]
    ic_pwr_pads = [p for p in ic_fp.get("pads", []) if p.get("net") == rail_net]
    if not ic_pwr_pads:
        raise ValueError(f"Target IC '{target_ic_ref}' has no pads on rail '{rail_net}'.")

    h_prepreg_mm = 0.10
    l_per_mm_nh = 0.45
    er_stack = 4.2
    if stackup_layers:
        try:
            geom = _extract_layer_geometry(stackup_layers, "F.Cu", ref_gnd_layer)
            h_prepreg_mm = geom["h_mm"]
            er_stack = geom["er"]
            z0, er_eff = microstrip_z0(
                trace_width_mm,
                h_prepreg_mm,
                geom["t_cu_mm"],
                er_stack,
                geom["solder_mask_mm"],
                geom["solder_mask_er"] or 3.5,
            )
            l_per_mm_nh = z0 * math.sqrt(max(er_eff, 1.0)) / _C0_MM_PER_NS
        except Exception:
            pass

    l_via_top_nh = via_inductance_nh(h_prepreg_mm, via_drill_mm)
    board_thick = hdr.get("board_thickness_mm") or 1.6
    l_via_bot_nh = via_inductance_nh(max(0.2, board_thick - h_prepreg_mm), via_drill_mm)

    # Scan local vendor SPICE model folders (plus auto-detect sibling simulation/models if present)
    effective_model_dirs: list[Path] = []
    if vendor_model_dirs:
        effective_model_dirs.extend(Path(d) for d in vendor_model_dirs)
    auto_models = pcb_p.parent.parent / "simulation" / "models"
    if auto_models.is_dir() and auto_models not in effective_model_dirs:
        effective_model_dirs.append(auto_models)
    model_index = scan_vendor_spice_models(effective_model_dirs)

    # Enrich footprint MPNs from sibling schematics if missing
    sch_mpns: dict[str, str] = {}
    if model_index:
        sch_mpns = _extract_schematic_mpns(pcb_p)

    rail_v = infer_rail_voltage(rail_net)

    caps_info: list[dict[str, Any]] = []
    for fp in rich["footprints"]:
        is_decap, rnet = _is_decoupling_cap(fp)
        if not is_decap or rnet != rail_net:
            continue
        c_nom = parse_capacitance_f(fp["value"])
        if c_nom is None:
            continue
        pkg = infer_package_code(fp["fp_id"])
        esl_pkg, esr_pkg, bias_keep = MLCC_PKG_PARASITICS[pkg]
        if c_nom >= 4.7e-6:
            bias_keep *= 0.78
            esr_pkg *= 0.7
        c_eff = c_nom * bias_keep

        pwr_pad = next((p for p in fp["pads"] if p.get("net") == rail_net), fp["pads"][0])
        nearest_ic_pad = min(
            ic_pwr_pads,
            key=lambda ip: math.hypot(ip["x"] - pwr_pad["x"], ip["y"] - pwr_pad["y"]),
        )
        dist_mm = math.hypot(nearest_ic_pad["x"] - pwr_pad["x"], nearest_ic_pad["y"] - pwr_pad["y"])
        l_via_pair = 2.0 * (l_via_top_nh if fp["layer"] == "F.Cu" else l_via_bot_nh)
        l_board_mount_nh = l_via_pair + l_per_mm_nh * dist_mm
        l_mount_nh = esl_pkg + l_board_mount_nh
        srf_mhz = 1.0 / (2.0 * math.pi * math.sqrt(max(l_mount_nh * 1e-9 * c_eff, 1e-30))) / 1e6

        mpn = (fp.get("mpn") or sch_mpns.get(fp["ref"]) or "").strip()
        vmodel = match_vendor_model(mpn, rail_v, model_index, mpn_model_map)

        caps_info.append(
            {
                "ref": fp["ref"],
                "value": fp["value"],
                "mpn": mpn,
                "package": pkg,
                "layer": fp["layer"],
                "x": fp["x"],
                "y": fp["y"],
                "c_nom_uf": round(c_nom * 1e6, 4),
                "c_eff_uf": round(c_eff * 1e6, 4),
                "dist_to_ic_pin_mm": round(dist_mm, 3),
                "target_ic_pin": nearest_ic_pad["num"],
                "esl_pkg_nh": esl_pkg,
                "l_board_mount_nh": round(l_board_mount_nh, 3),
                "l_mount_total_nh": round(l_mount_nh, 3),
                "esr_ohm": round(esr_pkg, 4),
                "srf_mhz": round(srf_mhz, 2),
                "model_source": "[Vendor SPICE]" if vmodel else "[Est. RLC]",
                "vendor_subckt": vmodel["subckt"] if vmodel else None,
                "vendor_model_file": vmodel["file"] if vmodel else None,
                "vendor_dc_bias_v": vmodel["dc_bias_v"] if vmodel else None,
            }
        )

    caps_info.sort(key=lambda c: c["dist_to_ic_pin_mm"])

    bb = rich.get("board_bbox_mm")
    area_mm2 = ((bb[2] - bb[0]) * (bb[3] - bb[1]) * 0.15) if bb else 400.0
    eps0_pf_per_mm = 8.854e-3
    c_plane_pf = eps0_pf_per_mm * er_stack * area_mm2 / max(h_prepreg_mm, 0.05)

    # Generate SPICE `.cir` compatible with both QSPICE and LTspice
    included_files: list[str] = []
    for c in caps_info:
        mf = c.get("vendor_model_file")
        if mf and mf not in included_files:
            included_files.append(mf)

    cir_lines = [
        f"* Auto-extracted PDN AC Impedance Model: {rail_net} @ {target_ic_ref}",
        f"* Stackup: h={h_prepreg_mm:.4f}mm, Er={er_stack:.2f}, L'={l_per_mm_nh:.3f}nH/mm, L_via_top={l_via_top_nh:.3f}nH",
        f"* Vendor SPICE matched: {sum(1 for c in caps_info if c['model_source'] == '[Vendor SPICE]')}/{len(caps_info)} caps",
        "",
    ]
    for inc in included_files:
        cir_lines.append(f'.include "{inc}"')
    if included_files:
        cir_lines.append("")

    cir_lines.extend([
        "* 1A AC current injection at IC VDD pin -> |V(vdd_ic)| == |Z_PDN(f)| in Ohms",
        "I_EXC 0 vdd_ic AC 1",
        "",
        "* Upstream regulator / power plane feed impedance",
        f"R_SRC vdd_ic n_src {source_resistance_ohm:.4f}",
        f"L_SRC n_src 0 {source_inductance_nh:.3f}n",
        "",
        f"* Local power-GND plane cavity capacitance (~{area_mm2:.0f} mm^2)",
        f"C_PLANE vdd_ic 0 {c_plane_pf:.2f}p",
        "",
        "* Decoupling capacitors (Tier A Vendor SPICE or Tier B Package-Class RLC)",
    ])

    for idx, c in enumerate(caps_info, start=1):
        n1 = f"n_c{idx}_a"
        n2 = f"n_c{idx}_b"
        if c["model_source"] == "[Vendor SPICE]" and c["vendor_subckt"]:
            cir_lines.append(
                f"* {c['ref']} {c['model_source']} MPN={c['mpn']} ({c['vendor_subckt']}, d={c['dist_to_ic_pin_mm']}mm, L_mnt={c['l_board_mount_nh']}nH)"
            )
            cir_lines.append(f"L_{c['ref']} vdd_ic {n1} {max(c['l_board_mount_nh'], 0.05):.4f}n")
            cir_lines.append(f"X_{c['ref']} {n1} 0 {c['vendor_subckt']}")
        else:
            cir_lines.append(
                f"* {c['ref']} {c['model_source']} ({c['value']}, {c['package']}, d={c['dist_to_ic_pin_mm']}mm -> L_tot={c['l_mount_total_nh']}nH, SRF={c['srf_mhz']}MHz)"
            )
            cir_lines.append(f"L_{c['ref']} vdd_ic {n1} {c['l_mount_total_nh']:.4f}n")
            cir_lines.append(f"R_{c['ref']} {n1} {n2} {c['esr_ohm']:.4f}")
            cir_lines.append(f"C_{c['ref']} {n2} 0 {c['c_eff_uf']:.6f}u")

    cir_lines.extend([
        "",
        f".ac dec 80 {f_start_hz:.1f} {f_stop_hz:.1f}",
        ".end",
    ])

    if out_cir is None:
        safe_rail = re.sub(r"[^A-Za-z0-9_]+", "_", rail_net).strip("_") or "rail"
        cir_path = get_author_scratch_dir("pdn_sim") / f"pdn_{target_ic_ref}_{safe_rail}.cir"
    else:
        cir_path = Path(out_cir).expanduser().resolve()
        cir_path.parent.mkdir(parents=True, exist_ok=True)
    cir_path.write_text("\n".join(cir_lines) + "\n", encoding="utf-8")

    # Always compute analytical RLC preview so UI has curve even if simulator is offline
    a_freqs, a_z = _compute_analytical_pdn_curve(
        caps_info,
        source_resistance_ohm=source_resistance_ohm,
        source_inductance_nh=source_inductance_nh,
        c_plane_pf=c_plane_pf,
        f_start_hz=f_start_hz,
        f_stop_hz=f_stop_hz,
    )
    analytical_summary = _summarize_z_curve(a_freqs, a_z, target_impedance_ohm)

    warnings: list[str] = []
    for c in caps_info:
        if c["dist_to_ic_pin_mm"] > 6.0 and c["c_nom_uf"] <= 0.22:
            warnings.append(
                f"High-frequency bypass {c['ref']} ({c['value']}) is {c['dist_to_ic_pin_mm']} mm from "
                f"{target_ic_ref}.{c['target_ic_pin']} (L_mount={c['l_mount_total_nh']} nH); tighten placement radius."
            )

    sims = detect_simulators(custom_qspice_path, custom_ltspice_path)
    chosen_engine = None
    if run_qspice and simulator.lower() != "none":
        if simulator.lower() == "auto":
            chosen_engine = sims["preferred"]
        elif simulator.lower() in ("qspice", "ltspice") and sims[simulator.lower()]["found"]:
            chosen_engine = simulator.lower()

    sim_result: dict[str, Any] = {
        "ran_qspice": False,
        "ran_simulator": False,
        "engine": chosen_engine,
        "detected_simulators": sims,
    }

    if chosen_engine == "qspice":
        try:
            import numpy as np
            from tools.qspice_mcp.analysis import plot_waveforms
            from tools.qspice_mcp.qraw import load_qraw

            q_exe = sims["qspice"]["cli_path"]
            qraw_path = cir_path.with_suffix(".qraw")
            log_path = cir_path.with_suffix(".log")
            for stale in (qraw_path, log_path):
                if stale.exists():
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            proc = subprocess.run(
                [q_exe, "-o", str(log_path), str(cir_path)],
                cwd=str(cir_path.parent),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0 and qraw_path.is_file():
                qdata = load_qraw(qraw_path)
                freqs = np.real(qdata.data[qdata.x_name])
                sig_name = qdata.resolve_signal("vdd_ic")
                z_mag = np.abs(qdata.data[sig_name])
                curve = _summarize_z_curve(freqs, z_mag, target_impedance_ohm)
                png_out = None
                if plot_png is not None:
                    p_res = plot_waveforms(
                        str(qraw_path),
                        signals=[sig_name],
                        out_png=str(plot_png),
                        title=f"PDN Z(f): {rail_net} @ {target_ic_ref} (max {curve['max_z_pdn_ohm']:.3f} Ohm @ {curve['max_z_freq_mhz']:.2f} MHz)",
                    )
                    png_out = p_res.get("png_path")
                if curve["max_z_pdn_ohm"] and curve["max_z_pdn_ohm"] > target_impedance_ohm:
                    warnings.append(
                        f"Peak Z_PDN = {curve['max_z_pdn_ohm']:.3f} Ohm at {curve['max_z_freq_mhz']:.2f} MHz exceeds target {target_impedance_ohm} Ohm."
                    )
                sim_result.update(
                    {
                        "ran_qspice": True,
                        "ran_simulator": True,
                        "engine": "qspice",
                        "raw_path": str(qraw_path),
                        "qraw_path": str(qraw_path),
                        "plot_png": png_out,
                        **curve,
                    }
                )
            else:
                sim_result["error"] = (proc.stderr or proc.stdout or f"QSPICE exited {proc.returncode}")[:400]
        except Exception as exc:
            sim_result["error"] = str(exc)

    elif chosen_engine == "ltspice":
        try:
            import numpy as np

            lt_exe = sims["ltspice"]["cli_path"]
            raw_path = cir_path.with_suffix(".raw")
            proc = subprocess.run(
                [lt_exe, "-b", str(cir_path)],
                cwd=str(cir_path.parent),
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            if proc.returncode == 0 and raw_path.is_file():
                ldata = load_ltspice_raw(raw_path)
                freqs = np.real(ldata["data"][ldata["x_name"]])
                sig_key = "v(vdd_ic)" if "v(vdd_ic)" in ldata["data"] else next(
                    (k for k in ldata["data"] if "vdd_ic" in k), ""
                )
                if not sig_key:
                    raise KeyError("Signal v(vdd_ic) not found in LTspice .raw")
                z_mag = np.abs(ldata["data"][sig_key])
                curve = _summarize_z_curve(freqs, z_mag, target_impedance_ohm)
                if curve["max_z_pdn_ohm"] and curve["max_z_pdn_ohm"] > target_impedance_ohm:
                    warnings.append(
                        f"Peak Z_PDN = {curve['max_z_pdn_ohm']:.3f} Ohm at {curve['max_z_freq_mhz']:.2f} MHz exceeds target {target_impedance_ohm} Ohm."
                    )
                sim_result.update(
                    {
                        "ran_qspice": False,
                        "ran_simulator": True,
                        "engine": "ltspice",
                        "raw_path": str(raw_path),
                        **curve,
                    }
                )
            else:
                sim_result["error"] = (proc.stderr or proc.stdout or f"LTspice exited {proc.returncode}")[:400]
        except Exception as exc:
            sim_result["error"] = str(exc)
    elif run_qspice and simulator.lower() != "none":
        sim_result["note"] = "Neither QSPICE nor LTspice found; static parasitics, analytical preview, and `.cir` testbench generated."

    return {
        "ok": True,
        "rail_net": rail_net,
        "rail_voltage_v": rail_v,
        "target_ic": target_ic_ref,
        "target_impedance_ohm": target_impedance_ohm,
        "stackup_params": {
            "h_prepreg_mm": round(h_prepreg_mm, 4),
            "er": round(er_stack, 3),
            "l_per_mm_nh": round(l_per_mm_nh, 4),
            "l_via_top_nh": round(l_via_top_nh, 4),
            "l_via_bot_nh": round(l_via_bot_nh, 4),
            "c_plane_pf": round(c_plane_pf, 1),
        },
        "decoupling_cap_count": len(caps_info),
        "vendor_spice_count": sum(1 for c in caps_info if c["model_source"] == "[Vendor SPICE]"),
        "est_rlc_count": sum(1 for c in caps_info if c["model_source"] == "[Est. RLC]"),
        "capacitors": caps_info,
        "cir_path": str(cir_path),
        "qspice": sim_result,
        "simulation": sim_result,
        "analytical_preview": analytical_summary,
        "warnings": warnings,
    }
