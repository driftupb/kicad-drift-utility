"""Plugin 1 — Fab & Layout Assistant (4-tab wxPython + KiCad IPC PCB Workstation)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import wx
import wx.grid

from tools.kicad_gui_plugins.common_ui.ipc_bridge import UiIpcBridge
from tools.kicad_gui_plugins.common_ui.pdn_plot import PdnImpedancePlotPanel
from tools.kicad_gui_plugins.common_ui.stackup_canvas import StackupCrossSectionPanel
from tools.kicad_gui_plugins.common_ui.theme import wx_colour
from tools.kicad_gui_plugins.common_ui.worker import BackgroundTaskRunner
from tools.kicad_toolkit_core.decoupling import add_decoupling_fanout_and_planes
from tools.kicad_toolkit_core.pdn_sim import (
    detect_simulators,
    open_in_simulator_gui,
    sim_pdn_from_placement,
)
from tools.kicad_toolkit_core.via_stitch import remove_stitching_vias
from tools.kicad_toolkit_core.wrappers import (
    apply_stackup_and_drc_preset,
    list_stackup_presets,
    place_refdes_and_arrows,
    setup_pcb_netclasses,
)


class FabLayoutAssistantFrame(wx.Frame):
    """4-tab PCB Workstation: Stackup/Nets, Fanout & Via Stitch Undoer, Silkscreen, PDN Sim."""

    def __init__(
        self,
        parent: wx.Window | None = None,
        *,
        pcb_path: str | Path | None = None,
        ipc_board_override: Any | None = None,
    ) -> None:
        super().__init__(parent, title="Fab & Layout Assistant — KiCad Toolkit", size=(1080, 740))
        self.pcb_path: str = str(Path(pcb_path).resolve()) if pcb_path else ""
        self.ipc = UiIpcBridge(board_override=ipc_board_override)
        self.runner = BackgroundTaskRunner(on_status=self.set_status)
        self._presets: dict[str, dict[str, Any]] = {}
        self._last_fanout_scan: dict[str, Any] | None = None
        self._last_stitch_scan: dict[str, Any] | None = None
        self._last_silk_preview: dict[str, Any] | None = None
        self._last_pdn_result: dict[str, Any] | None = None

        self._build_ui()
        self._load_presets()
        self._refresh_simulator_badges()
        self.Bind(wx.EVT_CLOSE, self._on_close)

    # ------------------------------------------------------------------
    # Top-Level Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = wx.Panel(self)
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Persistent Header Bar
        hdr = wx.Panel(root)
        hdr.SetBackgroundColour(wx_colour("header_bg"))
        hs = wx.BoxSizer(wx.HORIZONTAL)

        lbl = wx.StaticText(hdr, label="Board (.kicad_pcb):")
        lbl.SetForegroundColour(wx_colour("header_fg"))
        self.txt_pcb = wx.TextCtrl(hdr, value=self.pcb_path, size=(360, -1))
        btn_browse = wx.Button(hdr, label="Browse...")
        btn_browse.Bind(wx.EVT_BUTTON, self._on_browse_pcb)

        self.lbl_ipc = wx.StaticText(hdr, label=f"  {self.ipc.status_label}  ")
        self.lbl_ipc.SetForegroundColour(wx_colour("header_fg"))

        btn_clear = wx.Button(hdr, label="Clear Markers")
        btn_clear.Bind(wx.EVT_BUTTON, self._on_clear_markers)

        hs.Add(lbl, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        hs.Add(self.txt_pcb, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_browse, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(self.lbl_ipc, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        hs.Add(btn_clear, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hdr.SetSizer(hs)
        vbox.Add(hdr, 0, wx.EXPAND)

        # 4-Tab Notebook
        self.notebook = wx.Notebook(root)
        self.tab_stackup = self._build_tab_stackup(self.notebook)
        self.tab_fanout = self._build_tab_fanout_stitch(self.notebook)
        self.tab_silk = self._build_tab_silkscreen(self.notebook)
        self.tab_pdn = self._build_tab_pdn(self.notebook)

        self.notebook.AddPage(self.tab_stackup, "Stackup & Nets")
        self.notebook.AddPage(self.tab_fanout, "Fanout & Stitch")
        self.notebook.AddPage(self.tab_silk, "Silkscreen")
        self.notebook.AddPage(self.tab_pdn, "PDN Sim")

        vbox.Add(self.notebook, 1, wx.EXPAND | wx.ALL, 4)
        root.SetSizer(vbox)

        self.CreateStatusBar()
        self.set_status("Ready.")

    def set_status(self, msg: str) -> None:
        if self.GetStatusBar():
            self.SetStatusText(msg)

    def _get_pcb_path(self) -> str:
        p = self.txt_pcb.GetValue().strip()
        self.pcb_path = p
        return p

    def _on_browse_pcb(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(
            self, "Select KiCad PCB", wildcard="KiCad PCB (*.kicad_pcb)|*.kicad_pcb", style=wx.FD_OPEN
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_pcb.SetValue(dlg.GetPath())
                self.pcb_path = dlg.GetPath()

    def _on_clear_markers(self, _evt: wx.CommandEvent) -> None:
        res = self.ipc.clear_markers()
        self.set_status(f"Cleared PCB overlay markers (removed={res.get('removed', 0)}).")

    def _on_close(self, evt: wx.CloseEvent) -> None:
        try:
            self.ipc.clear_markers()
        except Exception:
            pass
        evt.Skip()

    # ------------------------------------------------------------------
    # Tab 1: Stackup, DRC & Netclasses
    # ------------------------------------------------------------------
    def _build_tab_stackup(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        hbox = wx.BoxSizer(wx.HORIZONTAL)

        # Left pane: Live 2D stackup cross-section diagram
        self.stackup_canvas = StackupCrossSectionPanel(panel, size=(340, 420))
        hbox.Add(self.stackup_canvas, 0, wx.EXPAND | wx.ALL, 8)

        # Right pane: Preset dropdown + Netclass Matrix + Apply
        rbox = wx.BoxSizer(wx.VERTICAL)
        prow = wx.BoxSizer(wx.HORIZONTAL)
        prow.Add(wx.StaticText(panel, label="Fab Stackup Preset:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.cmb_preset = wx.Choice(panel)
        self.cmb_preset.Bind(wx.EVT_CHOICE, self._on_preset_changed)
        prow.Add(self.cmb_preset, 1, wx.EXPAND)
        rbox.Add(prow, 0, wx.EXPAND | wx.BOTTOM, 6)

        self.lbl_preset_desc = wx.StaticText(panel, label="")
        rbox.Add(self.lbl_preset_desc, 0, wx.EXPAND | wx.BOTTOM, 8)

        rbox.Add(wx.StaticText(panel, label="Netclass Matrix (Width / Gap / Clearance / Via):"), 0, wx.BOTTOM, 4)
        self.grid_netclasses = wx.grid.Grid(panel)
        self.grid_netclasses.CreateGrid(4, 6)
        cols = ["Netclass", "Kind", "Target Z / Current", "Track (mm)", "Diff Gap (mm)", "Clearance (mm)"]
        for idx, c in enumerate(cols):
            self.grid_netclasses.SetColLabelValue(idx, c)
        defaults = [
            ("50R_SE", "SE", "50 Ohm", "0.18", "0.00", "0.15"),
            ("90R_USB", "DIFF", "90 Ohm", "0.14", "0.15", "0.15"),
            ("100R_DIFF", "DIFF", "100 Ohm", "0.12", "0.18", "0.15"),
            ("PWR_2A", "PWR", "2.0 A", "0.60", "0.00", "0.20"),
        ]
        for r, row in enumerate(defaults):
            for c, val in enumerate(row):
                self.grid_netclasses.SetCellValue(r, c, val)
        self.grid_netclasses.AutoSizeColumns()
        rbox.Add(self.grid_netclasses, 1, wx.EXPAND | wx.BOTTOM, 8)

        brow = wx.BoxSizer(wx.HORIZONTAL)
        self.chk_write_dru = wx.CheckBox(panel, label="Generate .kicad_dru rules")
        self.chk_write_dru.SetValue(True)
        btn_add_nc = wx.Button(panel, label="+ Add Netclass Row")
        btn_add_nc.Bind(wx.EVT_BUTTON, lambda _e: self.grid_netclasses.AppendRows(1))
        btn_apply = wx.Button(panel, label="Apply Stackup, DRC & Netclasses")
        btn_apply.Bind(wx.EVT_BUTTON, self._on_apply_stackup)
        brow.Add(self.chk_write_dru, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        brow.Add(btn_add_nc, 0, wx.RIGHT, 8)
        brow.AddStretchSpacer()
        brow.Add(btn_apply, 0)
        rbox.Add(brow, 0, wx.EXPAND)

        hbox.Add(rbox, 1, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(hbox)
        return panel

    def _load_presets(self) -> None:
        res = list_stackup_presets()
        self.cmb_preset.Clear()
        self._presets.clear()
        for p in res.get("presets", []):
            self._presets[p["id"]] = p
            self.cmb_preset.Append(p["id"])
        if self.cmb_preset.GetCount() > 0:
            self.cmb_preset.SetSelection(0)
            self._on_preset_changed(None)

    def _on_preset_changed(self, _evt: Any) -> None:
        sel = self.cmb_preset.GetStringSelection()
        p = self._presets.get(sel)
        if not p:
            return
        self.lbl_preset_desc.SetLabel(p.get("description", ""))
        self.stackup_canvas.set_stackup(
            sel,
            p.get("layers", []),
            total_mm=p.get("board_thickness_mm", 1.6),
            finish=p.get("copper_finish", "ENIG"),
        )

    def _on_apply_stackup(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            self.set_status("Select a .kicad_pcb file first.")
            return
        preset = self.cmb_preset.GetStringSelection()
        write_dru = self.chk_write_dru.GetValue()

        def _work() -> dict[str, Any]:
            r1 = apply_stackup_and_drc_preset(pcb, preset=preset, output_pcb=pcb, write_dru=write_dru)
            pro = Path(pcb).with_suffix(".kicad_pro")
            r2 = {}
            if pro.is_file():
                r2 = setup_pcb_netclasses(
                    pro,
                    pcb_path=pcb,
                    power_rails=[{"name": "PWR_2A", "current_a": 2.0, "patterns": ["+3V3", "+5V", "VBUS"]}],
                    controlled_impedances=[
                        {"name": "50R_SE", "target_z0_ohm": 50.0, "patterns": ["*RF*", "*CLK*"]},
                        {"name": "90R_USB", "target_zdiff_ohm": 90.0, "patterns": ["*USB*"]},
                    ],
                )
            return {"stackup": r1, "netclasses": r2}

        self.runner.run(
            _work,
            status_text=f"Applying {preset} stackup, DRC, and netclasses...",
            on_success=lambda r: self.set_status(f"Applied {preset} stackup + DRC + netclasses."),
            on_error=lambda e, _tb: self.set_status(f"Stackup error: {e}"),
        )

    # ------------------------------------------------------------------
    # Tab 2: Smart Decoupling Fanout & Via Stitch Undoer
    # ------------------------------------------------------------------
    def _build_tab_fanout_stitch(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Section A — Smart Decoupling Fanout & Planes
        box_a = wx.StaticBox(panel, label="Section A — Smart Decoupling Fanout & Planes")
        sa = wx.StaticBoxSizer(box_a, wx.VERTICAL)

        self.lbl_plane_status = wx.StaticText(panel, label="Run 'Scan & Preview Fanout' to auto-detect board planes and already-routed pads.")
        sa.Add(self.lbl_plane_status, 0, wx.ALL, 4)

        row_a = wx.BoxSizer(wx.HORIZONTAL)
        row_a.Add(wx.StaticText(panel, label="Stub (mm):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_stub_len = wx.TextCtrl(panel, value="0.72", size=(55, -1))
        row_a.Add(self.txt_stub_len, 0, wx.RIGHT, 8)
        row_a.Add(wx.StaticText(panel, label="Via Size/Drill:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_via_sz = wx.TextCtrl(panel, value="0.55", size=(50, -1))
        self.txt_via_dr = wx.TextCtrl(panel, value="0.30", size=(50, -1))
        row_a.Add(self.txt_via_sz, 0, wx.RIGHT, 4)
        row_a.Add(self.txt_via_dr, 0, wx.RIGHT, 8)
        self.chk_fill_zones = wx.CheckBox(panel, label="Refill Zones")
        self.chk_fill_zones.SetValue(True)
        self.chk_skip_conn = wx.CheckBox(panel, label="Skip Already-Connected Pads")
        self.chk_skip_conn.SetValue(True)
        row_a.Add(self.chk_fill_zones, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        row_a.Add(self.chk_skip_conn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        btn_scan_fan = wx.Button(panel, label="Scan & Preview Fanout")
        btn_scan_fan.Bind(wx.EVT_BUTTON, self._on_scan_fanout)
        btn_commit_fan = wx.Button(panel, label="Commit Fanout")
        btn_commit_fan.Bind(wx.EVT_BUTTON, self._on_commit_fanout)
        row_a.AddStretchSpacer()
        row_a.Add(btn_scan_fan, 0, wx.RIGHT, 6)
        row_a.Add(btn_commit_fan, 0)
        sa.Add(row_a, 0, wx.EXPAND | wx.ALL, 4)

        self.list_fanout = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN, size=(-1, 160))
        for idx, (col, w) in enumerate([("Ref", 70), ("Pad", 55), ("Net", 110), ("Status", 120), ("Reason", 220)]):
            self.list_fanout.InsertColumn(idx, col, width=w)
        self.list_fanout.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_fanout_row_select)
        sa.Add(self.list_fanout, 1, wx.EXPAND | wx.ALL, 4)
        vbox.Add(sa, 1, wx.EXPAND | wx.ALL, 6)

        # Section B — Via Stitch Undoer
        box_b = wx.StaticBox(panel, label="Section B — Via Stitch Undoer (Pure Zone-to-Zone Stitching Vias)")
        sb = wx.StaticBoxSizer(box_b, wx.VERTICAL)

        row_b1 = wx.BoxSizer(wx.HORIZONTAL)
        row_b1.Add(wx.StaticText(panel, label="Target Net(s):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_stitch_nets = wx.TextCtrl(panel, value="GND", size=(130, -1))
        row_b1.Add(self.txt_stitch_nets, 0, wx.RIGHT, 10)
        row_b1.Add(wx.StaticText(panel, label="Scope:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_stitch_scope = wx.Choice(panel, choices=["Whole Board", "Current Selection", "Selected Zone"])
        self.cmb_stitch_scope.SetSelection(0)
        row_b1.Add(self.cmb_stitch_scope, 0, wx.RIGHT, 10)
        self.chk_prot_locked = wx.CheckBox(panel, label="Protect locked vias")
        self.chk_prot_locked.SetValue(True)
        self.chk_prot_thermal = wx.CheckBox(panel, label="Protect thermal-pad vias")
        self.chk_prot_thermal.SetValue(True)
        self.chk_prot_decap = wx.CheckBox(panel, label="Protect decoupling-adjacent (mm):")
        self.chk_prot_decap.SetValue(False)
        self.txt_decap_rad = wx.TextCtrl(panel, value="1.5", size=(45, -1))
        row_b1.Add(self.chk_prot_locked, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        row_b1.Add(self.chk_prot_thermal, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        row_b1.Add(self.chk_prot_decap, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        row_b1.Add(self.txt_decap_rad, 0, wx.ALIGN_CENTER_VERTICAL)
        sb.Add(row_b1, 0, wx.EXPAND | wx.ALL, 4)

        row_b2 = wx.BoxSizer(wx.HORIZONTAL)
        self.lbl_stitch_summary = wx.StaticText(panel, label="Click 'Scan Stitching Vias' to preview candidates safely.")
        btn_scan_st = wx.Button(panel, label="Scan Stitching Vias")
        btn_scan_st.Bind(wx.EVT_BUTTON, self._on_scan_stitch)
        btn_del_st = wx.Button(panel, label="Delete Selected Stitching Vias")
        btn_del_st.Bind(wx.EVT_BUTTON, self._on_delete_stitch)
        row_b2.Add(self.lbl_stitch_summary, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        row_b2.Add(btn_scan_st, 0, wx.RIGHT, 6)
        row_b2.Add(btn_del_st, 0)
        sb.Add(row_b2, 0, wx.EXPAND | wx.ALL, 4)

        self.list_stitch = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN, size=(-1, 160))
        for idx, (col, w) in enumerate([("UUID", 160), ("Net", 90), ("X (mm)", 80), ("Y (mm)", 80), ("Size/Drill", 90), ("Classification", 160)]):
            self.list_stitch.InsertColumn(idx, col, width=w)
        self.list_stitch.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_stitch_row_select)
        sb.Add(self.list_stitch, 1, wx.EXPAND | wx.ALL, 4)
        vbox.Add(sb, 1, wx.EXPAND | wx.ALL, 6)

        panel.SetSizer(vbox)
        return panel

    def _on_scan_fanout(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            self.set_status("Select a .kicad_pcb file first.")
            return
        stub_l = float(self.txt_stub_len.GetValue() or 0.72)
        vsz = float(self.txt_via_sz.GetValue() or 0.55)
        vdr = float(self.txt_via_dr.GetValue() or 0.30)
        skip_conn = self.chk_skip_conn.GetValue()

        def _done(res: dict[str, Any]) -> None:
            self._last_fanout_scan = res
            pnote = res.get("plane_detection", {}).get("note", "")
            self.lbl_plane_status.SetLabel(f"Plane Scan: {pnote}")
            self.list_fanout.DeleteAllItems()
            for c in res.get("pad_candidates", []):
                row = self.list_fanout.InsertItem(self.list_fanout.GetItemCount(), str(c.get("ref", "")))
                self.list_fanout.SetItem(row, 1, str(c.get("pad", "")))
                self.list_fanout.SetItem(row, 2, str(c.get("net", "")))
                st = c.get("status", "")
                self.list_fanout.SetItem(row, 3, st)
                self.list_fanout.SetItem(row, 4, str(c.get("reason", "")))
                if st == "will_fanout":
                    self.list_fanout.SetItemBackgroundColour(row, wx_colour("green_bg"))
                elif st == "blocked":
                    self.list_fanout.SetItemBackgroundColour(row, wx_colour("amber_bg"))
                else:
                    self.list_fanout.SetItemBackgroundColour(row, wx_colour("gray_bg"))
            self.ipc.show_fanout_preview(res.get("pad_candidates", []))
            self.set_status(
                f"Fanout preview: {res.get('added_vias', 0)} new vias, "
                f"{res.get('skipped_already_connected_count', 0)} already connected, "
                f"{len(res.get('skipped_caps', []))} blocked."
            )

        self.runner.run(
            add_decoupling_fanout_and_planes,
            args=(pcb,),
            kwargs={
                "stub_length_mm": stub_l,
                "via_size_mm": vsz,
                "via_drill_mm": vdr,
                "skip_already_connected": skip_conn,
                "dry_run": True,
            },
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Fanout scan error: {e}"),
            status_text="Scanning decoupling pads and board planes...",
        )

    def _on_commit_fanout(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            return
        self.runner.run(
            add_decoupling_fanout_and_planes,
            args=(pcb,),
            kwargs={
                "output_pcb": pcb,
                "stub_length_mm": float(self.txt_stub_len.GetValue() or 0.72),
                "via_size_mm": float(self.txt_via_sz.GetValue() or 0.55),
                "via_drill_mm": float(self.txt_via_dr.GetValue() or 0.30),
                "fill_zones": self.chk_fill_zones.GetValue(),
                "skip_already_connected": self.chk_skip_conn.GetValue(),
                "dry_run": False,
            },
            on_success=lambda r: (
                self.ipc.clear_markers(),
                self.set_status(f"Committed fanout: +{r.get('added_vias', 0)} vias, +{r.get('added_tracks', 0)} stubs."),
            ),
            on_error=lambda e, _tb: self.set_status(f"Commit fanout error: {e}"),
            status_text="Committing decoupling fanout...",
        )

    def _on_fanout_row_select(self, evt: wx.ListEvent) -> None:
        ref = self.list_fanout.GetItemText(evt.GetIndex(), 0)
        if ref:
            self.ipc.highlight_refs([ref])

    def _on_scan_stitch(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            self.set_status("Select a .kicad_pcb file first.")
            return
        nets = self.txt_stitch_nets.GetValue().strip() or "GND"
        decap_r = float(self.txt_decap_rad.GetValue() or 1.5) if self.chk_prot_decap.GetValue() else 0.0

        def _done(res: dict[str, Any]) -> None:
            self._last_stitch_scan = res
            self.lbl_stitch_summary.SetLabel(res.get("summary_text", ""))
            self.list_stitch.DeleteAllItems()
            uuids = []
            for v in res.get("stitching_vias", []):
                uuids.append(v["uuid"])
                row = self.list_stitch.InsertItem(self.list_stitch.GetItemCount(), str(v["uuid"]))
                self.list_stitch.SetItem(row, 1, str(v["net"]))
                self.list_stitch.SetItem(row, 2, f"{v['x']:.3f}")
                self.list_stitch.SetItem(row, 3, f"{v['y']:.3f}")
                self.list_stitch.SetItem(row, 4, f"{v['size_mm']}/{v['drill_mm']}")
                self.list_stitch.SetItem(row, 5, "Stitching (DELETE)")
                self.list_stitch.SetItemBackgroundColour(row, wx_colour("red_bg"))
            self.ipc.highlight_vias(uuids)
            self.set_status(res.get("summary_text", "Scan complete."))

        self.runner.run(
            remove_stitching_vias,
            args=(pcb,),
            kwargs={
                "target_nets": nets,
                "dry_run": True,
                "protect_locked": self.chk_prot_locked.GetValue(),
                "protect_thermal_pad_vias": self.chk_prot_thermal.GetValue(),
                "protect_decoupling_radius_mm": decap_r,
            },
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Stitch scan error: {e}"),
            status_text="Scanning stitching vias...",
        )

    def _on_stitch_row_select(self, evt: wx.ListEvent) -> None:
        uid = self.list_stitch.GetItemText(evt.GetIndex(), 0)
        if uid:
            self.ipc.highlight_vias([uid])

    def _on_delete_stitch(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            return
        nets = self.txt_stitch_nets.GetValue().strip() or "GND"
        decap_r = float(self.txt_decap_rad.GetValue() or 1.5) if self.chk_prot_decap.GetValue() else 0.0

        def _work() -> dict[str, Any]:
            if self.ipc.client.is_connected and self._last_stitch_scan:
                uuids = [v["uuid"] for v in self._last_stitch_scan.get("stitching_vias", [])]
                n = self.ipc.client.delete_vias_by_uuid(uuids)
                return {"ok": True, "deleted_count": n, "mode": "ipc"}
            return remove_stitching_vias(
                pcb,
                target_nets=nets,
                output_pcb=pcb,
                dry_run=False,
                protect_locked=self.chk_prot_locked.GetValue(),
                protect_thermal_pad_vias=self.chk_prot_thermal.GetValue(),
                protect_decoupling_radius_mm=decap_r,
            )

        self.runner.run(
            _work,
            on_success=lambda r: self.set_status(f"Deleted {r.get('deleted_count', 0)} stitching vias."),
            on_error=lambda e, _tb: self.set_status(f"Delete stitching vias error: {e}"),
            status_text="Deleting selected stitching vias...",
        )

    # ------------------------------------------------------------------
    # Tab 3: Silkscreen RefDes & Leader Arrows
    # ------------------------------------------------------------------
    def _build_tab_silkscreen(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        crow = wx.BoxSizer(wx.HORIZONTAL)
        crow.Add(wx.StaticText(panel, label="Scope:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_silk_scope = wx.Choice(panel, choices=["Whole Board", "Selection", "PCB Group"])
        self.cmb_silk_scope.SetSelection(0)
        crow.Add(self.cmb_silk_scope, 0, wx.RIGHT, 12)
        self.chk_silk_arrows = wx.CheckBox(panel, label="Enable Leader Arrows")
        self.chk_silk_arrows.SetValue(True)
        self.chk_silk_fab = wx.CheckBox(panel, label="Allow Fab Fallback")
        self.chk_silk_fab.SetValue(False)
        crow.Add(self.chk_silk_arrows, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        crow.Add(self.chk_silk_fab, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        crow.Add(wx.StaticText(panel, label="Pad Margin (mm):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_silk_margin = wx.TextCtrl(panel, value="0.18", size=(55, -1))
        crow.Add(self.txt_silk_margin, 0)
        vbox.Add(crow, 0, wx.EXPAND | wx.ALL, 8)

        brow = wx.BoxSizer(wx.HORIZONTAL)
        btn_prev = wx.Button(panel, label="Preview on User.Comments")
        btn_prev.Bind(wx.EVT_BUTTON, self._on_preview_silk)
        btn_acc = wx.Button(panel, label="Accept & Commit to Silkscreen")
        btn_acc.Bind(wx.EVT_BUTTON, self._on_commit_silk)
        btn_disc = wx.Button(panel, label="Discard Preview")
        btn_disc.Bind(wx.EVT_BUTTON, self._on_clear_markers)
        brow.Add(btn_prev, 0, wx.RIGHT, 8)
        brow.Add(btn_acc, 0, wx.RIGHT, 8)
        brow.Add(btn_disc, 0)
        vbox.Add(brow, 0, wx.ALL, 8)

        self.lbl_silk_stats = wx.StaticText(panel, label="Placed: —  |  Leader Arrows: —  |  Unresolved: —")
        vbox.Add(self.lbl_silk_stats, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.txt_silk_log = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY)
        vbox.Add(self.txt_silk_log, 1, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(vbox)
        return panel

    def _on_preview_silk(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            return
        staged = Path(tempfile.gettempdir()) / "kicad_toolkit_silk_preview.kicad_pcb"

        def _done(res: dict[str, Any]) -> None:
            self._last_silk_preview = res
            placed = res.get("placed_count", res.get("placed", 0))
            arrows = res.get("arrow_count", res.get("arrows", 0))
            unres = res.get("unresolved_count", len(res.get("unresolved", [])))
            self.lbl_silk_stats.SetLabel(f"Placed: {placed}  |  Leader Arrows: {arrows}  |  Unresolved: {unres}")
            self.txt_silk_log.SetValue(str(res))
            self.ipc.show_refdes_preview(res.get("placements", []), res.get("arrow_lines", []))
            self.set_status("Silkscreen preview rendered on User.Comments.")

        self.runner.run(
            place_refdes_and_arrows,
            args=(pcb,),
            kwargs={
                "enable_callout_arrows": self.chk_silk_arrows.GetValue(),
                "assembly_fallback": self.chk_silk_fab.GetValue(),
                "pad_clearance_mm": float(self.txt_silk_margin.GetValue() or 0.18),
                "output_pcb": str(staged),
            },
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Silkscreen preview error: {e}"),
            status_text="Solving CP-SAT RefDes silkscreen placement...",
        )

    def _on_commit_silk(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            return
        self.runner.run(
            place_refdes_and_arrows,
            args=(pcb,),
            kwargs={
                "enable_callout_arrows": self.chk_silk_arrows.GetValue(),
                "assembly_fallback": self.chk_silk_fab.GetValue(),
                "pad_clearance_mm": float(self.txt_silk_margin.GetValue() or 0.18),
                "output_pcb": pcb,
            },
            on_success=lambda _r: (
                self.ipc.clear_markers(),
                self.set_status("Committed RefDes & leader arrows to silkscreen."),
            ),
            on_error=lambda e, _tb: self.set_status(f"Silkscreen commit error: {e}"),
            status_text="Committing RefDes silkscreen placement...",
        )

    # ------------------------------------------------------------------
    # Tab 4: PDN Impedance Inspector (QSPICE / LTspice)
    # ------------------------------------------------------------------
    def _build_tab_pdn(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Simulator Discovery & Vendor Model Settings
        srow = wx.BoxSizer(wx.HORIZONTAL)
        srow.Add(wx.StaticText(panel, label="Engine:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_sim_engine = wx.Choice(panel, choices=["auto", "qspice", "ltspice", "none"])
        self.cmb_sim_engine.SetSelection(0)
        srow.Add(self.cmb_sim_engine, 0, wx.RIGHT, 10)
        self.lbl_qspice_badge = wx.StaticText(panel, label="QSPICE: ?")
        self.lbl_ltspice_badge = wx.StaticText(panel, label="LTspice: ?")
        srow.Add(self.lbl_qspice_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        srow.Add(self.lbl_ltspice_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        srow.Add(wx.StaticText(panel, label="Sim Path:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_sim_path = wx.TextCtrl(panel, value="", size=(170, -1))
        btn_pick_sim = wx.Button(panel, label="...")
        btn_pick_sim.Bind(wx.EVT_BUTTON, self._on_pick_sim_exe)
        srow.Add(self.txt_sim_path, 0, wx.RIGHT, 4)
        srow.Add(btn_pick_sim, 0, wx.RIGHT, 10)
        srow.Add(wx.StaticText(panel, label="Vendor SPICE Dir:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_vendor_dir = wx.TextCtrl(panel, value="", size=(170, -1))
        btn_pick_vdir = wx.Button(panel, label="...")
        btn_pick_vdir.Bind(wx.EVT_BUTTON, self._on_pick_vendor_dir)
        srow.Add(self.txt_vendor_dir, 1, wx.RIGHT, 4)
        srow.Add(btn_pick_vdir, 0)
        vbox.Add(srow, 0, wx.EXPAND | wx.ALL, 6)

        # Rail / IC / Target Z controls
        crow = wx.BoxSizer(wx.HORIZONTAL)
        crow.Add(wx.StaticText(panel, label="Rail Net:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_pdn_rail = wx.TextCtrl(panel, value="+3V3", size=(90, -1))
        crow.Add(self.txt_pdn_rail, 0, wx.RIGHT, 8)
        crow.Add(wx.StaticText(panel, label="Target IC:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_pdn_ic = wx.TextCtrl(panel, value="U1", size=(65, -1))
        crow.Add(self.txt_pdn_ic, 0, wx.RIGHT, 8)
        crow.Add(wx.StaticText(panel, label="Z_target (mΩ):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_z_target_mohm = wx.TextCtrl(panel, value="500", size=(60, -1))
        crow.Add(self.txt_z_target_mohm, 0, wx.RIGHT, 8)
        crow.Add(wx.StaticText(panel, label="Sweep:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_f_start = wx.TextCtrl(panel, value="1e3", size=(60, -1))
        self.txt_f_stop = wx.TextCtrl(panel, value="500e6", size=(65, -1))
        crow.Add(self.txt_f_start, 0, wx.RIGHT, 2)
        crow.Add(wx.StaticText(panel, label="–"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 2)
        crow.Add(self.txt_f_stop, 0, wx.RIGHT, 10)
        btn_run_pdn = wx.Button(panel, label="Run AC Sweep")
        btn_run_pdn.Bind(wx.EVT_BUTTON, self._on_run_pdn)
        btn_open_gui = wx.Button(panel, label="Open in QSPICE / LTspice GUI")
        btn_open_gui.Bind(wx.EVT_BUTTON, self._on_open_sim_gui)
        crow.AddStretchSpacer()
        crow.Add(btn_run_pdn, 0, wx.RIGHT, 6)
        crow.Add(btn_open_gui, 0)
        vbox.Add(crow, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        # Interactive log-log |Z(f)| plot
        self.pdn_plot = PdnImpedancePlotPanel(panel, on_peak_click=self._on_pdn_peak_click, size=(-1, 230))
        vbox.Add(self.pdn_plot, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        # Capacitor Table ([Vendor SPICE] vs [Est. RLC])
        self.list_pdn_caps = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN, size=(-1, 175))
        cols = [
            ("Ref", 65),
            ("Value", 75),
            ("MPN", 145),
            ("Model Source", 115),
            ("Dist (mm)", 75),
            ("L_mount (nH)", 90),
            ("ESR (Ω)", 70),
            ("SRF (MHz)", 80),
        ]
        for idx, (col, w) in enumerate(cols):
            self.list_pdn_caps.InsertColumn(idx, col, width=w)
        self.list_pdn_caps.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_pdn_cap_select)
        vbox.Add(self.list_pdn_caps, 1, wx.EXPAND | wx.ALL, 6)

        panel.SetSizer(vbox)
        return panel

    def _refresh_simulator_badges(self) -> None:
        custom = self.txt_sim_path.GetValue().strip() or None
        q_custom = custom if custom and "qspice" in custom.lower() else None
        l_custom = custom if custom and "ltspice" in custom.lower() else None
        sims = detect_simulators(custom_qspice_path=q_custom, custom_ltspice_path=l_custom)
        self.lbl_qspice_badge.SetLabel("QSPICE: Found" if sims["qspice"]["found"] else "QSPICE: Not Found")
        self.lbl_qspice_badge.SetForegroundColour(
            wx_colour("green_fg") if sims["qspice"]["found"] else wx_colour("gray_fg")
        )
        self.lbl_ltspice_badge.SetLabel("LTspice: Found" if sims["ltspice"]["found"] else "LTspice: Not Found")
        self.lbl_ltspice_badge.SetForegroundColour(
            wx_colour("green_fg") if sims["ltspice"]["found"] else wx_colour("gray_fg")
        )

    def _on_pick_sim_exe(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(self, "Select QSPICE64.exe or LTspice.exe", wildcard="Executables (*.exe)|*.exe") as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_sim_path.SetValue(dlg.GetPath())
                self._refresh_simulator_badges()

    def _on_pick_vendor_dir(self, _evt: wx.CommandEvent) -> None:
        with wx.DirDialog(self, "Select Local Vendor SPICE Models Folder") as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_vendor_dir.SetValue(dlg.GetPath())

    def _on_run_pdn(self, _evt: wx.CommandEvent) -> None:
        pcb = self._get_pcb_path()
        if not pcb:
            self.set_status("Select a .kicad_pcb file first.")
            return
        engine = self.cmb_sim_engine.GetStringSelection()
        custom = self.txt_sim_path.GetValue().strip() or None
        vdir = self.txt_vendor_dir.GetValue().strip()
        vdirs = [vdir] if vdir else None
        z_target = float(self.txt_z_target_mohm.GetValue() or 500.0) / 1000.0

        def _done(res: dict[str, Any]) -> None:
            self._last_pdn_result = res
            self.list_pdn_caps.DeleteAllItems()
            for c in res.get("capacitors", []):
                row = self.list_pdn_caps.InsertItem(self.list_pdn_caps.GetItemCount(), str(c["ref"]))
                self.list_pdn_caps.SetItem(row, 1, str(c["value"]))
                self.list_pdn_caps.SetItem(row, 2, str(c.get("mpn", "")))
                self.list_pdn_caps.SetItem(row, 3, str(c.get("model_source", "[Est. RLC]")))
                self.list_pdn_caps.SetItem(row, 4, f"{c['dist_to_ic_pin_mm']:.2f}")
                self.list_pdn_caps.SetItem(row, 5, f"{c['l_mount_total_nh']:.2f}")
                self.list_pdn_caps.SetItem(row, 6, f"{c['esr_ohm']:.4f}")
                self.list_pdn_caps.SetItem(row, 7, f"{c['srf_mhz']:.1f}")
                if c.get("model_source") == "[Vendor SPICE]":
                    self.list_pdn_caps.SetItemBackgroundColour(row, wx_colour("teal_bg"))

            sim = res.get("simulation", {})
            curve = sim if sim.get("freqs_hz") else res.get("analytical_preview", {})
            src_lbl = (
                f"Simulated via {sim.get('engine', '').upper()}"
                if sim.get("ran_simulator")
                else "Analytical RLC Preview (No simulator run)"
            )
            self.pdn_plot.set_data(
                curve.get("freqs_hz", []),
                curve.get("z_mag_ohm", []),
                target_z_ohm=z_target,
                peaks=curve.get("top_resonance_peaks", []),
                title=f"PDN |Z(f)|: {res['rail_net']} @ {res['target_ic']} ({src_lbl})",
                subtitle=(
                    f"Vendor SPICE: {res.get('vendor_spice_count', 0)}  |  Est. RLC: {res.get('est_rlc_count', 0)}  |  "
                    f"Peak: {curve.get('max_z_pdn_ohm', '—')} Ω @ {curve.get('max_z_freq_mhz', '—')} MHz"
                ),
            )
            self.set_status(f"PDN sweep complete ({src_lbl}). Testbench: {res.get('cir_path', '')}")

        self.runner.run(
            sim_pdn_from_placement,
            args=(pcb, self.txt_pdn_rail.GetValue().strip(), self.txt_pdn_ic.GetValue().strip()),
            kwargs={
                "target_impedance_ohm": z_target,
                "f_start_hz": float(self.txt_f_start.GetValue() or 1e3),
                "f_stop_hz": float(self.txt_f_stop.GetValue() or 500e6),
                "run_qspice": engine != "none",
                "simulator": engine,
                "custom_qspice_path": custom if custom and "qspice" in custom.lower() else None,
                "custom_ltspice_path": custom if custom and "ltspice" in custom.lower() else None,
                "vendor_model_dirs": vdirs,
            },
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"PDN simulation error: {e}"),
            status_text="Extracting PDN parasitics & running SPICE AC sweep...",
        )

    def _on_pdn_cap_select(self, evt: wx.ListEvent) -> None:
        ref = self.list_pdn_caps.GetItemText(evt.GetIndex(), 0)
        if ref:
            self.ipc.highlight_refs([ref])

    def _on_pdn_peak_click(self, freq_mhz: float, z_ohm: float) -> None:
        if not self._last_pdn_result:
            return
        caps = sorted(
            self._last_pdn_result.get("capacitors", []),
            key=lambda c: -float(c.get("l_mount_total_nh", 0.0)),
        )
        worst = [c["ref"] for c in caps[:3]]
        self.ipc.highlight_refs(worst)
        self.set_status(f"Peak {z_ohm:.3f} Ω @ {freq_mhz:.2f} MHz — highlighted highest-inductance caps: {', '.join(worst)}")

    def _on_open_sim_gui(self, _evt: wx.CommandEvent) -> None:
        if not self._last_pdn_result or not self._last_pdn_result.get("cir_path"):
            self.set_status("Run PDN Sweep first to generate a .cir testbench.")
            return
        res = open_in_simulator_gui(
            self._last_pdn_result["cir_path"],
            engine=self.cmb_sim_engine.GetStringSelection(),
        )
        if res.get("ok"):
            self.set_status(f"Opened testbench in {res['engine'].upper()} GUI.")
        else:
            self.set_status(res.get("error", "Could not launch simulator GUI."))
