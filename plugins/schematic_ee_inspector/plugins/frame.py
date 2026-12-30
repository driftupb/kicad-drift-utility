"""Plugin 2 — Schematic EE Inspector (4-tab wxPython Workstation + Sidecar Crop Viewer + Badge Engine)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx
import wx.grid

from tools.kicad_gui_plugins.common_ui.crop_viewer import SidecarCropViewer
from tools.kicad_gui_plugins.common_ui.theme import wx_colour
from tools.kicad_gui_plugins.common_ui.win_host import attach_to_kicad_window, set_always_on_top
from tools.kicad_gui_plugins.common_ui.worker import BackgroundTaskRunner
from tools.kicad_toolkit_core.sch_badges import (
    SchematicBadgeSpec,
    clear_all_badges,
    dismiss_badge,
    inject_badges,
    list_active_badges,
)
from tools.kicad_toolkit_core.sch_crop import render_sidecar_crop
from tools.kicad_toolkit_core.sch_xrefs import apply_sheet_xrefs, preview_sheet_xrefs, remove_sheet_xrefs
from tools.kicad_toolkit_core.wrappers import (
    audit_electrical_rules,
    audit_geometry,
    audit_schematic_constraints,
    collect_hierarchy_sheets,
    collect_project_components,
    detect_subcircuits,
    diff_netlists,
    diff_schematic_revisions,
    extract_power_tree,
    find_embedded_lib_symbols,
    map_sheet_interfaces,
    patch_component_properties,
    sync_symbol_from_lib,
    trace_signal_path,
)


class SchematicEEInspectorFrame(wx.Frame):
    """4-tab Schematic Inspector with zero-write Sidecar Crop Viewer and dismissible Badges."""

    def __init__(self, parent: wx.Window | None = None, *, sch_path: str | Path | None = None) -> None:
        super().__init__(parent, title="Drift Schematic EE Inspector — KiCad Toolkit", size=(1220, 780))
        self._win_attach = attach_to_kicad_window(
            self, title_hints=("Schematic Editor", "KiCad"), hide_from_taskbar=True
        )
        self.sch_path = str(Path(sch_path).resolve()) if sch_path else ""
        self.runner = BackgroundTaskRunner(on_status=self.set_status)
        self._audit_items: list[dict[str, Any]] = []
        self._subcircuits_data: dict[str, Any] = {}
        self._last_signal_trace: dict[str, Any] = {}
        self._prop_rows: list[dict[str, Any]] = []
        self._dirty_prop_cells: dict[tuple[int, int], Any] = {}
        self._last_diff: dict[str, Any] = {}

        self.Freeze()
        try:
            self._build_ui()
        finally:
            self.Thaw()
        wx.CallAfter(self._deferred_init)

    def _deferred_init(self) -> None:
        if not self or self.IsBeingDeleted():
            return
        if self.sch_path:
            self._update_badge_count()
            return

        def _bg() -> str:
            from tools.kicad_toolkit_core.pcb_ipc import detect_open_kicad_project

            return detect_open_kicad_project().get("sch_path", "")

        def _done(path: str) -> None:
            if not self or self.IsBeingDeleted():
                return
            if path and not self.txt_sch.GetValue().strip():
                self.sch_path = path
                self.txt_sch.SetValue(path)
            self._update_badge_count()

        self.runner.run(_bg, on_success=_done, status_text="Detecting active KiCad schematic...")

    def _project_dir(self) -> Path | None:
        p = self.txt_sch.GetValue().strip()
        return Path(p).resolve().parent if p else None

    def _get_sch_path(self) -> str:
        p = self.txt_sch.GetValue().strip()
        self.sch_path = p
        return p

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

        lbl = wx.StaticText(hdr, label="Root Schematic:")
        lbl.SetForegroundColour(wx_colour("header_fg"))
        self.txt_sch = wx.TextCtrl(hdr, value=self.sch_path, size=(340, -1))
        btn_browse = wx.Button(hdr, label="Browse...")
        btn_browse.Bind(wx.EVT_BUTTON, self._on_browse_sch)
        btn_refresh = wx.Button(hdr, label="Refresh")
        btn_refresh.Bind(wx.EVT_BUTTON, self._on_refresh_all)
        btn_pin_tab = wx.Button(hdr, label="Pin Active Tab Badges")
        btn_pin_tab.Bind(wx.EVT_BUTTON, self._on_pin_active_tab)
        self.btn_clear_all = wx.Button(hdr, label="Clear All (0)")
        self.btn_clear_all.Bind(wx.EVT_BUTTON, self._on_clear_all_badges)
        self.chk_pin_top = wx.CheckBox(hdr, label="Pin Top")
        self.chk_pin_top.SetForegroundColour(wx_colour("header_fg"))
        self.chk_pin_top.SetValue(not self._win_attach.get("attached", False))
        if self.chk_pin_top.GetValue():
            set_always_on_top(self, True)
        self.chk_pin_top.Bind(wx.EVT_CHECKBOX, lambda _e: set_always_on_top(self, self.chk_pin_top.GetValue()))

        hs.Add(lbl, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 6)
        hs.Add(self.txt_sch, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_browse, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_refresh, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(btn_pin_tab, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(self.btn_clear_all, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hs.Add(self.chk_pin_top, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 4)
        hdr.SetSizer(hs)
        vbox.Add(hdr, 0, wx.EXPAND)

        # Export Guard Banner (visible when temporary review badges are pinned)
        self.banner_guard = wx.StaticText(
            root,
            label="  Temporary review badges are pinned on schematic sheets — click 'Clear All' before final PDF/BOM release.",
        )
        self.banner_guard.SetBackgroundColour(wx_colour("amber_bg"))
        self.banner_guard.SetForegroundColour(wx_colour("amber_fg"))
        self.banner_guard.Hide()
        vbox.Add(self.banner_guard, 0, wx.EXPAND)

        # Main Splitter: Left = 4-Tab Notebook, Right = Sidecar Crop Viewer
        splitter = wx.SplitterWindow(root, style=wx.SP_LIVE_UPDATE | wx.SP_3D)
        self.notebook = wx.Notebook(splitter)
        self.crop_viewer = SidecarCropViewer(splitter, size=(420, 620))

        self.tab_audit = self._build_tab_audit(self.notebook)
        self.tab_sub = self._build_tab_subcircuits(self.notebook)
        self.tab_xref = self._build_tab_xrefs_props_sync(self.notebook)
        self.tab_diff = self._build_tab_diff(self.notebook)

        self.notebook.AddPage(self.tab_audit, "EE & Geo Audit")
        self.notebook.AddPage(self.tab_sub, "Subcircuits & Signals")
        self.notebook.AddPage(self.tab_xref, "XRefs, Props & Sync")
        self.notebook.AddPage(self.tab_diff, "Diff")

        splitter.SplitVertically(self.notebook, self.crop_viewer, sashPosition=760)
        splitter.SetMinimumPaneSize(280)
        vbox.Add(splitter, 1, wx.EXPAND | wx.ALL, 4)
        root.SetSizer(vbox)

        self.CreateStatusBar()
        self.set_status("Ready.")

    def set_status(self, msg: str) -> None:
        if self.GetStatusBar():
            self.SetStatusText(msg)

    def _update_badge_count(self) -> None:
        pdir = self._project_dir()
        count = 0
        if pdir and pdir.is_dir():
            count = list_active_badges(pdir).get("total_active", 0)
        self.btn_clear_all.SetLabel(f"Clear All ({count})")
        if count > 0:
            self.banner_guard.Show()
        else:
            self.banner_guard.Hide()
        self.Layout()

    def _on_browse_sch(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(
            self, "Select Root Schematic", wildcard="KiCad Schematic (*.kicad_sch)|*.kicad_sch", style=wx.FD_OPEN
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_sch.SetValue(dlg.GetPath())
                self.sch_path = dlg.GetPath()
                self._update_badge_count()

    def _on_refresh_all(self, _evt: wx.CommandEvent) -> None:
        self._update_badge_count()
        page = self.notebook.GetSelection()
        if page == 0:
            self._on_run_audit(None)
        elif page == 1:
            self._on_run_subcircuits(None)
        elif page == 2:
            self._on_load_props_and_xrefs(None)

    def _on_clear_all_badges(self, _evt: wx.CommandEvent) -> None:
        pdir = self._project_dir()
        if not pdir:
            return
        sch = self._get_sch_path()
        sheets = collect_hierarchy_sheets(Path(sch)) if sch and Path(sch).is_file() else None
        res = clear_all_badges(pdir, extra_sheet_paths=sheets)
        self.chk_telemetry_badges.SetValue(False)
        self.chk_diff_badges.SetValue(False)
        self._update_badge_count()
        self.set_status(f"Cleared {res.get('cleared_badges', 0)} badges ({res.get('removed_nodes', 0)} graphic nodes).")

    def _on_pin_active_tab(self, _evt: wx.CommandEvent) -> None:
        page = self.notebook.GetSelection()
        if page == 0:
            self._pin_audit_errors()
        elif page == 1:
            self.chk_telemetry_badges.SetValue(True)
            self._on_toggle_telemetry_badges(None)
        elif page == 3:
            self.chk_diff_badges.SetValue(True)
            self._on_toggle_diff_badges(None)

    def _preview_ref_in_sidecar(self, sheet_path: str, ref: str, label: str, color: str) -> None:
        if not sheet_path or not Path(sheet_path).is_file():
            return

        def _done(res: dict[str, Any]) -> None:
            overlays = []
            if res.get("ok") and ref and ref in res.get("ref_positions_px", {}):
                px, py = res["ref_positions_px"][ref]
                overlays.append({"x_px": px, "y_px": py, "label": label, "color": color})
            self.crop_viewer.set_crop_result(res, overlays=overlays, caption=f"{Path(sheet_path).name} ({ref})")

        self.runner.run(
            render_sidecar_crop,
            args=(sheet_path,),
            kwargs={"focus_refs": [ref] if ref else None},
            on_success=_done,
            on_error=lambda e, _tb: self.crop_viewer.clear(f"Preview error: {e}"),
            status_text=f"Rendering sidecar preview for {ref}...",
        )

    # ------------------------------------------------------------------
    # Tab 1: EE, Geometry & Constraint Audit
    # ------------------------------------------------------------------
    def _build_tab_audit(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(panel, label="Category:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_audit_cat = wx.Choice(panel, choices=["All", "Electrical", "Geometry", "Constraints"])
        self.cmb_audit_cat.SetSelection(0)
        self.cmb_audit_cat.Bind(wx.EVT_CHOICE, lambda _e: self._render_audit_table())
        row.Add(self.cmb_audit_cat, 0, wx.RIGHT, 8)

        row.Add(wx.StaticText(panel, label="Severity:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.cmb_audit_sev = wx.Choice(panel, choices=["All", "error", "warning", "info"])
        self.cmb_audit_sev.SetSelection(0)
        self.cmb_audit_sev.Bind(wx.EVT_CHOICE, lambda _e: self._render_audit_table())
        row.Add(self.cmb_audit_sev, 0, wx.RIGHT, 8)

        btn_run = wx.Button(panel, label="Run Full Audit")
        btn_run.Bind(wx.EVT_BUTTON, self._on_run_audit)
        btn_pin_one = wx.Button(panel, label="Pin Selected Badge")
        btn_pin_one.Bind(wx.EVT_BUTTON, self._on_pin_selected_audit)
        btn_pin_errs = wx.Button(panel, label="Pin All Errors")
        btn_pin_errs.Bind(wx.EVT_BUTTON, lambda _e: self._pin_audit_errors())
        row.AddStretchSpacer()
        row.Add(btn_run, 0, wx.RIGHT, 6)
        row.Add(btn_pin_one, 0, wx.RIGHT, 6)
        row.Add(btn_pin_errs, 0)
        vbox.Add(row, 0, wx.EXPAND | wx.ALL, 6)

        self.list_audit = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Severity", 75), ("Category", 95), ("Ref", 75), ("Sheet", 130), ("Message", 340)]):
            self.list_audit.InsertColumn(idx, col, width=w)
        self.list_audit.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_audit_row_selected)
        vbox.Add(self.list_audit, 1, wx.EXPAND | wx.ALL, 6)

        panel.SetSizer(vbox)
        return panel

    def _on_run_audit(self, _evt: Any) -> None:
        sch = self._get_sch_path()
        if not sch:
            self.set_status("Select a root .kicad_sch first.")
            return

        def _work() -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = []
            try:
                ee = audit_electrical_rules(sch)
                for f in ee.get("findings", ee.get("issues", [])):
                    items.append(
                        {
                            "category": "Electrical",
                            "severity": str(f.get("severity", "warning")).lower(),
                            "ref": str(f.get("ref", f.get("net", ""))),
                            "sheet_path": sch,
                            "message": str(f.get("message", f.get("detail", str(f)))),
                        }
                    )
            except Exception as exc:
                items.append({"category": "Electrical", "severity": "info", "ref": "", "sheet_path": sch, "message": str(exc)})
            try:
                geo = audit_geometry(sch)
                for f in geo.get("issues", geo.get("findings", [])):
                    items.append(
                        {
                            "category": "Geometry",
                            "severity": str(f.get("severity", "warning")).lower(),
                            "ref": str(f.get("ref", "")),
                            "sheet_path": str(f.get("sheet", sch)),
                            "message": str(f.get("message", f.get("kind", str(f)))),
                        }
                    )
            except Exception as exc:
                items.append({"category": "Geometry", "severity": "info", "ref": "", "sheet_path": sch, "message": str(exc)})
            try:
                con = audit_schematic_constraints(sch)
                for f in con.get("violations", con.get("issues", [])):
                    items.append(
                        {
                            "category": "Constraints",
                            "severity": str(f.get("severity", "warning")).lower(),
                            "ref": str(f.get("ref", "")),
                            "sheet_path": sch,
                            "message": str(f.get("message", f.get("reason", str(f)))),
                        }
                    )
            except Exception as exc:
                items.append({"category": "Constraints", "severity": "info", "ref": "", "sheet_path": sch, "message": str(exc)})
            return items

        def _done(items: list[dict[str, Any]]) -> None:
            self._audit_items = items
            self._render_audit_table()
            self.set_status(f"Audit complete: {len(items)} findings.")

        self.runner.run(_work, on_success=_done, on_error=lambda e, _tb: self.set_status(f"Audit error: {e}"), status_text="Running EE, Geometry & Constraint audits...")

    def _filtered_audit_items(self) -> list[dict[str, Any]]:
        cat = self.cmb_audit_cat.GetStringSelection()
        sev = self.cmb_audit_sev.GetStringSelection()
        return [
            it
            for it in self._audit_items
            if (cat == "All" or it["category"] == cat) and (sev == "All" or it["severity"] == sev)
        ]

    def _render_audit_table(self) -> None:
        self.list_audit.DeleteAllItems()
        for it in self._filtered_audit_items():
            r = self.list_audit.InsertItem(self.list_audit.GetItemCount(), it["severity"].upper())
            self.list_audit.SetItem(r, 1, it["category"])
            self.list_audit.SetItem(r, 2, it["ref"])
            self.list_audit.SetItem(r, 3, Path(it["sheet_path"]).name)
            self.list_audit.SetItem(r, 4, it["message"])
            if it["severity"] == "error":
                self.list_audit.SetItemBackgroundColour(r, wx_colour("red_bg"))
            elif it["severity"] == "warning":
                self.list_audit.SetItemBackgroundColour(r, wx_colour("amber_bg"))

    def _on_audit_row_selected(self, evt: wx.ListEvent) -> None:
        items = self._filtered_audit_items()
        idx = evt.GetIndex()
        if 0 <= idx < len(items):
            it = items[idx]
            col = "red" if it["severity"] == "error" else "amber"
            self._preview_ref_in_sidecar(it["sheet_path"], it["ref"], it["message"][:48], col)

    def _on_pin_selected_audit(self, _evt: wx.CommandEvent) -> None:
        pdir = self._project_dir()
        idx = self.list_audit.GetFirstSelected()
        items = self._filtered_audit_items()
        if not pdir or idx < 0 or idx >= len(items):
            return
        it = items[idx]
        col = "red" if it["severity"] == "error" else "amber"
        inject_badges(
            pdir,
            [
                SchematicBadgeSpec(
                    sheet_path=it["sheet_path"],
                    text=it["message"],
                    color=col,
                    category="audit",
                    severity=it["severity"],
                    target_ref=it["ref"],
                )
            ],
        )
        self._update_badge_count()
        self.set_status(f"Pinned badge for {it['ref'] or it['category']}.")

    def _pin_audit_errors(self) -> None:
        pdir = self._project_dir()
        if not pdir:
            return
        specs = [
            SchematicBadgeSpec(
                sheet_path=it["sheet_path"],
                text=it["message"],
                color="red" if it["severity"] == "error" else "amber",
                category="audit",
                severity=it["severity"],
                target_ref=it["ref"],
            )
            for it in self._audit_items
            if it["severity"] == "error"
        ]
        if specs:
            inject_badges(pdir, specs)
            self._update_badge_count()
            self.set_status(f"Pinned {len(specs)} error badges to schematic.")

    # ------------------------------------------------------------------
    # Tab 2: Subcircuit, Power Tree & Signal Explorer
    # ------------------------------------------------------------------
    def _build_tab_subcircuits(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        trow = wx.BoxSizer(wx.HORIZONTAL)
        btn_analyze = wx.Button(panel, label="Analyze Subcircuits, Power & Interfaces")
        btn_analyze.Bind(wx.EVT_BUTTON, self._on_run_subcircuits)
        self.chk_telemetry_badges = wx.CheckBox(panel, label="Show Calculated Values on Schematic (Teal Badges)")
        self.chk_telemetry_badges.Bind(wx.EVT_CHECKBOX, self._on_toggle_telemetry_badges)
        trow.Add(btn_analyze, 0, wx.RIGHT, 12)
        trow.Add(self.chk_telemetry_badges, 0, wx.ALIGN_CENTER_VERTICAL)
        vbox.Add(trow, 0, wx.EXPAND | wx.ALL, 6)

        # Signal Path Tracer bar
        srow = wx.BoxSizer(wx.HORIZONTAL)
        srow.Add(wx.StaticText(panel, label="Trace Pin / Net:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_trace_start = wx.TextCtrl(panel, value="", size=(160, -1))
        btn_trace = wx.Button(panel, label="Trace Signal Path")
        btn_trace.Bind(wx.EVT_BUTTON, self._on_trace_signal)
        btn_pin_sig = wx.Button(panel, label="Pin Purple Trace Frames")
        btn_pin_sig.Bind(wx.EVT_BUTTON, self._on_pin_signal_frames)
        srow.Add(self.txt_trace_start, 0, wx.RIGHT, 6)
        srow.Add(btn_trace, 0, wx.RIGHT, 6)
        srow.Add(btn_pin_sig, 0)
        vbox.Add(srow, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.txt_trace_out = wx.TextCtrl(panel, value="", style=wx.TE_READONLY)
        vbox.Add(self.txt_trace_out, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        # Sub-notebook for Power Tree, Subcircuit Telemetry, Sheet Interfaces
        sub_nb = wx.Notebook(panel)
        self.tree_power = wx.TreeCtrl(sub_nb)
        self.list_subcircuits = wx.ListCtrl(sub_nb, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Kind", 120), ("Refs", 130), ("Telemetry", 260), ("Net", 120)]):
            self.list_subcircuits.InsertColumn(idx, col, width=w)
        self.list_interfaces = wx.ListCtrl(sub_nb, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Label", 160), ("Sheets", 200), ("Status", 220)]):
            self.list_interfaces.InsertColumn(idx, col, width=w)

        sub_nb.AddPage(self.list_subcircuits, "Subcircuit Telemetry")
        sub_nb.AddPage(self.tree_power, "Power Tree")
        sub_nb.AddPage(self.list_interfaces, "Sheet Interfaces")
        vbox.Add(sub_nb, 1, wx.EXPAND | wx.ALL, 6)

        panel.SetSizer(vbox)
        return panel

    def _on_run_subcircuits(self, _evt: Any) -> None:
        sch = self._get_sch_path()
        if not sch:
            return

        def _work() -> dict[str, Any]:
            return {
                "sub": detect_subcircuits(sch),
                "pwr": extract_power_tree(sch),
                "iface": map_sheet_interfaces(sch),
            }

        def _done(res: dict[str, Any]) -> None:
            self._subcircuits_data = res["sub"]
            self.list_subcircuits.DeleteAllItems()
            for group_key in ("voltage_dividers", "rc_filters", "led_chains", "pull_resistors"):
                for sc in res["sub"].get(group_key, []):
                    r = self.list_subcircuits.InsertItem(self.list_subcircuits.GetItemCount(), group_key)
                    refs = ", ".join(sc.get("refs", [sc.get("ref", "")])) if isinstance(sc.get("refs"), list) else str(sc.get("ref", ""))
                    self.list_subcircuits.SetItem(r, 1, refs)
                    self.list_subcircuits.SetItem(r, 2, str(sc.get("summary", sc.get("fc_hz", sc.get("vout_v", sc.get("i_led_ma", ""))))))
                    self.list_subcircuits.SetItem(r, 3, str(sc.get("net", sc.get("out_net", ""))))
                    self.list_subcircuits.SetItemBackgroundColour(r, wx_colour("teal_bg"))

            self.tree_power.DeleteAllItems()
            troot = self.tree_power.AddRoot("Power Rails")
            for rail in res["pwr"].get("rails", []):
                rtxt = f"{rail.get('net', '?')}  [{rail.get('total_cap_uf', 0)} uF, {rail.get('ic_count', 0)} ICs]"
                self.tree_power.AppendItem(troot, rtxt)
            self.tree_power.ExpandAll()

            self.list_interfaces.DeleteAllItems()
            for lbl in res["iface"].get("global_labels", res["iface"].get("labels", [])):
                r = self.list_interfaces.InsertItem(self.list_interfaces.GetItemCount(), str(lbl.get("name", "")))
                self.list_interfaces.SetItem(r, 1, ", ".join(lbl.get("sheets", [])))
                self.list_interfaces.SetItem(r, 2, str(lbl.get("status", "OK")))
            self.set_status("Subcircuit, power tree, and sheet interface analysis complete.")

        self.runner.run(_work, on_success=_done, on_error=lambda e, _tb: self.set_status(f"Analysis error: {e}"), status_text="Analyzing schematic semantics...")

    def _on_toggle_telemetry_badges(self, _evt: Any) -> None:
        pdir = self._project_dir()
        sch = self._get_sch_path()
        if not pdir or not sch:
            return
        if not self.chk_telemetry_badges.GetValue():
            clear_all_badges(pdir, category="telemetry")
            self._update_badge_count()
            self.set_status("Removed teal subcircuit telemetry badges.")
            return
        specs: list[SchematicBadgeSpec] = []
        for k in ("voltage_dividers", "rc_filters", "led_chains"):
            for sc in self._subcircuits_data.get(k, []):
                ref = sc.get("refs", [""])[0] if isinstance(sc.get("refs"), list) else str(sc.get("ref", ""))
                txt = str(sc.get("summary") or f"{k}: {sc.get('vout_v', sc.get('fc_hz', sc.get('i_led_ma', '')))}")
                specs.append(
                    SchematicBadgeSpec(
                        sheet_path=sch,
                        text=txt,
                        color="teal",
                        category="telemetry",
                        severity="info",
                        target_ref=ref,
                    )
                )
        if specs:
            inject_badges(pdir, specs)
            self._update_badge_count()
            self.set_status(f"Pinned {len(specs)} teal telemetry badges.")

    def _on_trace_signal(self, _evt: wx.CommandEvent) -> None:
        sch = self._get_sch_path()
        start = self.txt_trace_start.GetValue().strip()
        if not sch or not start:
            return

        def _done(res: dict[str, Any]) -> None:
            self._last_signal_trace = res
            chain = res.get("chain", res.get("path", []))
            self.txt_trace_out.SetValue(" -> ".join(str(x) for x in chain) if chain else str(res))

        self.runner.run(
            trace_signal_path,
            args=(sch, start),
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Trace error: {e}"),
            status_text=f"Tracing signal path from {start}...",
        )

    def _on_pin_signal_frames(self, _evt: wx.CommandEvent) -> None:
        pdir = self._project_dir()
        sch = self._get_sch_path()
        if not pdir or not sch or not self._last_signal_trace:
            return
        refs = [str(r) for r in self._last_signal_trace.get("visited_refs", [])][:12]
        specs = [
            SchematicBadgeSpec(
                sheet_path=sch,
                text=f"TRACE: {self.txt_trace_start.GetValue().strip()}",
                color="purple",
                category="signal",
                severity="info",
                target_ref=ref,
            )
            for ref in refs
        ]
        if specs:
            inject_badges(pdir, specs)
            self._update_badge_count()

    # ------------------------------------------------------------------
    # Tab 3: Sheet XRefs, Bulk Properties & Symbol Sync
    # ------------------------------------------------------------------
    def _build_tab_xrefs_props_sync(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        sub = wx.Notebook(panel)

        # 3A: Bulk Property Grid
        p_props = wx.Panel(sub)
        pv = wx.BoxSizer(wx.VERTICAL)
        prow = wx.BoxSizer(wx.HORIZONTAL)
        btn_load_p = wx.Button(p_props, label="Load Project Components")
        btn_load_p.Bind(wx.EVT_BUTTON, self._on_load_props_and_xrefs)
        btn_commit_p = wx.Button(p_props, label="Commit Property Changes")
        btn_commit_p.Bind(wx.EVT_BUTTON, self._on_commit_props)
        prow.Add(btn_load_p, 0, wx.RIGHT, 8)
        prow.Add(btn_commit_p, 0)
        pv.Add(prow, 0, wx.ALL, 6)

        self.grid_props = wx.grid.Grid(p_props)
        self.grid_props.CreateGrid(0, 8)
        for idx, c in enumerate(["Ref", "Sheet", "Value", "Footprint", "MPN", "Datasheet", "DNP", "In BOM"]):
            self.grid_props.SetColLabelValue(idx, c)
        self.grid_props.Bind(wx.grid.EVT_GRID_CELL_CHANGED, self._on_prop_cell_changed)
        pv.Add(self.grid_props, 1, wx.EXPAND | wx.ALL, 6)
        p_props.SetSizer(pv)

        # 3B: Inter-Sheet Cross-References
        p_xref = wx.Panel(sub)
        xv = wx.BoxSizer(wx.VERTICAL)
        xrow = wx.BoxSizer(wx.HORIZONTAL)
        btn_prev_x = wx.Button(p_xref, label="Preview XRefs")
        btn_prev_x.Bind(wx.EVT_BUTTON, self._on_preview_xrefs)
        btn_app_x = wx.Button(p_xref, label="Apply XRefs")
        btn_app_x.Bind(wx.EVT_BUTTON, self._on_apply_xrefs)
        btn_rem_x = wx.Button(p_xref, label="Remove XRefs")
        btn_rem_x.Bind(wx.EVT_BUTTON, self._on_remove_xrefs)
        xrow.Add(btn_prev_x, 0, wx.RIGHT, 6)
        xrow.Add(btn_app_x, 0, wx.RIGHT, 6)
        xrow.Add(btn_rem_x, 0)
        xv.Add(xrow, 0, wx.ALL, 6)

        self.list_xrefs = wx.ListCtrl(p_xref, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Global Net", 160), ("Sheet", 150), ("Page", 55), ("Computed XRef Tag", 180)]):
            self.list_xrefs.InsertColumn(idx, col, width=w)
        xv.Add(self.list_xrefs, 1, wx.EXPAND | wx.ALL, 6)
        p_xref.SetSizer(xv)

        # 3C: Symbol Library Sync
        p_sync = wx.Panel(sub)
        sv = wx.BoxSizer(wx.VERTICAL)
        srow = wx.BoxSizer(wx.HORIZONTAL)
        srow.Add(wx.StaticText(p_sync, label="Source .kicad_sym:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_sync_lib = wx.TextCtrl(p_sync, value="", size=(260, -1))
        btn_sync = wx.Button(p_sync, label="Sync Selected Symbol")
        btn_sync.Bind(wx.EVT_BUTTON, self._on_sync_symbol)
        srow.Add(self.txt_sync_lib, 1, wx.RIGHT, 6)
        srow.Add(btn_sync, 0)
        sv.Add(srow, 0, wx.EXPAND | wx.ALL, 6)

        self.list_sync = wx.ListCtrl(p_sync, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        self.list_sync.InsertColumn(0, "Embedded lib_id", width=260)
        self.list_sync.InsertColumn(1, "Sheets", width=260)
        sv.Add(self.list_sync, 1, wx.EXPAND | wx.ALL, 6)
        p_sync.SetSizer(sv)

        sub.AddPage(p_props, "Bulk Property Grid")
        sub.AddPage(p_xref, "Sheet XRefs")
        sub.AddPage(p_sync, "Symbol Library Sync")
        vbox.Add(sub, 1, wx.EXPAND | wx.ALL, 4)
        panel.SetSizer(vbox)
        return panel

    def _on_load_props_and_xrefs(self, _evt: Any) -> None:
        sch = self._get_sch_path()
        if not sch:
            return
        rows = collect_project_components(sch)
        self._prop_rows = rows
        self._dirty_prop_cells.clear()
        cur = self.grid_props.GetNumberRows()
        if cur > 0:
            self.grid_props.DeleteRows(0, cur)
        if rows:
            self.grid_props.AppendRows(len(rows))
        for r, item in enumerate(rows):
            vals = [
                item["ref"],
                item["sheet"],
                item["Value"],
                item["Footprint"],
                item["MPN"],
                item["Datasheet"],
                "yes" if item["DNP"] else "no",
                "yes" if item["In BOM"] else "no",
            ]
            for c, v in enumerate(vals):
                self.grid_props.SetCellValue(r, c, str(v))
                if c in (0, 1):
                    self.grid_props.SetReadOnly(r, c, True)
        self.grid_props.AutoSizeColumns()

        syms = find_embedded_lib_symbols(sch)
        self.list_sync.DeleteAllItems()
        for s in syms:
            row = self.list_sync.InsertItem(self.list_sync.GetItemCount(), s["lib_id"])
            self.list_sync.SetItem(row, 1, ", ".join(s["sheets"]))
        self.set_status(f"Loaded {len(rows)} components and {len(syms)} embedded symbols.")

    def _on_prop_cell_changed(self, evt: wx.grid.GridEvent) -> None:
        r, c = evt.GetRow(), evt.GetCol()
        self.grid_props.SetCellBackgroundColour(r, c, wx_colour("changed_bg"))
        self._dirty_prop_cells[(r, c)] = self.grid_props.GetCellValue(r, c)
        self.grid_props.ForceRefresh()

    def _on_commit_props(self, _evt: wx.CommandEvent) -> None:
        sch = self._get_sch_path()
        if not sch or not self._dirty_prop_cells:
            return
        col_map = {2: "Value", 3: "Footprint", 4: "MPN", 5: "Datasheet"}
        patches_by_ref: dict[str, dict[str, Any]] = {}
        for (r, c), new_val in self._dirty_prop_cells.items():
            if r >= len(self._prop_rows) or c not in col_map:
                continue
            ref = self._prop_rows[r]["ref"]
            patches_by_ref.setdefault(ref, {"ref": ref, "properties": {}})["properties"][col_map[c]] = new_val
        patches = list(patches_by_ref.values())
        if not patches:
            return
        res = patch_component_properties(sch, patches, traverse_hierarchy=True, dry_run=False)
        self._dirty_prop_cells.clear()
        self.set_status(f"Committed property updates for {len(patches)} components (ok={res.get('ok')}).")

    def _on_preview_xrefs(self, _evt: wx.CommandEvent) -> None:
        sch = self._get_sch_path()
        if not sch:
            return
        res = preview_sheet_xrefs(sch)
        self.list_xrefs.DeleteAllItems()
        for xr in res.get("xrefs", []):
            r = self.list_xrefs.InsertItem(self.list_xrefs.GetItemCount(), xr["net"])
            self.list_xrefs.SetItem(r, 1, xr["sheet_name"])
            self.list_xrefs.SetItem(r, 2, str(xr["page"]))
            self.list_xrefs.SetItem(r, 3, xr["xref_text"])
        self.set_status(f"Previewed {res.get('xref_count', 0)} inter-sheet XRefs.")

    def _on_apply_xrefs(self, _evt: wx.CommandEvent) -> None:
        sch = self._get_sch_path()
        if not sch:
            return
        res = apply_sheet_xrefs(sch, dry_run=False)
        self.set_status(f"Applied {res.get('applied_count', 0)} inter-sheet XRefs.")

    def _on_remove_xrefs(self, _evt: wx.CommandEvent) -> None:
        sch = self._get_sch_path()
        if not sch:
            return
        res = remove_sheet_xrefs(sch)
        self.set_status(f"Removed {res.get('removed_count', 0)} inter-sheet XRefs.")

    def _on_sync_symbol(self, _evt: wx.CommandEvent) -> None:
        sch = self._get_sch_path()
        lib_p = self.txt_sync_lib.GetValue().strip()
        idx = self.list_sync.GetFirstSelected()
        if not sch or not lib_p or idx < 0:
            return
        lib_id = self.list_sync.GetItemText(idx, 0)
        res = sync_symbol_from_lib(sch, lib_id, lib_p, dry_run=False)
        self.set_status(f"Synced symbol '{lib_id}' (ok={res.get('ok')}).")

    # ------------------------------------------------------------------
    # Tab 4: Revision & Netlist Diff
    # ------------------------------------------------------------------
    def _build_tab_diff(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(panel, label="Baseline (.kicad_sch / .net):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_baseline = wx.TextCtrl(panel, value="", size=(280, -1))
        btn_b = wx.Button(panel, label="Browse...")
        btn_b.Bind(wx.EVT_BUTTON, self._on_browse_baseline)
        btn_diff = wx.Button(panel, label="Compare Revisions")
        btn_diff.Bind(wx.EVT_BUTTON, self._on_run_diff)
        self.chk_diff_badges = wx.CheckBox(panel, label="Pin Purple Diff Badges")
        self.chk_diff_badges.Bind(wx.EVT_CHECKBOX, self._on_toggle_diff_badges)
        row.Add(self.txt_baseline, 1, wx.RIGHT, 6)
        row.Add(btn_b, 0, wx.RIGHT, 6)
        row.Add(btn_diff, 0, wx.RIGHT, 8)
        row.Add(self.chk_diff_badges, 0, wx.ALIGN_CENTER_VERTICAL)
        vbox.Add(row, 0, wx.EXPAND | wx.ALL, 6)

        self.txt_diff_out = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY)
        vbox.Add(self.txt_diff_out, 1, wx.EXPAND | wx.ALL, 6)
        panel.SetSizer(vbox)
        return panel

    def _on_browse_baseline(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(
            self, "Select Baseline Schematic or Netlist", wildcard="Schematic/Netlist (*.kicad_sch;*.net)|*.kicad_sch;*.net"
        ) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_baseline.SetValue(dlg.GetPath())

    def _on_run_diff(self, _evt: wx.CommandEvent) -> None:
        cur = self._get_sch_path()
        base = self.txt_baseline.GetValue().strip()
        if not cur or not base:
            return

        def _work() -> dict[str, Any]:
            if base.lower().endswith(".net"):
                return diff_netlists(base, cur)
            return diff_schematic_revisions(base, cur)

        def _done(res: dict[str, Any]) -> None:
            self._last_diff = res
            self.txt_diff_out.SetValue(str(res))
            self.set_status("Revision/netlist diff complete.")

        self.runner.run(_work, on_success=_done, on_error=lambda e, _tb: self.set_status(f"Diff error: {e}"), status_text="Comparing schematic revisions...")

    def _on_toggle_diff_badges(self, _evt: Any) -> None:
        pdir = self._project_dir()
        sch = self._get_sch_path()
        if not pdir or not sch:
            return
        if not self.chk_diff_badges.GetValue():
            clear_all_badges(pdir, category="diff")
            self._update_badge_count()
            return
        specs: list[SchematicBadgeSpec] = []
        for ref in self._last_diff.get("added_components", self._last_diff.get("added_parts", [])):
            r = ref if isinstance(ref, str) else ref.get("ref", "")
            if r:
                specs.append(SchematicBadgeSpec(sheet_path=sch, text=f"+ ADDED ({r})", color="purple", category="diff", target_ref=r))
        for item in self._last_diff.get("changed_components", self._last_diff.get("modified_parts", [])):
            r = item if isinstance(item, str) else item.get("ref", "")
            if r:
                specs.append(SchematicBadgeSpec(sheet_path=sch, text=f"~ CHANGED ({r})", color="purple", category="diff", target_ref=r))
        if specs:
            inject_badges(pdir, specs)
            self._update_badge_count()
