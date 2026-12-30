"""Standalone core verification tests (no external repo fixtures required)."""

from __future__ import annotations

from pathlib import Path

from tools.kicad_pcb_author_mcp.pcbnew_ops import apply_board_ops, extract_rich_board
from tools.kicad_toolkit_core.decoupling import add_decoupling_fanout_and_planes
from tools.kicad_toolkit_core.lib_3d_fix import convert_3d_links_to_kiprjmod
from tools.kicad_toolkit_core.pcb_ipc import OVERLAY_GROUP_NAME, MockIpcBoard, OverlayMarker, PcbIpcClient
from tools.kicad_toolkit_core.pdn_sim import detect_simulators, sim_pdn_from_placement
from tools.kicad_toolkit_core.sch_badges import (
    SchematicBadgeSpec,
    clear_all_badges,
    dismiss_badge,
    inject_badges,
    list_active_badges,
)
from tools.kicad_toolkit_core.via_stitch import remove_stitching_vias

_SYNTH_PCB_2L = """(kicad_pcb
  (version 20241229)
  (generator "pytest")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
    (37 "F.SilkS" user)
    (46 "F.CrtYd" user)
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "+3V3")
  (gr_rect (start 0 0) (end 40 30) (stroke (width 0.15) (type solid)) (fill none) (layer "Edge.Cuts"))
  (footprint "Package_QFP:LQFP-32"
    (layer "F.Cu")
    (at 20 15)
    (property "Reference" "U1" (at 0 -4 0) (layer "F.SilkS"))
    (property "Value" "MCU" (at 0 4 0) (layer "F.Fab"))
    (pad "1" smd rect (at -3 0) (size 0.8 0.5) (layers "F.Cu" "F.Mask") (net 2 "+3V3"))
    (pad "2" smd rect (at -3 1) (size 0.8 0.5) (layers "F.Cu" "F.Mask") (net 1 "GND"))
  )
  (footprint "Capacitor_SMD:C_0603"
    (layer "F.Cu")
    (at 10 15)
    (property "Reference" "C1" (at 0 -2 0) (layer "F.SilkS"))
    (property "Value" "100nF" (at 0 2 0) (layer "F.Fab"))
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu" "F.Mask") (net 2 "+3V3"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu" "F.Mask") (net 1 "GND"))
  )
)
"""

_SYNTH_SCH = """(kicad_sch
  (version 20231120)
  (generator "eeschema")
  (uuid "11111111-1111-1111-1111-111111111111")
  (paper "A4")
  (lib_symbols)
  (sheet_instances
    (path "/" (page "1"))
  )
)
"""


def test_via_stitch_and_smart_fanout_and_pdn_standalone(tmp_path: Path) -> None:
    pcb = tmp_path / "board.kicad_pcb"
    pcb.write_text(_SYNTH_PCB_2L, encoding="utf-8")

    # 2L fanout auto-skips PWR plane and fans out GND only
    fanned = tmp_path / "fanned.kicad_pcb"
    r_fan = add_decoupling_fanout_and_planes(pcb, output_pcb=fanned)
    assert r_fan["ok"]
    assert r_fan["plane_detection"]["has_pwr_plane"] is False
    assert r_fan["vias_by_net"].get("GND") == 1
    assert r_fan["vias_by_net"].get("+3V3", 0) == 0

    # Add 2 pure GND stitching vias + 1 locked stitching via and remove only unlocked stitching vias
    stitched = tmp_path / "stitched.kicad_pcb"
    apply_board_ops(
        fanned,
        {
            "vias": [
                {"x": 4.0, "y": 4.0, "size_mm": 0.6, "drill_mm": 0.3, "net": "GND", "locked": False},
                {"x": 36.0, "y": 4.0, "size_mm": 0.6, "drill_mm": 0.3, "net": "GND", "locked": False},
                {"x": 36.0, "y": 26.0, "size_mm": 0.6, "drill_mm": 0.3, "net": "GND", "locked": True},
            ]
        },
        output_pcb=stitched,
    )
    cleaned = tmp_path / "cleaned.kicad_pcb"
    r_st = remove_stitching_vias(stitched, target_nets=["GND"], output_pcb=cleaned, dry_run=False)
    assert r_st["ok"] and r_st["deleted_count"] == 2
    assert r_st["protected_locked_count"] == 1
    after = extract_rich_board(cleaned, include_tracks=True)
    assert len(after["vias"]) == 2  # 1 routed fanout via + 1 locked stitching via

    # PDN extraction + analytical fallback
    sims = detect_simulators()
    assert "qspice" in sims and "ltspice" in sims
    r_pdn = sim_pdn_from_placement(fanned, "+3V3", "U1", out_cir=tmp_path / "pdn.cir", simulator="none")
    assert r_pdn["ok"] and (tmp_path / "pdn.cir").is_file()
    assert len(r_pdn["analytical_preview"]["freqs_hz"]) >= 50


def test_schematic_badges_mock_ipc_and_3d_fixer_standalone(tmp_path: Path) -> None:
    sch = tmp_path / "main.kicad_sch"
    sch.write_text(_SYNTH_SCH, encoding="utf-8")

    inj = inject_badges(
        tmp_path,
        [
            SchematicBadgeSpec(sheet_path=sch, text="Error badge", color="red", x_mm=40, y_mm=40),
            SchematicBadgeSpec(sheet_path=sch, text="Teal telemetry", color="teal", category="telemetry", x_mm=80, y_mm=40),
        ],
    )
    assert inj["ok"] and list_active_badges(tmp_path)["total_active"] == 2
    assert dismiss_badge(tmp_path, inj["badges"][0]["badge_id"])["total_active"] == 1
    assert clear_all_badges(tmp_path)["total_active"] == 0
    assert "[TK]" not in sch.read_text(encoding="utf-8")

    board = MockIpcBoard(
        "demo.kicad_pcb",
        items=[
            {"id": "fp1", "type": "footprint", "ref": "C1", "value": "100nF", "layer": "F.Cu", "x": 10.0, "y": 15.0,
             "pads": [{"num": "1", "net": "+3V3", "x": 9.2, "y": 15.0, "w": 0.8, "h": 0.9, "is_smd": True},
                      {"num": "2", "net": "GND", "x": 10.8, "y": 15.0, "w": 0.8, "h": 0.9, "is_smd": True}]},
            {"id": "via-stitch-1", "type": "via", "net": "GND", "x": 4.0, "y": 4.0, "size_mm": 0.6, "drill_mm": 0.3, "locked": False},
            {"id": "via-stitch-2", "type": "via", "net": "GND", "x": 36.0, "y": 4.0, "size_mm": 0.6, "drill_mm": 0.3, "locked": False},
            {"id": "via-routed-1", "type": "via", "net": "GND", "x": 20.0, "y": 15.0, "size_mm": 0.6, "drill_mm": 0.3, "locked": False},
            {"id": "tr-1", "type": "track", "net": "GND", "layer": "F.Cu", "x1": 18.0, "y1": 15.0, "x2": 20.0, "y2": 15.0, "width_mm": 0.25},
        ],
    )
    ipc = PcbIpcClient(board_override=board)
    assert ipc.select_refs(["C1"]) == 1
    assert ipc.render_preview_overlays([OverlayMarker(kind="circle", x1_mm=5, y1_mm=5)])["ok"]
    assert any(g["name"] == OVERLAY_GROUP_NAME for g in board.get_groups())
    assert ipc.clear_overlays()["ok"]
    assert not board.get_groups()

    # Live IPC scan + two-way selection sync + live delete + live fanout + live silkscreen + live netclasses
    from types import SimpleNamespace
    from tools.kicad_toolkit_core.pcb_ipc import extract_item_uuid
    from tools.kicad_toolkit_core.via_stitch import scan_stitching_vias_from_rich

    assert extract_item_uuid(SimpleNamespace(id=SimpleNamespace(value="abc-123"))) == "abc-123"
    live_rich = ipc.extract_live_rich_board()
    scan = scan_stitching_vias_from_rich(live_rich, target_nets=["GND"])
    assert scan["stitching_via_count"] == 2 and scan["routed_via_count"] == 1
    assert ipc.select_vias_by_uuid(["via-stitch-1", "via-stitch-2"]) == 2
    assert ipc.get_selected_via_uuids() == {"via-stitch-1", "via-stitch-2"}
    assert ipc.delete_vias_by_uuid(["via-stitch-1"]) == 1
    assert "via-stitch-1" not in board.items and "via-stitch-2" in board.items and "via-routed-1" in board.items
    assert ipc.apply_fanout_live([{"x1": 10.8, "y1": 15.0, "x2": 11.8, "y2": 15.0, "net": "GND"}], [{"x": 11.8, "y": 15.0, "net": "GND"}])["ok"]
    assert board.zones_refilled == 1
    assert ipc.apply_silkscreen_live([{"ref": "C1", "x": 10.0, "y": 13.0}], [{"x1": 10.0, "y1": 13.5, "x2": 10.0, "y2": 14.5}])["ok"]
    assert ipc.apply_netclasses_live([{"name": "50R_SE", "track_width_mm": 0.18, "clearance_mm": 0.15}])["ok"]

    step = tmp_path / "3d" / "p.step"
    step.parent.mkdir(parents=True)
    step.write_text("STEP\n", encoding="utf-8")
    pretty = tmp_path / "p.pretty"
    pretty.mkdir()
    mod = pretty / "P.kicad_mod"
    mod.write_text(f'(footprint "P" (model "{step.as_posix()}"))\n', encoding="utf-8")
    assert convert_3d_links_to_kiprjmod(pretty, kiprjmod_dir=tmp_path)["converted_count"] == 1
    assert "${KIPRJMOD}/3d/p.step" in mod.read_text(encoding="utf-8")
