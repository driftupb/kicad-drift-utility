"""Plugin 3 — Library & 3D Hygiene (3-tab wxPython Utility)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from tools.kicad_gui_plugins.common_ui.theme import wx_colour
from tools.kicad_gui_plugins.common_ui.win_host import attach_to_kicad_window, set_always_on_top
from tools.kicad_gui_plugins.common_ui.worker import BackgroundTaskRunner
from tools.kicad_toolkit_core.lib_3d_fix import convert_3d_links_to_kiprjmod
from tools.kicad_toolkit_core.wrappers import (
    check_3d_links,
    clone_kicad_stock_part,
    lint_symbol_library,
    search_footprints,
    search_symbols,
)


class Library3DHygieneFrame(wx.Frame):
    """3-tab utility: Symbol Library Linter, 3D Link Auditor (+ ${KIPRJMOD} Fix), Stock Part Cloner."""

    def __init__(self, parent: wx.Window | None = None, *, project_dir: str | Path | None = None) -> None:
        super().__init__(parent, title="Drift Library & 3D Hygiene — KiCad Toolkit", size=(1020, 680))
        self._win_attach = attach_to_kicad_window(
            self, title_hints=("Symbol Editor", "Footprint Editor", "KiCad"), hide_from_taskbar=True
        )
        if not self._win_attach.get("attached", False):
            set_always_on_top(self, True)
        self.project_dir = str(Path(project_dir).resolve()) if project_dir else ""
        self.runner = BackgroundTaskRunner(on_status=self.set_status)
        self.Freeze()
        try:
            self._build_ui()
        finally:
            self.Thaw()
        wx.CallAfter(self._deferred_init)

    def _deferred_init(self) -> None:
        if not self or self.IsBeingDeleted() or self.project_dir:
            return

        def _bg() -> str:
            from tools.kicad_toolkit_core.pcb_ipc import detect_open_kicad_project

            return detect_open_kicad_project().get("project_dir", "")

        def _done(pdir: str) -> None:
            if not self or self.IsBeingDeleted() or not pdir:
                return
            self.project_dir = pdir
            if not self.txt_kiprjmod.GetValue().strip():
                self.txt_kiprjmod.SetValue(pdir)
            if not self.txt_target_lib.GetValue().strip():
                self.txt_target_lib.SetValue(pdir)

        self.runner.run(_bg, on_success=_done, status_text="Detecting active KiCad project...")

    def _build_ui(self) -> None:
        root = wx.Panel(self)
        vbox = wx.BoxSizer(wx.VERTICAL)

        self.notebook = wx.Notebook(root)
        self.tab_lint = self._build_tab_linter(self.notebook)
        self.tab_3d = self._build_tab_3d_links(self.notebook)
        self.tab_clone = self._build_tab_cloner(self.notebook)

        self.notebook.AddPage(self.tab_lint, "Symbol Library Linter")
        self.notebook.AddPage(self.tab_3d, "3D Link Auditor")
        self.notebook.AddPage(self.tab_clone, "Stock Part Cloner")

        vbox.Add(self.notebook, 1, wx.EXPAND | wx.ALL, 6)
        root.SetSizer(vbox)
        self.CreateStatusBar()
        self.set_status("Ready.")

    def set_status(self, msg: str) -> None:
        if self.GetStatusBar():
            self.SetStatusText(msg)

    # ------------------------------------------------------------------
    # Tab 1: Symbol Library Linter
    # ------------------------------------------------------------------
    def _build_tab_linter(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(panel, label="Symbol Library (.kicad_sym):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_sym_path = wx.TextCtrl(panel, value="", size=(320, -1))
        btn_b = wx.Button(panel, label="Browse...")
        btn_b.Bind(wx.EVT_BUTTON, self._on_browse_sym)
        btn_lint = wx.Button(panel, label="Run Linter")
        btn_lint.Bind(wx.EVT_BUTTON, self._on_run_lint)
        row.Add(self.txt_sym_path, 1, wx.RIGHT, 6)
        row.Add(btn_b, 0, wx.RIGHT, 6)
        row.Add(btn_lint, 0)
        vbox.Add(row, 0, wx.EXPAND | wx.ALL, 8)

        self.lbl_lint_summary = wx.StaticText(panel, label="Pass/Fail Summary: —")
        vbox.Add(self.lbl_lint_summary, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.list_lint = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Severity", 80), ("Symbol", 180), ("Check", 150), ("Message", 480)]):
            self.list_lint.InsertColumn(idx, col, width=w)
        vbox.Add(self.list_lint, 1, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(vbox)
        return panel

    def _on_browse_sym(self, _evt: wx.CommandEvent) -> None:
        with wx.FileDialog(self, "Select .kicad_sym", wildcard="KiCad Symbol Lib (*.kicad_sym)|*.kicad_sym") as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_sym_path.SetValue(dlg.GetPath())

    def _on_run_lint(self, _evt: wx.CommandEvent) -> None:
        sym = self.txt_sym_path.GetValue().strip()
        if not sym:
            return

        def _done(res: dict[str, Any]) -> None:
            self.list_lint.DeleteAllItems()
            issues = res.get("issues", res.get("findings", []))
            for it in issues:
                sev = str(it.get("severity", "warning")).upper()
                r = self.list_lint.InsertItem(self.list_lint.GetItemCount(), sev)
                self.list_lint.SetItem(r, 1, str(it.get("symbol", "")))
                self.list_lint.SetItem(r, 2, str(it.get("rule", it.get("check", ""))))
                self.list_lint.SetItem(r, 3, str(it.get("message", str(it))))
                if sev == "ERROR":
                    self.list_lint.SetItemBackgroundColour(r, wx_colour("red_bg"))
                elif sev == "WARNING":
                    self.list_lint.SetItemBackgroundColour(r, wx_colour("amber_bg"))
            self.lbl_lint_summary.SetLabel(
                f"Symbols Checked: {res.get('symbol_count', '?')}  |  Issues: {len(issues)}  |  Status: {'PASS' if res.get('ok') and not issues else 'REVIEW'}"
            )
            self.set_status(f"Symbol lint finished ({len(issues)} issues).")

        self.runner.run(
            lint_symbol_library,
            args=(sym,),
            on_success=_done,
            on_error=lambda e, _tb: self.set_status(f"Lint error: {e}"),
            status_text="Linting symbol library...",
        )

    # ------------------------------------------------------------------
    # Tab 2: 3D Link Auditor (+ One-Click ${KIPRJMOD} Fix)
    # ------------------------------------------------------------------
    def _build_tab_3d_links(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(panel, label="Footprints (.pretty):"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_pretty_dir = wx.TextCtrl(panel, value="", size=(260, -1))
        btn_bp = wx.Button(panel, label="Browse...")
        btn_bp.Bind(wx.EVT_BUTTON, self._on_browse_pretty)
        row.Add(self.txt_pretty_dir, 1, wx.RIGHT, 6)
        row.Add(btn_bp, 0, wx.RIGHT, 8)
        row.Add(wx.StaticText(panel, label="${KIPRJMOD}:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_kiprjmod = wx.TextCtrl(panel, value=self.project_dir, size=(180, -1))
        row.Add(self.txt_kiprjmod, 1, wx.RIGHT, 8)
        btn_audit = wx.Button(panel, label="Audit 3D Links")
        btn_audit.Bind(wx.EVT_BUTTON, self._on_audit_3d)
        btn_fix = wx.Button(panel, label="Convert to ${KIPRJMOD}")
        btn_fix.Bind(wx.EVT_BUTTON, self._on_fix_3d_kiprjmod)
        row.Add(btn_audit, 0, wx.RIGHT, 6)
        row.Add(btn_fix, 0)
        vbox.Add(row, 0, wx.EXPAND | wx.ALL, 8)

        self.list_3d = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Footprint", 200), ("Status", 130), ("Model Path", 420), ("Resolved", 200)]):
            self.list_3d.InsertColumn(idx, col, width=w)
        vbox.Add(self.list_3d, 1, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(vbox)
        return panel

    def _on_browse_pretty(self, _evt: wx.CommandEvent) -> None:
        with wx.DirDialog(self, "Select .pretty Footprint Library") as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.txt_pretty_dir.SetValue(dlg.GetPath())

    def _on_audit_3d(self, _evt: Any) -> None:
        pdir = self.txt_pretty_dir.GetValue().strip()
        kprj = self.txt_kiprjmod.GetValue().strip() or None
        if not pdir:
            return

        def _done(res: dict[str, Any]) -> None:
            self.list_3d.DeleteAllItems()
            for item in res.get("footprints", res.get("links", [])):
                fp = str(item.get("footprint", item.get("name", "")))
                raw = str(item.get("raw_path", item.get("model_path", "")))
                exists = bool(item.get("exists", False))
                portable = raw.startswith("${KIPRJMOD}") or raw.startswith("${KICAD")
                if not exists:
                    st, bg = "MISSING", "red_bg"
                elif portable:
                    st, bg = "PORTABLE", "green_bg"
                else:
                    st, bg = "NON-PORTABLE", "amber_bg"
                r = self.list_3d.InsertItem(self.list_3d.GetItemCount(), fp)
                self.list_3d.SetItem(r, 1, st)
                self.list_3d.SetItem(r, 2, raw)
                self.list_3d.SetItem(r, 3, str(item.get("resolved_path", "")))
                self.list_3d.SetItemBackgroundColour(r, wx_colour(bg))
            self.set_status("3D link audit complete.")

        self.runner.run(check_3d_links, args=(pdir,), kwargs={"kiprjmod_dir": kprj}, on_success=_done, on_error=lambda e, _tb: self.set_status(f"3D audit error: {e}"), status_text="Auditing 3D model links...")

    def _on_fix_3d_kiprjmod(self, _evt: wx.CommandEvent) -> None:
        pdir = self.txt_pretty_dir.GetValue().strip()
        kprj = self.txt_kiprjmod.GetValue().strip() or None
        if not pdir:
            return
        res = convert_3d_links_to_kiprjmod(pdir, kiprjmod_dir=kprj, dry_run=False)
        self.set_status(f"Converted {res.get('converted_count', 0)} non-portable 3D model link(s) to ${{KIPRJMOD}}.")
        self._on_audit_3d(None)

    # ------------------------------------------------------------------
    # Tab 3: Stock Part Cloner
    # ------------------------------------------------------------------
    def _build_tab_cloner(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        row1 = wx.BoxSizer(wx.HORIZONTAL)
        row1.Add(wx.StaticText(panel, label="Search Stock Part:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_clone_query = wx.TextCtrl(panel, value="", size=(240, -1))
        btn_search = wx.Button(panel, label="Search KiCad Stock")
        btn_search.Bind(wx.EVT_BUTTON, self._on_search_stock)
        row1.Add(self.txt_clone_query, 1, wx.RIGHT, 6)
        row1.Add(btn_search, 0)
        vbox.Add(row1, 0, wx.EXPAND | wx.ALL, 8)

        row2 = wx.BoxSizer(wx.HORIZONTAL)
        row2.Add(wx.StaticText(panel, label="Target Local Lib Dir:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.txt_target_lib = wx.TextCtrl(panel, value=self.project_dir, size=(280, -1))
        btn_clone = wx.Button(panel, label="Clone to Project Library")
        btn_clone.Bind(wx.EVT_BUTTON, self._on_clone_selected)
        row2.Add(self.txt_target_lib, 1, wx.RIGHT, 6)
        row2.Add(btn_clone, 0)
        vbox.Add(row2, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.list_stock = wx.ListCtrl(panel, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        for idx, (col, w) in enumerate([("Kind", 90), ("Ref", 340), ("Footprint / Description", 460)]):
            self.list_stock.InsertColumn(idx, col, width=w)
        vbox.Add(self.list_stock, 1, wx.EXPAND | wx.ALL, 8)
        panel.SetSizer(vbox)
        return panel

    def _on_search_stock(self, _evt: wx.CommandEvent) -> None:
        q = self.txt_clone_query.GetValue().strip()
        if not q:
            return

        def _work() -> dict[str, Any]:
            return {"syms": search_symbols(q, max_results=20), "fps": search_footprints(q, max_results=20)}

        def _done(res: dict[str, Any]) -> None:
            self.list_stock.DeleteAllItems()
            for s in res["syms"].get("matches", res["syms"].get("results", [])):
                r = self.list_stock.InsertItem(self.list_stock.GetItemCount(), "Symbol")
                self.list_stock.SetItem(r, 1, str(s.get("ref", s.get("lib_id", s.get("name", "")))))
                self.list_stock.SetItem(r, 2, str(s.get("footprint", s.get("description", ""))))
            for f in res["fps"].get("matches", res["fps"].get("results", [])):
                r = self.list_stock.InsertItem(self.list_stock.GetItemCount(), "Footprint")
                self.list_stock.SetItem(r, 1, str(f.get("ref", f.get("name", ""))))
                self.list_stock.SetItem(r, 2, str(f.get("path", "")))
            self.set_status(f"Found {self.list_stock.GetItemCount()} stock matches for '{q}'.")

        self.runner.run(_work, on_success=_done, on_error=lambda e, _tb: self.set_status(f"Search error: {e}"), status_text="Searching KiCad stock libraries...")

    def _on_clone_selected(self, _evt: wx.CommandEvent) -> None:
        idx = self.list_stock.GetFirstSelected()
        target = self.txt_target_lib.GetValue().strip()
        if idx < 0 or not target:
            return
        kind = self.list_stock.GetItemText(idx, 0)
        ref = self.list_stock.GetItemText(idx, 1)
        kw = {"symbol_ref": ref} if kind == "Symbol" else {"footprint_ref": ref}

        def _done(res: dict[str, Any]) -> None:
            warn = "  ⚠ Stock STEP 3D file missing!" if res.get("step_missing") or not res.get("step_copied", True) else ""
            self.set_status(f"Cloned {ref} to {target}.{warn}")

        self.runner.run(clone_kicad_stock_part, args=(target,), kwargs=kw, on_success=_done, on_error=lambda e, _tb: self.set_status(f"Clone error: {e}"), status_text=f"Cloning {ref}...")
