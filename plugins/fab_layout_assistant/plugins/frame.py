"""Plugin 1 — Fab & Layout Assistant (4-tab Live KiCad IPC + wxPython PCB Workstation).

Engineered for instant startup (<150 ms to visible window), zero UI-thread IPC blocking,
and native Win32 floating-tool ownership under KiCad's PCB Editor window.
"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Any

import wx
import wx.grid

from tools.kicad_gui_plugins.common_ui.ipc_bridge import UiIpcBridge
from tools.kicad_gui_plugins.common_ui.pdn_plot import PdnImpedancePlotPanel
from tools.kicad_gui_plugins.common_ui.stackup_canvas import StackupCrossSectionPanel
from tools.kicad_gui_plugins.common_ui.theme import wx_colour
from tools.kicad_gui_plugins.common_ui.win_host import attach_to_kicad_window, set_always_on_top
from tools.kicad_gui_plugins.common_ui.worker import BackgroundTaskRunner


class FabLayoutAssistantFrame(wx.Frame):
    """4-tab Live IPC PCB Workstation: Stackup/Nets, Fanout & Via Stitch Undoer, Silkscreen, PDN Sim."""

    def __init__(
        self,
        parent: wx.Window | None = None,
        *,
        pcb_path: str | Path | None = None,
        ipc_board_override: Any | None = None,
    ) -> None:
        style = wx.DEFAULT_FRAME_STYLE
        super().__init__(parent, title="Drift Fab & Layout Assistant — KiCad Live IPC", size=(1120, 770), style=style)
        # Attach immediately to KiCad's PCB Editor HWND so clicking KiCad never buries this window
        self._win_attach = attach_to_kicad_window(
            self, title_hints=("PCB Editor", "KiCad"), hide_from_taskbar=True
        )

        # Do NOT block __init__ with synchronous IPC handshake when launching live!
        self.ipc = UiIpcBridge(board_override=ipc_board_override, auto_connect=False)
        self.pcb_path: str = (
            str(Path(pcb_path).resolve()) if pcb_path else self.ipc.active_board_path
        )
        self.runner = BackgroundTaskRunner(on_status=self.set_status)

        self._presets: dict[str, dict[str, Any]] = {}
        self._last_fanout_plan: dict[str, Any] | None = None
        self._last_stitch_scan: dict[str, Any] | None = None
        self._stitch_row_uuids: list[str] = []
        self._syncing_selection: bool = False
        self._poll_inflight: bool = False
        self._last_polled_pcb_sel: set[str] | None = None
        self._last_silk_preview: dict[str, Any] | None = None
        self._last_pdn_result: dict[str, Any] | None = None

        self.Freeze()
        try:
            self._build_ui()
            self._refresh_header_state()
        finally:
            self.Thaw()

        self._sel_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_poll_pcb_selection, self._sel_timer)
        self.Bind(wx.EVT_CLOSE, self._on_close)

        # Defer IPC handshake, presets, and simulator discovery until right after first paint!
        wx.CallAfter(self._deferred_init)

    def _deferred_init(self) -> None:
        if not self or self.IsBeingDeleted():
            return
        # Load stackup presets + simulator badges + IPC connection off the UI thread
        def _bg_init() -> dict[str, Any]:
            from tools.kicad_toolkit_core.pdn_sim import detect_simulators
            from tools.kicad_toolkit_core.wrappers import list_stackup_presets

            ipc_ok = self.ipc.is_connected
            if not ipc_ok:
                ipc_ok = self.ipc.reconnect()
            presets = list_stackup_presets()
            sims = detect_simulators()
            return {"ipc_ok": ipc_ok, "presets": presets, "sims": sims}

        def _done(res: dict[str, Any]) -> None:
            if not self or self.IsBeingDeleted():
                return
            if res["ipc_ok"] and self.ipc.active_board_path and not self.pcb_path:
                self.pcb_path = self.ipc.active_board_path
            self._refresh_header_state()
            self._apply_loaded_presets(res["presets"])
            self._apply_simulator_badges(res["sims"])
            if self.ipc.is_connected and self.ipc.client.info.mode == "ipc" and not self._sel_timer.IsRunning():
                self._sel_timer.Start(650)
            if self.ipc.is_connected:
                self.set_status(f"Connected live to active board: {self.ipc.active_board_name}")
            else:
                self.set_status(self.ipc.client.info.error or "Ready (Offline mode).")

        self.runner.run(
            _bg_init,
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Init warning: {e}"),
            status_text="Connecting to active KiCad PCB...",
        )

    # ------------------------------------------------------------------
    # Top-Level Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = wx.Panel(self)
        vbox = wx.BoxSizer(wx.VERTICAL)

        hdr = wx.Panel(root)
        hdr.SetBackgroundColour(wx_colour("header_bg"))
        hs = wx.BoxSizer(wx.HORIZONTAL)

        self.lbl_board = wx.StaticText(hdr, label="Active Board: connecting...")
        self.lbl_board.SetForegroundColour(wx_colour("header_fg"))
        self.lbl_ipc = wx.StaticText(hdr, label="  [Connecting...]  ")
        self.lbl_ipc.SetForegroundColour(wx_colour("amber_bg"))

        self.chk_pin_top = wx.CheckBox(hdr, label="Pin Top")
        self.chk_pin_top.SetForegroundColour(wx_colour("header_fg"))
        self.chk_pin_top.SetValue(not self._win_attach.get("attached", False))
        if self.chk_pin_top.GetValue():
            set_always_on_top(self, True)
        self.chk_pin_top.Bind(wx.EVT_CHECKBOX, lambda _e: set_always_on_top(self, self.chk_pin_top.GetValue()))

        btn_reconn = wx.Button(hdr, label="Reconnect")
        btn_reconn.Bind(wx.EVT_BUTTON, self._on_reconnect)
        btn_browse = wx.Button(hdr, label="Offline File...")
        btn_browse.Bind(wx.EVT_BUTTON, self._on_browse_pcb)
        btn_clear = wx.Button(hdr, label="Clear Markers")
        btn_clear.Bind(wx.EVT_BUTTON, self._on_clear_markers)

        hs.Add(self.lbl_board, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        hs.Add(self.lbl_ipc, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        hs.Add(self.chk_pin_top, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_reconn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_browse, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_clear, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hdr.SetSizer(hs)
        vbox.Add(hdr, 0, wx.EXPAND)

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

    def _refresh_header_state(self) -> None:
        if self.ipc.is_connected:
            bname = self.ipc.active_board_name or (Path(self.pcb_path).name if self.pcb_path else "Active PCB")
            self.lbl_board.SetLabel(f"Active Board: {bname}")
            self.lbl_ipc.SetLabel(f"  [{self.ipc.status_label}]  ")
            self.lbl_ipc.SetForegroundColour(wx_colour("green_bg"))
        elif self.pcb_path:
            self.lbl_board.SetLabel(f"Offline Board: {Path(self.pcb_path).name}")
            self.lbl_ipc.SetLabel("  [Offline File Mode]  ")
            self.lbl_ipc.SetForegroundColour(wx_colour("amber_bg"))
        else:
            self.lbl_board.SetLabel("No Active PCB Connected — open a PCB in KiCad and click 'Reconnect'")
            self.lbl_ipc.SetLabel("  [Disconnected]  ")
            self.lbl_ipc.SetForegroundColour(wx_colour("red_bg"))

    def set_status(self, msg: str) -> None:
        if self and not self.IsBeingDeleted() and self.GetStatusBar():
            self.SetStatusText(msg)

    def _get_pcb_path(self) -> str:
        if self.ipc.is_connected and self.ipc.active_board_path:
            self.pcb_path = self.ipc.active_board_path
        return self.pcb_path

    def _on_reconnect(self, _evt: wx.CommandEvent) -> None:
        def _work() -> bool:
            return self.ipc.reconnect()

        def _done(ok: bool) -> None:
            if ok and self.ipc.active_board_path:
                self.pcb_path = self.ipc.active_board_path
            self._refresh_header_state()
            if ok:
                if self.ipc.client.info.mode == "ipc" and not self._sel_timer.IsRunning():
                    self._sel_timer.Start(650)
                self.set_status(f"Connected live to {self.ipc.active_board_name}.")
            else:
                self.set_status(self.ipc.client.info.error or "Could not connect to KiCad PCB Editor.")

        self.runner.run(_work, on_success=_done, status_text="Reconnecting to active KiCad PCB...")

    def _on_browse_pcb(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(
            self, "Select Offline KiCad PCB", wildcard="KiCad PCB (*.kicad_pcb)|*.kicad_pcb", style=wx.FD_OPEN
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.pcb_path = dlg.GetPath()
                self._refresh_header_state()

    def _on_clear_markers(self, _evt: wx.CommandEvent) -> None:
        self.runner.run(
            self.ipc.clear_markers,
            on_success=lambda res: self.set_status(f"Cleared PCB overlay markers (removed={res.get('removed', 0)})."),
            status_text="Clearing PCB markers...",
        )

    def _on_close(self, evt: wx.CloseEvent) -> None:
        try:
            if self._sel_timer.IsRunning():
                self._sel_timer.Stop()
            if self.ipc.is_connected:
                threading.Thread(target=self.ipc.clear_markers, daemon=True).start()
        except Exception:
            pass
        evt.Skip()

    # ------------------------------------------------------------------
    # Tab 1: Stackup, DRC & Netclasses
    # ------------------------------------------------------------------
    def _build_tab_stackup(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        hbox = wx.BoxSizer(wx.HORIZONTAL)

        self.stackup_canvas = StackupCrossSectionPanel(panel, size=(340, 420))
        hbox.Add(self.stackup_canvas, 0, wx.EXPAND | wx.ALL, 8)

        rbox = wx.BoxSizer(wx.VERTICAL)
        prow = wx.BoxSizer(wx.HORIZONTAL)
        prow.Add(wx.StaticText(panel, label="Fab Stackup Preset:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.cmb_preset = wx.Choice(panel)
        self.cmb_preset.Bind(wx.EVT_CHOICE, self._on_preset_changed)
        prow.Add(self.cmb_preset, 1, wx.EXPAND)
        rbox.Add(prow, 0, wx.EXPAND | wx.BOTTOM, 6)

        self.lbl_preset_desc = wx.StaticText(panel, label="")
        rbox.Add(self.lbl_preset_desc, 0, wx.EXPAND | wx.BOTTOM, 8)

        rbox.Add(wx.StaticText(panel, label="Netclass Matrix (Width / Diff Gap / Clearance):"), 0, wx.BOTTOM, 4)
        self.grid_netclasses = wx.grid.Grid(panel)
        self.grid_netclasses.CreateGrid(4, 6)
        cols = [
            ("Netclass", 90),
            ("Kind", 55),
            ("Target Z / Current", 115),
            ("Track (mm)", 82),
            ("Diff Gap (mm)", 95),
            ("Clearance (mm)", 98),
        ]
        for idx, (c, cw) in enumerate(cols):
            self.grid_netclasses.SetColLabelValue(idx, c)
            self.grid_netclasses.SetColSize(idx, cw)
        defaults = [
            ("50R_SE", "SE", "50 Ohm", "0.18", "0.00", "0.15"),
            ("90R_USB", "DIFF", "90 Ohm", "0.14", "0.15", "0.15"),
            ("100R_DIFF", "DIFF", "100 Ohm", "0.12", "0.18", "0.15"),
            ("PWR_2A", "PWR", "2.0 A", "0.60", "0.00", "0.20"),
        ]
        for r, row in enumerate(defaults):
            for c, val in enumerate(row):
                self.grid_netclasses.SetCellValue(r, c, val)
        rbox.Add(self.grid_netclasses, 1, wx.EXPAND | wx.BOTTOM, 8)

        brow = wx.BoxSizer(wx.HORIZONTAL)
        self.chk_write_dru = wx.CheckBox(panel, label="Generate .kicad_dru rules")
        self.chk_write_dru.SetValue(True)
        btn_add_nc = wx.Button(panel, label="+ Add Row")
        btn_add_nc.Bind(wx.EVT_BUTTON, lambda _e: self.grid_netclasses.AppendRows(1))
        btn_apply_nc = wx.Button(panel, label="Apply Netclasses Live (IPC)")
        btn_apply_nc.Bind(wx.EVT_BUTTON, self._on_apply_netclasses_live)
        btn_apply_all = wx.Button(panel, label="Apply Stackup + DRC + Netclasses")
        btn_apply_all.Bind(wx.EVT_BUTTON, self._on_apply_stackup)
        brow.Add(self.chk_write_dru, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        brow.Add(btn_add_nc, 0, wx.RIGHT, 6)
        brow.AddStretchSpacer()
        brow.Add(btn_apply_nc, 0, wx.RIGHT, 6)
        brow.Add(btn_apply_all, 0)
        rbox.Add(brow, 0, wx.EXPAND)

        hbox.Add(rbox, 1, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(hbox)
        return panel

    def _apply_loaded_presets(self, res: dict[str, Any]) -> None:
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

    def _collect_netclass_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for r in range(self.grid_netclasses.GetNumberRows()):
            name = self.grid_netclasses.GetCellValue(r, 0).strip()
            if not name:
                continue
            rows.append(
                {
                    "name": name,
                    "kind": self.grid_netclasses.GetCellValue(r, 1).strip(),
                    "track_width_mm": float(self.grid_netclasses.GetCellValue(r, 3) or 0.2),
                    "diff_gap_mm": float(self.grid_netclasses.GetCellValue(r, 4) or 0.0),
                    "clearance_mm": float(self.grid_netclasses.GetCellValue(r, 5) or 0.15),
                }
            )
        return rows

    def _on_apply_netclasses_live(self, _evt: wx.CommandEvent) -> None:
        if not self.ipc.is_connected:
            self.set_status("Connect to an active KiCad PCB first.")
            return
        rows = self._collect_netclass_rows()
        self.runner.run(
            self.ipc.apply_netclasses_live,
            args=(rows,),
            on_success=lambda res: self.set_status(
                f"Applied {res.get('updated_netclasses', 0)} netclasses LIVE to active KiCad project."
                if res.get("ok")
                else f"Live netclass error: {res.get('error')}"
            ),
            on_error=lambda e, _tb: self.set_status(f"Live netclass error: {e}"),
            status_text="Applying netclasses live over IPC...",
        )

    def _on_apply_stackup(self, _evt: wx.CommandEvent) -> None:
        rows = self._collect_netclass_rows()
        preset = self.cmb_preset.GetStringSelection()
        write_dru = self.chk_write_dru.GetValue()
        pcb = self._get_pcb_path()

        def _work() -> dict[str, Any]:
            from tools.kicad_toolkit_core.wrappers import apply_stackup_and_drc_preset, setup_pcb_netclasses

            out: dict[str, Any] = {}
            if self.ipc.is_connected:
                out["live_netclasses"] = self.ipc.apply_netclasses_live(rows)
            if pcb and Path(pcb).is_file():
                dru_target = Path(pcb)
                try:
                    out["stackup"] = apply_stackup_and_drc_preset(
                        pcb, preset=preset, output_pcb=pcb, write_dru=write_dru, force=False
                    )
                except RuntimeError as exc:
                    out["stackup_note"] = str(exc)
                pro = dru_target.with_suffix(".kicad_pro")
                if not self.ipc.is_connected and pro.is_file():
                    out["netclasses"] = setup_pcb_netclasses(pro, pcb_path=pcb)
            return out

        def _done(r: dict[str, Any]) -> None:
            note = r.get("stackup_note")
            if note:
                self.set_status(f"Netclasses applied live. Stackup file write skipped while PCB open: {note}")
            else:
                self.set_status(f"Applied {preset} stackup, DRC & netclasses.")

        self.runner.run(
            _work,
            status_text=f"Applying {preset} stackup, DRC & netclasses...",
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Stackup error: {e}"),
        )

    # ------------------------------------------------------------------
    # Tab 2: Smart Decoupling Fanout & Via Stitch Undoer (100% Live IPC!)
    # ------------------------------------------------------------------
    def _build_tab_fanout_stitch(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Section A — Smart Decoupling Fanout (children parented to box_a!)
        box_a = wx.StaticBox(panel, label="Section A — Smart Decoupling Fanout & Planes (Live IPC)")
        sa = wx.StaticBoxSizer(box_a, wx.VERTICAL)

        self.lbl_plane_status = wx.StaticText(box_a, label="Click 'Scan & Preview Fanout' to inspect the active board live.")
        sa.Add(self.lbl_plane_status, 0, wx.ALL, 4)

        row_a = wx.BoxSizer(wx.HORIZONTAL)
        row_a.Add(wx.StaticText(box_a, label="Stub (mm):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_stub_len = wx.TextCtrl(box_a, value="0.72", size=(52, -1))
        row_a.Add(self.txt_stub_len, 0, wx.RIGHT, 8)
        row_a.Add(wx.StaticText(box_a, label="Via Size/Drill:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_via_sz = wx.TextCtrl(box_a, value="0.55", size=(48, -1))
        self.txt_via_dr = wx.TextCtrl(box_a, value="0.30", size=(48, -1))
        row_a.Add(self.txt_via_sz, 0, wx.RIGHT, 4)
        row_a.Add(self.txt_via_dr, 0, wx.RIGHT, 8)
        self.chk_fill_zones = wx.CheckBox(box_a, label="Refill Zones")
        self.chk_fill_zones.SetValue(True)
        self.chk_skip_conn = wx.CheckBox(box_a, label="Skip Connected Pads")
        self.chk_skip_conn.SetValue(True)
        row_a.Add(self.chk_fill_zones, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        row_a.Add(self.chk_skip_conn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        btn_scan_fan = wx.Button(box_a, label="Scan & Preview Fanout")
        btn_scan_fan.Bind(wx.EVT_BUTTON, self._on_scan_fanout)
        btn_commit_fan = wx.Button(box_a, label="Commit Fanout Live (Ctrl+Z)")
        btn_commit_fan.Bind(wx.EVT_BUTTON, self._on_commit_fanout)
        row_a.AddStretchSpacer()
        row_a.Add(btn_scan_fan, 0, wx.RIGHT, 6)
        row_a.Add(btn_commit_fan, 0)
        sa.Add(row_a, 0, wx.EXPAND | wx.ALL, 4)

        self.list_fanout = wx.ListCtrl(box_a, style=wx.LC_REPORT | wx.BORDER_SUNKEN, size=(-1, 140))
        for idx, (col, w) in enumerate([("Ref", 70), ("Pad", 55), ("Net", 110), ("Status", 120), ("Reason", 240)]):
            self.list_fanout.InsertColumn(idx, col, width=w)
        self.list_fanout.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_fanout_row_select)
        sa.Add(self.list_fanout, 1, wx.EXPAND | wx.ALL, 4)
        vbox.Add(sa, 1, wx.EXPAND | wx.ALL, 6)

        # Section B — Via Stitch Undoer (children parented to box_b!)
        box_b = wx.StaticBox(panel, label="Section B — Via Stitch Undoer (Active Board Live IPC + Two-Way Selection)")
        sb = wx.StaticBoxSizer(box_b, wx.VERTICAL)

        row_b1 = wx.BoxSizer(wx.HORIZONTAL)
        row_b1.Add(wx.StaticText(box_b, label="Target Net(s):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_stitch_nets = wx.TextCtrl(box_b, value="GND", size=(120, -1))
        row_b1.Add(self.txt_stitch_nets, 0, wx.RIGHT, 8)
        row_b1.Add(wx.StaticText(box_b, label="Scope:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_stitch_scope = wx.Choice(box_b, choices=["Whole Board", "Current PCB Selection"])
        self.cmb_stitch_scope.SetSelection(0)
        row_b1.Add(self.cmb_stitch_scope, 0, wx.RIGHT, 8)
        self.chk_prot_locked = wx.CheckBox(box_b, label="Protect locked")
        self.chk_prot_locked.SetValue(True)
        self.chk_prot_thermal = wx.CheckBox(box_b, label="Protect thermal/in-pad")
        self.chk_prot_thermal.SetValue(True)
        self.chk_prot_decap = wx.CheckBox(box_b, label="Protect cap radius (mm):")
        self.chk_prot_decap.SetValue(False)
        self.txt_decap_rad = wx.TextCtrl(box_b, value="1.5", size=(42, -1))
        row_b1.Add(self.chk_prot_locked, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        row_b1.Add(self.chk_prot_thermal, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        row_b1.Add(self.chk_prot_decap, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        row_b1.Add(self.txt_decap_rad, 0, wx.ALIGN_CENTER_VERTICAL)
        sb.Add(row_b1, 0, wx.EXPAND | wx.ALL, 4)

        row_b2 = wx.BoxSizer(wx.HORIZONTAL)
        btn_scan_st = wx.Button(box_b, label="Scan Active Board")
        btn_scan_st.Bind(wx.EVT_BUTTON, self._on_scan_stitch)
        btn_sel_all = wx.Button(box_b, label="Select All")
        btn_sel_all.Bind(wx.EVT_BUTTON, self._on_stitch_select_all)
        btn_sel_none = wx.Button(box_b, label="Select None")
        btn_sel_none.Bind(wx.EVT_BUTTON, self._on_stitch_select_none)
        btn_sync_pcb = wx.Button(box_b, label="Sync from PCB Selection")
        btn_sync_pcb.Bind(wx.EVT_BUTTON, self._on_sync_from_pcb_selection)
        self.chk_auto_sync = wx.CheckBox(box_b, label="Auto-Sync PCB Selection")
        self.chk_auto_sync.SetValue(True)
        self.btn_del_stitch = wx.Button(box_b, label="Delete Checked Vias (0)")
        self.btn_del_stitch.Bind(wx.EVT_BUTTON, self._on_delete_stitch)

        row_b2.Add(btn_scan_st, 0, wx.RIGHT, 6)
        row_b2.Add(btn_sel_all, 0, wx.RIGHT, 4)
        row_b2.Add(btn_sel_none, 0, wx.RIGHT, 4)
        row_b2.Add(btn_sync_pcb, 0, wx.RIGHT, 8)
        row_b2.Add(self.chk_auto_sync, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        row_b2.AddStretchSpacer()
        row_b2.Add(self.btn_del_stitch, 0)
        sb.Add(row_b2, 0, wx.EXPAND | wx.ALL, 4)

        self.lbl_stitch_summary = wx.StaticText(box_b, label="Click 'Scan Active Board' to detect pure zone-to-zone stitching vias.")
        sb.Add(self.lbl_stitch_summary, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        self.list_stitch = wx.ListCtrl(box_b, style=wx.LC_REPORT | wx.BORDER_SUNKEN, size=(-1, 185))
        self.list_stitch.EnableCheckBoxes(True)
        for idx, (col, w) in enumerate([("Delete", 60), ("Net", 95), ("X (mm)", 85), ("Y (mm)", 85), ("Size/Drill", 95), ("UUID", 260)]):
            self.list_stitch.InsertColumn(idx, col, width=w)
        self.list_stitch.Bind(wx.EVT_LIST_ITEM_CHECKED, self._on_stitch_check_changed)
        self.list_stitch.Bind(wx.EVT_LIST_ITEM_UNCHECKED, self._on_stitch_check_changed)
        self.list_stitch.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_stitch_row_select)
        sb.Add(self.list_stitch, 1, wx.EXPAND | wx.ALL, 4)
        vbox.Add(sb, 1, wx.EXPAND | wx.ALL, 6)

        panel.SetSizer(vbox)
        return panel

    # -- Fanout live scan & live commit --
    def _on_scan_fanout(self, _evt: wx.CommandEvent) -> None:
        stub_l = float(self.txt_stub_len.GetValue() or 0.72)
        vsz = float(self.txt_via_sz.GetValue() or 0.55)
        vdr = float(self.txt_via_dr.GetValue() or 0.30)
        skip_conn = self.chk_skip_conn.GetValue()

        def _work() -> dict[str, Any]:
            from tools.kicad_toolkit_core.decoupling import (
                add_decoupling_fanout_and_planes,
                plan_decoupling_fanout_from_rich,
            )

            if self.ipc.is_connected:
                rich = self.ipc.extract_live_rich_board()
                return plan_decoupling_fanout_from_rich(
                    rich,
                    stub_length_mm=stub_l,
                    via_size_mm=vsz,
                    via_drill_mm=vdr,
                    skip_already_connected=skip_conn,
                )
            pcb = self._get_pcb_path()
            if not pcb:
                raise RuntimeError("No active KiCad PCB connected. Open a board in PCB Editor and click Reconnect.")
            return add_decoupling_fanout_and_planes(
                pcb,
                stub_length_mm=stub_l,
                via_size_mm=vsz,
                via_drill_mm=vdr,
                skip_already_connected=skip_conn,
                dry_run=True,
            )

        def _done(res: dict[str, Any]) -> None:
            self._last_fanout_plan = res
            pnote = res.get("plane_detection", {}).get("note", "")
            self.lbl_plane_status.SetLabel(f"Plane Scan: {pnote}")
            self.list_fanout.Freeze()
            try:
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
            finally:
                self.list_fanout.Thaw()
            threading.Thread(
                target=self.ipc.show_fanout_preview,
                args=(res.get("pad_candidates", []),),
                daemon=True,
            ).start()
            n_new = len(res.get("vias_to_add", [])) if "vias_to_add" in res else res.get("added_vias", 0)
            n_skip = len(res.get("skipped_already_connected", []))
            self.set_status(f"Fanout preview: {n_new} new vias, {n_skip} already connected, {len(res.get('skipped_caps', []))} blocked.")

        self.runner.run(
            _work,
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Fanout scan error: {e}"),
            status_text="Scanning active board for decoupling fanout...",
        )

    def _on_commit_fanout(self, _evt: wx.CommandEvent) -> None:
        fill_z = self.chk_fill_zones.GetValue()

        def _work() -> dict[str, Any]:
            from tools.kicad_toolkit_core.decoupling import (
                add_decoupling_fanout_and_planes,
                plan_decoupling_fanout_from_rich,
            )

            if self.ipc.is_connected:
                plan = self._last_fanout_plan
                if not plan or "vias_to_add" not in plan:
                    rich = self.ipc.extract_live_rich_board()
                    plan = plan_decoupling_fanout_from_rich(
                        rich,
                        stub_length_mm=float(self.txt_stub_len.GetValue() or 0.72),
                        via_size_mm=float(self.txt_via_sz.GetValue() or 0.55),
                        via_drill_mm=float(self.txt_via_dr.GetValue() or 0.30),
                        skip_already_connected=self.chk_skip_conn.GetValue(),
                    )
                self.ipc.clear_markers()
                return self.ipc.apply_fanout_live(
                    plan.get("tracks_to_add", []),
                    plan.get("vias_to_add", []),
                    plan.get("zones_to_add", []),
                    fill_zones=fill_z,
                )
            pcb = self._get_pcb_path()
            if not pcb:
                raise RuntimeError("No active KiCad PCB connected.")
            return add_decoupling_fanout_and_planes(
                pcb,
                output_pcb=pcb,
                stub_length_mm=float(self.txt_stub_len.GetValue() or 0.72),
                via_size_mm=float(self.txt_via_sz.GetValue() or 0.55),
                via_drill_mm=float(self.txt_via_dr.GetValue() or 0.30),
                fill_zones=fill_z,
                skip_already_connected=self.chk_skip_conn.GetValue(),
                dry_run=False,
            )

        self.runner.run(
            _work,
            on_success=lambda r: self.set_status(
                f"Committed fanout LIVE (1 Ctrl+Z step): +{r.get('added_vias', 0)} vias, +{r.get('added_tracks', 0)} stubs, +{r.get('added_zones', 0)} zones."
            ),
            on_error=lambda e, _tb: self.set_status(f"Commit fanout error: {e}"),
            status_text="Committing decoupling fanout live to PCB...",
        )

    def _on_fanout_row_select(self, evt: wx.ListEvent) -> None:
        ref = self.list_fanout.GetItemText(evt.GetIndex(), 0)
        if ref:
            threading.Thread(target=self.ipc.highlight_refs, args=([ref],), daemon=True).start()

    # -- Via Stitch Undoer: Live Scan, Two-Way Selection & Live Delete --
    def _checked_stitch_uuids(self) -> list[str]:
        out: list[str] = []
        for i in range(self.list_stitch.GetItemCount()):
            if self.list_stitch.IsItemChecked(i) and i < len(self._stitch_row_uuids):
                out.append(self._stitch_row_uuids[i])
        return out

    def _update_delete_button_label(self) -> None:
        n = len(self._checked_stitch_uuids())
        self.btn_del_stitch.SetLabel(f"Delete Checked Vias ({n})")

    def _push_checked_to_pcb_selection(self) -> None:
        if not self.ipc.is_connected:
            return
        uuids = self._checked_stitch_uuids()
        self._last_polled_pcb_sel = set(uuids)
        if self.ipc.client.info.mode == "mock":
            self.ipc.highlight_vias(uuids)
        else:
            threading.Thread(target=self.ipc.highlight_vias, args=(uuids,), daemon=True).start()

    def _apply_pcb_selection_to_table(self, pcb_sel_uuids: set[str]) -> int:
        self._syncing_selection = True
        matched = 0
        self.list_stitch.Freeze()
        try:
            for i, uid in enumerate(self._stitch_row_uuids):
                is_sel = uid in pcb_sel_uuids
                self.list_stitch.CheckItem(i, is_sel)
                if is_sel:
                    matched += 1
        finally:
            self.list_stitch.Thaw()
            self._syncing_selection = False
        self._update_delete_button_label()
        return matched

    def _on_scan_stitch(self, _evt: wx.CommandEvent) -> None:
        nets = self.txt_stitch_nets.GetValue().strip() or "GND"
        decap_r = float(self.txt_decap_rad.GetValue() or 1.5) if self.chk_prot_decap.GetValue() else 0.0
        scope_sel_only = self.cmb_stitch_scope.GetSelection() == 1
        prot_locked = self.chk_prot_locked.GetValue()
        prot_thermal = self.chk_prot_thermal.GetValue()

        def _work() -> dict[str, Any]:
            from tools.kicad_toolkit_core.via_stitch import remove_stitching_vias, scan_stitching_vias_from_rich

            if self.ipc.is_connected:
                rich = self.ipc.extract_live_rich_board()
                sel_uuids = list(self.ipc.get_selected_via_uuids()) if scope_sel_only else None
                return scan_stitching_vias_from_rich(
                    rich,
                    target_nets=nets,
                    protect_locked=prot_locked,
                    protect_thermal_pad_vias=prot_thermal,
                    protect_decoupling_radius_mm=decap_r,
                    selected_via_uuids=sel_uuids,
                )
            pcb = self._get_pcb_path()
            if not pcb:
                raise RuntimeError("No active KiCad PCB connected. Open a board in PCB Editor and click 'Reconnect'.")
            return remove_stitching_vias(
                pcb,
                target_nets=nets,
                dry_run=True,
                protect_locked=prot_locked,
                protect_thermal_pad_vias=prot_thermal,
                protect_decoupling_radius_mm=decap_r,
            )

        def _done(res: dict[str, Any]) -> None:
            self._last_stitch_scan = res
            self.lbl_stitch_summary.SetLabel(res.get("summary_text", ""))
            self._syncing_selection = True
            self.list_stitch.Freeze()
            self.list_stitch.DeleteAllItems()
            self._stitch_row_uuids = []
            try:
                for v in res.get("stitching_vias", []):
                    uid = str(v["uuid"])
                    self._stitch_row_uuids.append(uid)
                    row = self.list_stitch.InsertItem(self.list_stitch.GetItemCount(), "Yes")
                    self.list_stitch.SetItem(row, 1, str(v["net"]))
                    self.list_stitch.SetItem(row, 2, f"{v['x']:.3f}")
                    self.list_stitch.SetItem(row, 3, f"{v['y']:.3f}")
                    self.list_stitch.SetItem(row, 4, f"{v['size_mm']:.2f}/{v['drill_mm']:.2f}")
                    self.list_stitch.SetItem(row, 5, uid)
                    self.list_stitch.SetItemBackgroundColour(row, wx_colour("red_bg"))
                    self.list_stitch.CheckItem(row, True)
            finally:
                self.list_stitch.Thaw()
                self._syncing_selection = False
            self._update_delete_button_label()
            self._push_checked_to_pcb_selection()
            self.set_status(res.get("summary_text", "Scan complete.") + " — uncheck rows or Ctrl+Click on PCB to keep any via.")

        self.runner.run(
            _work,
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Stitch scan error: {e}"),
            status_text="Scanning active board for stitching vias...",
        )

    def _on_stitch_select_all(self, _evt: wx.CommandEvent) -> None:
        self._syncing_selection = True
        self.list_stitch.Freeze()
        try:
            for i in range(self.list_stitch.GetItemCount()):
                self.list_stitch.CheckItem(i, True)
        finally:
            self.list_stitch.Thaw()
            self._syncing_selection = False
        self._update_delete_button_label()
        self._push_checked_to_pcb_selection()
        self.set_status(f"Selected all {len(self._stitch_row_uuids)} stitching vias on PCB.")

    def _on_stitch_select_none(self, _evt: wx.CommandEvent) -> None:
        self._syncing_selection = True
        self.list_stitch.Freeze()
        try:
            for i in range(self.list_stitch.GetItemCount()):
                self.list_stitch.CheckItem(i, False)
        finally:
            self.list_stitch.Thaw()
            self._syncing_selection = False
        self._update_delete_button_label()
        self._push_checked_to_pcb_selection()
        self.set_status("Cleared stitching via selection.")

    def _on_sync_from_pcb_selection(self, _evt: wx.CommandEvent) -> None:
        if not self.ipc.is_connected or not self._stitch_row_uuids:
            return
        if self.ipc.client.info.mode == "mock":
            pcb_sel = self.ipc.get_selected_via_uuids()
            matched = self._apply_pcb_selection_to_table(pcb_sel)
            self._last_polled_pcb_sel = pcb_sel
            self.set_status(f"Synced from PCB canvas: {matched} of {len(self._stitch_row_uuids)} stitching vias checked.")
            return

        def _done(pcb_sel: set[str]) -> None:
            matched = self._apply_pcb_selection_to_table(pcb_sel)
            self._last_polled_pcb_sel = pcb_sel
            self.set_status(f"Synced from PCB canvas: {matched} of {len(self._stitch_row_uuids)} stitching vias checked.")

        self.runner.run(self.ipc.get_selected_via_uuids, on_success=_done, status_text="Syncing from PCB selection...")

    def _on_poll_pcb_selection(self, _evt: wx.TimerEvent) -> None:
        if (
            self._syncing_selection
            or self._poll_inflight
            or not self.ipc.is_connected
            or not self._stitch_row_uuids
            or not self.chk_auto_sync.GetValue()
            or self.notebook.GetSelection() != 1
        ):
            return
        self._poll_inflight = True

        def _bg() -> None:
            try:
                pcb_sel = self.ipc.get_selected_via_uuids()
                if pcb_sel != self._last_polled_pcb_sel:
                    wx.CallAfter(self._finish_poll_sync, pcb_sel)
            except Exception:
                pass
            finally:
                self._poll_inflight = False

        threading.Thread(target=_bg, daemon=True).start()

    def _finish_poll_sync(self, pcb_sel: set[str]) -> None:
        if not self or self.IsBeingDeleted() or self._syncing_selection:
            return
        self._last_polled_pcb_sel = pcb_sel
        self._apply_pcb_selection_to_table(pcb_sel)

    def _on_stitch_check_changed(self, _evt: wx.ListEvent) -> None:
        if self._syncing_selection:
            return
        self._update_delete_button_label()
        self._push_checked_to_pcb_selection()

    def _on_stitch_row_select(self, evt: wx.ListEvent) -> None:
        if self._syncing_selection:
            return
        idx = evt.GetIndex()
        if 0 <= idx < len(self._stitch_row_uuids):
            uid = self._stitch_row_uuids[idx]
            self._last_polled_pcb_sel = {uid}
            threading.Thread(target=self.ipc.highlight_vias, args=([uid],), daemon=True).start()

    def _on_delete_stitch(self, _evt: wx.CommandEvent) -> None:
        uuids = self._checked_stitch_uuids()
        if not uuids:
            self.set_status("No stitching vias checked — click 'Scan Active Board' or 'Select All' first.")
            return
        fill_z = self.chk_fill_zones.GetValue()

        def _work() -> dict[str, Any]:
            if self.ipc.is_connected:
                deleted = self.ipc.delete_vias(uuids, refill_zones=fill_z)
                return {"ok": True, "deleted_count": deleted, "deleted_uuids": set(uuids), "mode": "ipc"}
            from tools.kicad_toolkit_core.via_stitch import remove_stitching_vias

            pcb = self._get_pcb_path()
            if not pcb:
                raise RuntimeError("No active KiCad PCB connected.")
            excl = [u for u in self._stitch_row_uuids if u not in set(uuids)]
            res = remove_stitching_vias(
                pcb,
                target_nets=self.txt_stitch_nets.GetValue().strip() or "GND",
                output_pcb=pcb,
                dry_run=False,
                protect_locked=self.chk_prot_locked.GetValue(),
                protect_thermal_pad_vias=self.chk_prot_thermal.GetValue(),
                protect_decoupling_radius_mm=(
                    float(self.txt_decap_rad.GetValue() or 1.5) if self.chk_prot_decap.GetValue() else 0.0
                ),
                exclude_via_uuids=excl,
                refill_zones=fill_z,
            )
            res["deleted_uuids"] = set(uuids)
            return res

        def _done(r: dict[str, Any]) -> None:
            deleted_set = r.get("deleted_uuids", set())
            n = int(r.get("deleted_count", 0))
            if n > 0:
                self._syncing_selection = True
                self.list_stitch.Freeze()
                try:
                    for i in range(self.list_stitch.GetItemCount() - 1, -1, -1):
                        if self._stitch_row_uuids[i] in deleted_set:
                            self.list_stitch.DeleteItem(i)
                            self._stitch_row_uuids.pop(i)
                finally:
                    self.list_stitch.Thaw()
                    self._syncing_selection = False
                self._update_delete_button_label()
                self._last_polled_pcb_sel = set()
                self.lbl_stitch_summary.SetLabel(
                    f"Deleted {n} stitching via(s) LIVE (press Ctrl+Z in PCB Editor to undo). {len(self._stitch_row_uuids)} remaining."
                )
                self.set_status(f"Deleted {n} stitching via(s) LIVE in 1 undo step.")
            else:
                self.set_status("0 vias matched on board — click 'Scan Active Board' to refresh via list.")

        self.runner.run(
            _work,
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Delete stitching vias error: {e}"),
            status_text=f"Deleting {len(uuids)} stitching vias live...",
        )

    # ------------------------------------------------------------------
    # Tab 3: Silkscreen RefDes & Leader Arrows (Live IPC Commit!)
    # ------------------------------------------------------------------
    def _build_tab_silkscreen(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        crow = wx.BoxSizer(wx.HORIZONTAL)
        crow.Add(wx.StaticText(panel, label="Scope:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_silk_scope = wx.Choice(panel, choices=["Whole Board", "Current PCB Selection"])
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
        btn_acc = wx.Button(panel, label="Accept & Commit Live (Ctrl+Z)")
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
        if not pcb or not Path(pcb).is_file():
            self.set_status("Save/open a .kicad_pcb file first so silkscreen courtyards can be solved.")
            return
        staged = Path(tempfile.gettempdir()) / "kicad_toolkit_silk_preview.kicad_pcb"
        use_sel = self.ipc.is_connected and self.cmb_silk_scope.GetSelection() == 1
        enable_arrows = self.chk_silk_arrows.GetValue()
        fab_fb = self.chk_silk_fab.GetValue()
        margin = float(self.txt_silk_margin.GetValue() or 0.18)

        def _work() -> dict[str, Any]:
            from tools.kicad_toolkit_core.wrappers import place_refdes_and_arrows

            refs = list(self.ipc.get_selected_refs()) if use_sel else None
            return place_refdes_and_arrows(
                pcb,
                refs=refs,
                enable_callout_arrows=enable_arrows,
                assembly_fallback=fab_fb,
                pad_clearance_mm=margin,
                output_pcb=str(staged),
            )

        def _done(res: dict[str, Any]) -> None:
            self._last_silk_preview = res
            placed = res.get("placed_count", res.get("placed", 0))
            arrows = res.get("arrow_count", res.get("arrows", 0))
            unres = res.get("unresolved_count", len(res.get("unresolved", [])))
            self.lbl_silk_stats.SetLabel(f"Placed: {placed}  |  Leader Arrows: {arrows}  |  Unresolved: {unres}")
            self.txt_silk_log.SetValue(str(res))
            threading.Thread(
                target=self.ipc.show_refdes_preview,
                args=(res.get("placements", []), res.get("arrow_lines", [])),
                daemon=True,
            ).start()
            self.set_status("Silkscreen preview rendered on User.Comments.")

        self.runner.run(
            _work,
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Silkscreen preview error: {e}"),
            status_text="Solving CP-SAT RefDes silkscreen placement...",
        )

    def _on_commit_silk(self, _evt: wx.CommandEvent) -> None:
        enable_arrows = self.chk_silk_arrows.GetValue()
        fab_fb = self.chk_silk_fab.GetValue()
        margin = float(self.txt_silk_margin.GetValue() or 0.18)

        def _work() -> dict[str, Any]:
            if self.ipc.is_connected and self._last_silk_preview:
                self.ipc.clear_markers()
                return self.ipc.apply_silkscreen_live(
                    self._last_silk_preview.get("placements", []),
                    self._last_silk_preview.get("arrow_lines", []),
                )
            from tools.kicad_toolkit_core.wrappers import place_refdes_and_arrows

            pcb = self._get_pcb_path()
            if not pcb:
                raise RuntimeError("Run Preview first or connect to an active PCB.")
            return place_refdes_and_arrows(
                pcb,
                enable_callout_arrows=enable_arrows,
                assembly_fallback=fab_fb,
                pad_clearance_mm=margin,
                output_pcb=pcb,
            )

        self.runner.run(
            _work,
            on_success=lambda r: self.set_status(
                f"Committed RefDes & leader arrows LIVE (1 Ctrl+Z step): {r.get('updated_refdes', 0)} RefDes, {r.get('added_arrows', 0)} arrows."
            ),
            on_error=lambda e, _tb: self.set_status(f"Silkscreen commit error: {e}"),
            status_text="Committing RefDes silkscreen placement live...",
        )

    # ------------------------------------------------------------------
    # Tab 4: PDN Impedance Inspector (QSPICE / LTspice)
    # ------------------------------------------------------------------
    def _build_tab_pdn(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        srow = wx.BoxSizer(wx.HORIZONTAL)
        srow.Add(wx.StaticText(panel, label="Engine:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_sim_engine = wx.Choice(panel, choices=["auto", "qspice", "ltspice", "none"])
        self.cmb_sim_engine.SetSelection(0)
        srow.Add(self.cmb_sim_engine, 0, wx.RIGHT, 10)
        self.lbl_qspice_badge = wx.StaticText(panel, label="QSPICE: ...")
        self.lbl_ltspice_badge = wx.StaticText(panel, label="LTspice: ...")
        srow.Add(self.lbl_qspice_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        srow.Add(self.lbl_ltspice_badge, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        srow.Add(wx.StaticText(panel, label="Sim Path:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_sim_path = wx.TextCtrl(panel, value="", size=(160, -1))
        btn_pick_sim = wx.Button(panel, label="...")
        btn_pick_sim.Bind(wx.EVT_BUTTON, self._on_pick_sim_exe)
        srow.Add(self.txt_sim_path, 0, wx.RIGHT, 4)
        srow.Add(btn_pick_sim, 0, wx.RIGHT, 10)
        srow.Add(wx.StaticText(panel, label="Vendor SPICE Dir:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_vendor_dir = wx.TextCtrl(panel, value="", size=(160, -1))
        btn_pick_vdir = wx.Button(panel, label="...")
        btn_pick_vdir.Bind(wx.EVT_BUTTON, self._on_pick_vendor_dir)
        srow.Add(self.txt_vendor_dir, 1, wx.RIGHT, 4)
        srow.Add(btn_pick_vdir, 0)
        vbox.Add(srow, 0, wx.EXPAND | wx.ALL, 6)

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

        self.pdn_plot = PdnImpedancePlotPanel(panel, on_peak_click=self._on_pdn_peak_click, size=(-1, 230))
        vbox.Add(self.pdn_plot, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.list_pdn_caps = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN, size=(-1, 170))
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

    def _apply_simulator_badges(self, sims: dict[str, Any]) -> None:
        self.lbl_qspice_badge.SetLabel("QSPICE: Found" if sims["qspice"]["found"] else "QSPICE: Not Found")
        self.lbl_qspice_badge.SetForegroundColour(
            wx_colour("green_fg") if sims["qspice"]["found"] else wx_colour("gray_fg")
        )
        self.lbl_ltspice_badge.SetLabel("LTspice: Found" if sims["ltspice"]["found"] else "LTspice: Not Found")
        self.lbl_ltspice_badge.SetForegroundColour(
            wx_colour("green_fg") if sims["ltspice"]["found"] else wx_colour("gray_fg")
        )

    def _refresh_simulator_badges(self) -> None:
        from tools.kicad_toolkit_core.pdn_sim import detect_simulators

        custom = self.txt_sim_path.GetValue().strip() or None
        q_custom = custom if custom and "qspice" in custom.lower() else None
        l_custom = custom if custom and "ltspice" in custom.lower() else None
        self._apply_simulator_badges(detect_simulators(custom_qspice_path=q_custom, custom_ltspice_path=l_custom))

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
        if not pcb or not Path(pcb).is_file():
            self.set_status("No active .kicad_pcb file found — open a board in PCB Editor or pick an offline file.")
            return
        engine = self.cmb_sim_engine.GetStringSelection()
        custom = self.txt_sim_path.GetValue().strip() or None
        vdir = self.txt_vendor_dir.GetValue().strip()
        vdirs = [vdir] if vdir else None
        z_target = float(self.txt_z_target_mohm.GetValue() or 500.0) / 1000.0
        rail = self.txt_pdn_rail.GetValue().strip()
        ic = self.txt_pdn_ic.GetValue().strip()
        f0 = float(self.txt_f_start.GetValue() or 1e3)
        f1 = float(self.txt_f_stop.GetValue() or 500e6)

        def _work() -> dict[str, Any]:
            from tools.kicad_toolkit_core.pdn_sim import sim_pdn_from_placement

            return sim_pdn_from_placement(
                pcb,
                rail,
                ic,
                target_impedance_ohm=z_target,
                f_start_hz=f0,
                f_stop_hz=f1,
                run_qspice=engine != "none",
                simulator=engine,
                custom_qspice_path=custom if custom and "qspice" in custom.lower() else None,
                custom_ltspice_path=custom if custom and "ltspice" in custom.lower() else None,
                vendor_model_dirs=vdirs,
            )

        def _done(res: dict[str, Any]) -> None:
            self._last_pdn_result = res
            self.list_pdn_caps.Freeze()
            try:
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
            finally:
                self.list_pdn_caps.Thaw()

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
            _work,
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"PDN simulation error: {e}"),
            status_text="Extracting PDN parasitics & running SPICE AC sweep...",
        )

    def _on_pdn_cap_select(self, evt: wx.ListEvent) -> None:
        ref = self.list_pdn_caps.GetItemText(evt.GetIndex(), 0)
        if ref:
            threading.Thread(target=self.ipc.highlight_refs, args=([ref],), daemon=True).start()

    def _on_pdn_peak_click(self, freq_mhz: float, z_ohm: float) -> None:
        if not self._last_pdn_result:
            return
        caps = sorted(
            self._last_pdn_result.get("capacitors", []),
            key=lambda c: -float(c.get("l_mount_total_nh", 0.0)),
        )
        worst = [c["ref"] for c in caps[:3]]
        threading.Thread(target=self.ipc.highlight_refs, args=(worst,), daemon=True).start()
        self.set_status(f"Peak {z_ohm:.3f} Ω @ {freq_mhz:.2f} MHz — highlighted highest-inductance caps: {', '.join(worst)}")

    def _on_open_sim_gui(self, _evt: wx.CommandEvent) -> None:
        if not self._last_pdn_result or not self._last_pdn_result.get("cir_path"):
            self.set_status("Run PDN Sweep first to generate a .cir testbench.")
            return
        from tools.kicad_toolkit_core.pdn_sim import open_in_simulator_gui

        res = open_in_simulator_gui(
            self._last_pdn_result["cir_path"],
            engine=self.cmb_sim_engine.GetStringSelection(),
        )
        if res.get("ok"):
            self.set_status(f"Opened testbench in {res['engine'].upper()} GUI.")
        else:
            self.set_status(res.get("error", "Could not launch simulator GUI."))
