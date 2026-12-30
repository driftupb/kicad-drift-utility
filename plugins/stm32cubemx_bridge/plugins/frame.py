"""Plugin 4 — STM32CubeMX Pin Bridge (wxPython Frame + Sidecar Crop Viewer + Mismatch Badges)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from tools.kicad_gui_plugins.common_ui.crop_viewer import SidecarCropViewer
from tools.kicad_gui_plugins.common_ui.theme import wx_colour
from tools.kicad_gui_plugins.common_ui.win_host import attach_to_kicad_window, set_always_on_top
from tools.kicad_gui_plugins.common_ui.worker import BackgroundTaskRunner
from tools.kicad_toolkit_core.sch_badges import (
    SchematicBadgeSpec,
    clear_all_badges,
    inject_badges,
    list_active_badges,
)
from tools.kicad_toolkit_core.sch_crop import render_sidecar_crop
from tools.kicad_toolkit_core.wrappers import compare_kicad_with_ioc2, discover_cubemx_files


class Stm32CubeMxBridgeFrame(wx.Frame):
    """Side-by-side STM32CubeMX vs KiCad Schematic pin verifier with dismissible mismatch badges."""

    def __init__(
        self,
        parent: wx.Window | None = None,
        *,
        sch_path: str | Path | None = None,
        ioc_path: str | Path | None = None,
    ) -> None:
        super().__init__(parent, title="Drift STM32CubeMX Pin Bridge — KiCad Toolkit", size=(1160, 700))
        self._win_attach = attach_to_kicad_window(
            self, title_hints=("Schematic Editor", "KiCad"), hide_from_taskbar=True
        )
        self.sch_path = str(Path(sch_path).resolve()) if sch_path else ""
        self.ioc_path = str(Path(ioc_path).resolve()) if ioc_path else ""
        self.runner = BackgroundTaskRunner(on_status=self.set_status)
        self._last_compare: dict[str, Any] = {}
        self._pin_rows: list[dict[str, Any]] = []

        self.Freeze()
        try:
            self._build_ui()
        finally:
            self.Thaw()
        wx.CallAfter(self._deferred_init)

    def _deferred_init(self) -> None:
        if not self or self.IsBeingDeleted():
            return

        def _bg() -> tuple[str, list[str]]:
            sch = self.sch_path
            if not sch:
                from tools.kicad_toolkit_core.pcb_ipc import detect_open_kicad_project

                sch = detect_open_kicad_project().get("sch_path", "")
            iocs = discover_cubemx_files(Path(sch).parent) if (sch and not self.ioc_path and Path(sch).is_file()) else []
            return sch, iocs

        def _done(res: tuple[str, list[str]]) -> None:
            if not self or self.IsBeingDeleted():
                return
            sch, iocs = res
            if sch and not self.txt_sch.GetValue().strip():
                self.sch_path = sch
                self.txt_sch.SetValue(sch)
            if iocs and not self.cmb_ioc.GetValue().strip():
                self.cmb_ioc.Clear()
                for f in iocs:
                    self.cmb_ioc.Append(f)
                self.cmb_ioc.SetValue(iocs[0])
                self.ioc_path = iocs[0]
                self.set_status(f"Auto-discovered {len(iocs)} CubeMX file(s).")
            self._update_badge_button()

        self.runner.run(_bg, on_success=_done, status_text="Detecting active KiCad schematic & CubeMX files...")

    def _project_dir(self) -> Path | None:
        p = self.txt_sch.GetValue().strip()
        return Path(p).resolve().parent if p else None

    def _build_ui(self) -> None:
        root = wx.Panel(self)
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Header controls
        hdr = wx.Panel(root)
        hdr.SetBackgroundColour(wx_colour("header_bg"))
        hs = wx.BoxSizer(wx.HORIZONTAL)

        lbl_s = wx.StaticText(hdr, label="Schematic:")
        lbl_s.SetForegroundColour(wx_colour("header_fg"))
        self.txt_sch = wx.TextCtrl(hdr, value=self.sch_path, size=(230, -1))
        btn_bs = wx.Button(hdr, label="...")
        btn_bs.Bind(wx.EVT_BUTTON, self._on_browse_sch)

        lbl_i = wx.StaticText(hdr, label="CubeMX (.ioc/.ioc2):")
        lbl_i.SetForegroundColour(wx_colour("header_fg"))
        self.cmb_ioc = wx.ComboBox(hdr, value=self.ioc_path, size=(230, -1))
        btn_bi = wx.Button(hdr, label="...")
        btn_bi.Bind(wx.EVT_BUTTON, self._on_browse_ioc)

        btn_cmp = wx.Button(hdr, label="Compare Pinout")
        btn_cmp.Bind(wx.EVT_BUTTON, self._on_compare)
        btn_pin = wx.Button(hdr, label="Pin Mismatches to Schematic")
        btn_pin.Bind(wx.EVT_BUTTON, self._on_pin_mismatches)
        self.btn_clear = wx.Button(hdr, label="Clear All (0)")
        self.btn_clear.Bind(wx.EVT_BUTTON, self._on_clear_badges)
        self.chk_pin_top = wx.CheckBox(hdr, label="Pin Top")
        self.chk_pin_top.SetForegroundColour(wx_colour("header_fg"))
        self.chk_pin_top.SetValue(not self._win_attach.get("attached", False))
        if self.chk_pin_top.GetValue():
            set_always_on_top(self, True)
        self.chk_pin_top.Bind(wx.EVT_CHECKBOX, lambda _e: set_always_on_top(self, self.chk_pin_top.GetValue()))

        for w, prop in [
            (lbl_s, 0), (self.txt_sch, 1), (btn_bs, 0),
            (lbl_i, 0), (self.cmb_ioc, 1), (btn_bi, 0),
            (btn_cmp, 0), (btn_pin, 0), (self.btn_clear, 0), (self.chk_pin_top, 0),
        ]:
            hs.Add(w, prop, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hdr.SetSizer(hs)
        vbox.Add(hdr, 0, wx.EXPAND)

        self.lbl_summary = wx.StaticText(root, label="Select a KiCad schematic and .ioc/.ioc2 file, then click Compare Pinout.")
        vbox.Add(self.lbl_summary, 0, wx.ALL, 6)

        # Splitter: Pin Table (left) + Sidecar Crop Viewer (right)
        splitter = wx.SplitterWindow(root, style=wx.SP_LIVE_UPDATE | wx.SP_3D)
        self.list_pins = wx.ListCtrl(splitter, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        cols = [
            ("Pin", 80),
            ("CubeMX Function", 170),
            ("KiCad Net (thru Series R)", 200),
            ("Series R", 95),
            ("Status", 145),
        ]
        for idx, (c, w) in enumerate(cols):
            self.list_pins.InsertColumn(idx, c, width=w)
        self.list_pins.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_pin_selected)

        self.crop_viewer = SidecarCropViewer(splitter, size=(420, 560))
        splitter.SplitVertically(self.list_pins, self.crop_viewer, sashPosition=710)
        splitter.SetMinimumPaneSize(260)
        vbox.Add(splitter, 1, wx.EXPAND | wx.ALL, 4)
        root.SetSizer(vbox)

        self.CreateStatusBar()
        self.set_status("Ready.")

    def set_status(self, msg: str) -> None:
        if self.GetStatusBar():
            self.SetStatusText(msg)

    def _update_badge_button(self) -> None:
        pdir = self._project_dir()
        n = list_active_badges(pdir).get("total_active", 0) if (pdir and pdir.is_dir()) else 0
        self.btn_clear.SetLabel(f"Clear All ({n})")

    def _auto_discover_ioc(self) -> None:
        pdir = self._project_dir()
        if not pdir:
            return
        found = discover_cubemx_files(pdir)
        self.cmb_ioc.Clear()
        for f in found:
            self.cmb_ioc.Append(f)
        if found:
            self.cmb_ioc.SetValue(found[0])
            self.ioc_path = found[0]
            self.set_status(f"Auto-discovered {len(found)} CubeMX file(s).")

    def _on_browse_sch(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(self, "Select Root Schematic", wildcard="KiCad Schematic (*.kicad_sch)|*.kicad_sch") as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_sch.SetValue(dlg.GetPath())
                self.sch_path = dlg.GetPath()
                self._auto_discover_ioc()
                self._update_badge_button()

    def _on_browse_ioc(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(self, "Select STM32CubeMX Project", wildcard="CubeMX (*.ioc;*.ioc2)|*.ioc;*.ioc2") as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.cmb_ioc.SetValue(dlg.GetPath())
                self.ioc_path = dlg.GetPath()

    def _on_compare(self, _evt: wx.CommandEvent) -> None:
        sch = self.txt_sch.GetValue().strip()
        ioc = self.cmb_ioc.GetValue().strip()
        if not sch or not ioc:
            self.set_status("Select both a KiCad schematic and a .ioc/.ioc2 file.")
            return

        def _done(res: dict[str, Any]) -> None:
            self._last_compare = res
            rows: list[dict[str, Any]] = []
            for p in res.get("pins", res.get("comparisons", [])):
                rows.append(p)
            if not rows:
                for m in res.get("mismatches", []):
                    rows.append({**m, "status": "MISMATCH"})
                for okp in res.get("matches", []):
                    rows.append({**okp, "status": "MATCH"})
            self._pin_rows = rows
            self.list_pins.DeleteAllItems()
            for rdata in rows:
                pin = str(rdata.get("pin", rdata.get("pin_name", "")))
                mx_fn = str(rdata.get("cubemx_signal", rdata.get("ioc_signal", rdata.get("cubemx_function", ""))))
                k_net = str(rdata.get("kicad_net", rdata.get("net", "")))
                ser_r = str(rdata.get("series_resistor", rdata.get("series_r", "")))
                st = str(rdata.get("status", "OK")).upper()
                idx = self.list_pins.InsertItem(self.list_pins.GetItemCount(), pin)
                self.list_pins.SetItem(idx, 1, mx_fn)
                self.list_pins.SetItem(idx, 2, k_net)
                self.list_pins.SetItem(idx, 3, ser_r)
                self.list_pins.SetItem(idx, 4, st)
                if "MISMATCH" in st or "ERROR" in st or "CONFLICT" in st:
                    self.list_pins.SetItemBackgroundColour(idx, wx_colour("red_bg"))
                elif "WARN" in st or "UNASSIGNED" in st:
                    self.list_pins.SetItemBackgroundColour(idx, wx_colour("amber_bg"))
                else:
                    self.list_pins.SetItemBackgroundColour(idx, wx_colour("green_bg"))
            mcu = res.get("mcu_ref", "MCU")
            mm_cnt = len(res.get("mismatches", []))
            self.lbl_summary.SetLabel(f"MCU: {mcu}  |  Total Pins: {len(rows)}  |  Mismatches: {mm_cnt}")
            self.set_status(f"CubeMX comparison complete ({mm_cnt} mismatches).")

        self.runner.run(
            compare_kicad_with_ioc2,
            args=(sch, ioc),
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Comparison error: {e}"),
            status_text="Comparing KiCad schematic against STM32CubeMX pinout...",
        )

    def _on_pin_selected(self, evt: wx.ListEvent) -> None:
        idx = evt.GetIndex()
        sch = self.txt_sch.GetValue().strip()
        if not sch or idx < 0 or idx >= len(self._pin_rows):
            return
        row = self._pin_rows[idx]
        mcu_ref = str(self._last_compare.get("mcu_ref", "U1"))
        st = str(row.get("status", "")).upper()
        col = "red" if ("MISMATCH" in st or "ERROR" in st) else ("amber" if "WARN" in st else "teal")
        lbl = f"{row.get('pin', '')}: MX={row.get('cubemx_signal', '')} / Sch={row.get('kicad_net', '')}"

        def _done(res: dict[str, Any]) -> None:
            overlays = []
            if res.get("ok") and mcu_ref in res.get("ref_positions_px", {}):
                px, py = res["ref_positions_px"][mcu_ref]
                overlays.append({"x_px": px, "y_px": py, "label": lbl[:52], "color": col})
            self.crop_viewer.set_crop_result(res, overlays=overlays, caption=f"{mcu_ref} — {row.get('pin', '')}")

        self.runner.run(render_sidecar_crop, args=(sch,), kwargs={"focus_refs": [mcu_ref]}, on_success=_done, status_text=f"Rendering MCU preview for {row.get('pin', '')}...")

    def _on_pin_mismatches(self, _evt: wx.CommandEvent) -> None:
        pdir = self._project_dir()
        sch = self.txt_sch.GetValue().strip()
        if not pdir or not sch or not self._pin_rows:
            return
        mcu_ref = str(self._last_compare.get("mcu_ref", "U1"))
        # Auto-clear stale CubeMX badges first so resolved ones disappear automatically!
        clear_all_badges(pdir, category="cubemx")
        specs: list[SchematicBadgeSpec] = []
        for row in self._pin_rows:
            st = str(row.get("status", "")).upper()
            if "MISMATCH" not in st and "ERROR" not in st and "WARN" not in st:
                continue
            pin = str(row.get("pin", ""))
            mx_fn = str(row.get("cubemx_signal", row.get("ioc_signal", "")))
            k_net = str(row.get("kicad_net", row.get("net", "")))
            specs.append(
                SchematicBadgeSpec(
                    sheet_path=sch,
                    text=f"{pin}: CubeMX={mx_fn} != Sch={k_net}",
                    color="red" if ("MISMATCH" in st or "ERROR" in st) else "amber",
                    category="cubemx",
                    severity="error" if "MISMATCH" in st else "warning",
                    target_ref=mcu_ref,
                    target_pin=pin,
                )
            )
        if specs:
            inject_badges(pdir, specs)
        self._update_badge_button()
        self.set_status(f"Pinned {len(specs)} STM32 mismatch badge(s) on {mcu_ref}.")

    def _on_clear_badges(self, _evt: wx.CommandEvent) -> None:
        pdir = self._project_dir()
        if not pdir:
            return
        res = clear_all_badges(pdir, category="cubemx")
        self._update_badge_button()
        self.set_status(f"Cleared {res.get('cleared_badges', 0)} CubeMX mismatch badges.")
