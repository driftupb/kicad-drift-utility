"""Stages 4 & 5: Tier-1 Decoupling Fanout & Power Planes, Rule-of-Thumb QSPICE PDN
Verification, and Headless FreeRouting Specctra DSN/SES Bridge.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from tools.kicad_pcb_mcp.impedance import _extract_layer_geometry, microstrip_z0
from tools.kicad_pcb_mcp.sexp_parser import parse_pcb_header

from .clustering import _is_decoupling_cap, _is_gnd_net, _ref_prefix
from .pcbnew_ops import apply_board_ops, extract_rich_board, get_author_scratch_dir

_C0_MM_PER_NS = 299.792458  # Speed of light in mm/ns

# Typical MLCC package ESL (nH), ESR (Ohm), and nominal DC-bias retention factor
_MLCC_PKG_PARASITICS: dict[str, tuple[float, float, float]] = {
    "0201": (0.35, 0.080, 0.55),
    "0402": (0.45, 0.035, 0.65),
    "0603": (0.65, 0.025, 0.72),
    "0805": (0.85, 0.018, 0.78),
    "1206": (1.10, 0.012, 0.85),
    "1210": (1.30, 0.010, 0.88),
}


def _parse_capacitance_f(val_str: str) -> float | None:
    """Parse common capacitor value strings (`100n`, `10uF`, `4.7u`, `47p`, `0.1uF`) into Farads."""
    if not val_str:
        return None
    s = val_str.strip().replace(",", ".")
    # Match the leading value only. In IEC notation the multiplier is the decimal point.
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([pnuµμm]?)(\d*)[fF]?(?=\s|$)", s, re.I)
    if not m:
        return None
    number, unit, fraction = m.groups()
    if fraction and (not unit or "." in number):
        return None
    num = float(number + ("." + fraction if fraction else ""))
    val = num * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "μ": 1e-6,
                 "m": 1e-3, "": 1e-6}[unit.casefold()]
    return val if 1e-13 <= val <= 1e-1 else None


def _infer_package_code(fp_id: str) -> str:
    for code in ("0201", "0402", "0603", "0805", "1206", "1210"):
        if code in (fp_id or ""):
            return code
    return "0603"


def _via_inductance_nh(height_mm: float, drill_mm: float = 0.30) -> float:
    """Goldfarb & Pucel / Bogatin via inductance approximation in nH."""
    h = max(height_mm, 0.05)
    d = max(drill_mm, 0.10)
    return 0.2 * h * (math.log((4.0 * h) / d) + 1.0)


# ---------------------------------------------------------------------------
# Stage 4A: Deterministic Tier-1 Decoupling Fanout, Planes & Via Stitch Undoer
# Delegated to `tools.kicad_toolkit_core` (single source of truth for MCP + GUI)
# ---------------------------------------------------------------------------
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
    """Smart Tier-1 decoupling fanout & planes with plane auto-detection and already-routed skip."""
    from tools.kicad_toolkit_core.decoupling import add_decoupling_fanout_and_planes as _core_fanout

    return _core_fanout(
        pcb_path=pcb_path,
        output_pcb=output_pcb,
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
        fill_zones=fill_zones,
        include_plane_probes=include_plane_probes,
        auto_detect_planes=auto_detect_planes,
        skip_already_connected=skip_already_connected,
        nearby_via_radius_mm=nearby_via_radius_mm,
        dry_run=dry_run,
        force=force,
    )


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
    """Detect and safely remove pure zone-to-zone stitching vias (zero connected tracks/arcs)."""
    from tools.kicad_toolkit_core.via_stitch import remove_stitching_vias as _core_remove_stitch

    return _core_remove_stitch(
        pcb_path=pcb_path,
        target_nets=target_nets,
        output_pcb=output_pcb,
        dry_run=dry_run,
        protect_locked=protect_locked,
        protect_thermal_pad_vias=protect_thermal_pad_vias,
        protect_decoupling_radius_mm=protect_decoupling_radius_mm,
        selected_via_uuids=selected_via_uuids,
        scope_bbox_mm=scope_bbox_mm,
        scope_polygon_mm=scope_polygon_mm,
        exclude_via_uuids=exclude_via_uuids,
        refill_zones=refill_zones,
        force=force,
    )


# ---------------------------------------------------------------------------
# Stage 4B: Parasitic PDN Extraction & QSPICE / LTspice AC Sweep
# ---------------------------------------------------------------------------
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
    """Extract PDN parasitics, resolve vendor SPICE vs RLC models, emit `.cir`, and run QSPICE/LTspice."""
    from tools.kicad_toolkit_core.pdn_sim import sim_pdn_from_placement as _core_sim_pdn

    return _core_sim_pdn(
        pcb_path=pcb_path,
        rail_net=rail_net,
        target_ic_ref=target_ic_ref,
        target_impedance_ohm=target_impedance_ohm,
        source_inductance_nh=source_inductance_nh,
        source_resistance_ohm=source_resistance_ohm,
        f_start_hz=f_start_hz,
        f_stop_hz=f_stop_hz,
        trace_width_mm=trace_width_mm,
        via_drill_mm=via_drill_mm,
        ref_gnd_layer=ref_gnd_layer,
        out_cir=out_cir,
        run_qspice=run_qspice,
        simulator=simulator,
        custom_qspice_path=custom_qspice_path,
        custom_ltspice_path=custom_ltspice_path,
        vendor_model_dirs=vendor_model_dirs,
        mpn_model_map=mpn_model_map,
        plot_png=plot_png,
    )


# ---------------------------------------------------------------------------
# Stage 5: Headless FreeRouting Specctra DSN/SES Bridge
# ---------------------------------------------------------------------------
def find_freerouting_jar(explicit_path: str | None = None) -> str | None:
    if explicit_path is not None:
        p = Path(explicit_path)
        return str(p.resolve()) if p.is_file() else None
    env_jar = os.environ.get("FREEROUTING_JAR")
    if env_jar and Path(env_jar).is_file():
        return str(Path(env_jar).resolve())
    candidates = [
        Path.home() / "Documents" / "KiCad" / "10.0" / "3rdparty" / "plugins" / "app_freerouting_kicad-plugin" / "freerouting.jar",
        Path.home() / "Documents" / "KiCad" / "9.0" / "3rdparty" / "plugins" / "app_freerouting_kicad-plugin" / "freerouting.jar",
        Path("C:/Tools/freerouting/freerouting.jar"),
        Path("C:/Program Files/freerouting/freerouting.jar"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    # Also scan KiCad 3rdparty plugins for versioned freerouting-*.jar
    for kver in ("10.0", "9.0", "8.0"):
        pdir = Path.home() / "Documents" / "KiCad" / kver / "3rdparty" / "plugins"
        if pdir.is_dir():
            for hit in pdir.rglob("freerouting*.jar"):
                return str(hit)
    return None


def find_java_exe() -> str | None:
    """Locate the newest available `java.exe` (preferring highest Eclipse Adoptium JRE/JDK over older PATH shims)."""
    adoptium = Path("C:/Program Files/Eclipse Adoptium")
    if adoptium.is_dir():
        cands = sorted(adoptium.glob("*/bin/java.exe"), reverse=True)
        for c in cands:
            if c.is_file():
                return str(c)
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        jh = Path(java_home) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if jh.is_file():
            return str(jh)
    return shutil.which("java")


def run_freerouting(
    pcb_path: str | Path,
    *,
    output_pcb: str | Path | None = None,
    dsn_path: str | Path | None = None,
    freerouting_jar: str | None = None,
    max_passes: int = 20,
    timeout_s: int = 300,
    fill_zones_after: bool = True,
    run_drc: bool = True,
) -> dict[str, Any]:
    """Export `.dsn` from `.kicad_pcb` (respecting locked Tier-1 tracks/vias), invoke FreeRouting
    headlessly if installed, import `.ses`, refill copper zones, and run `kicad-cli pcb drc`.
    """
    t0 = time.perf_counter()
    src = Path(pcb_path).expanduser().resolve()
    scratch = get_author_scratch_dir("freerouting")
    dsn = Path(dsn_path).expanduser().resolve() if dsn_path else (scratch / f"{src.stem}.dsn")
    ses = dsn.with_suffix(".ses")
    out_board = Path(output_pcb).expanduser().resolve() if output_pcb else (scratch / f"{src.stem}_routed.kicad_pcb")

    # 1. Export Specctra DSN via KiCad 10 pcbnew
    exp_res = apply_board_ops(src, {"export_dsn": str(dsn)}, output_pcb=out_board)
    if not dsn.is_file():
        return {"ok": False, "error": "KiCad pcbnew ExportSpecctraDSN did not produce a .dsn file.", "export_summary": exp_res}

    jar = find_freerouting_jar(freerouting_jar)
    java_exe = find_java_exe()
    cmd_hint = f'java -jar freerouting.jar -de "{dsn}" -do "{ses}" -mp {max_passes} --gui.enabled=false'

    if not jar or not java_exe:
        return {
            "ok": True,
            "routed": False,
            "dsn_path": str(dsn),
            "dsn_size_bytes": dsn.stat().st_size,
            "freerouting_jar_found": bool(jar),
            "java_found": bool(java_exe),
            "note": (
                "Specctra `.dsn` exported cleanly! Install FreeRouting (`FREEROUTING_JAR` env var or KiCad "
                "PCM plugin) to execute headless routing automatically."
            ),
            "command_hint": cmd_hint,
            "runtime_s": round(time.perf_counter() - t0, 3),
        }

    # 2. Execute FreeRouting CLI headlessly
    proc = subprocess.run(
        [java_exe, "-jar", jar, "-de", str(dsn), "-do", str(ses), "-mp", str(max_passes)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0 or not ses.is_file():
        return {
            "ok": False,
            "routed": False,
            "dsn_path": str(dsn),
            "returncode": proc.returncode,
            "stderr_tail": (proc.stderr or proc.stdout or "")[-800:],
            "runtime_s": round(time.perf_counter() - t0, 3),
        }

    # 3. Import .ses back into out_board + refill zones
    imp_res = apply_board_ops(
        out_board,
        {"import_ses": str(ses), "fill_zones_after_ses": fill_zones_after},
        output_pcb=out_board,
    )

    drc_summary = None
    if run_drc:
        from tools.kicad_pcb_mcp.cli_tools import run_drc_summary

        drc_summary = run_drc_summary(str(out_board))

    return {
        "ok": True,
        "routed": True,
        "dsn_path": str(dsn),
        "ses_path": str(ses),
        "output_pcb": imp_res["output_pcb"],
        "import_summary": imp_res["summary"],
        "drc": drc_summary.get("summary") if isinstance(drc_summary, dict) else None,
        "runtime_s": round(time.perf_counter() - t0, 3),
    }
