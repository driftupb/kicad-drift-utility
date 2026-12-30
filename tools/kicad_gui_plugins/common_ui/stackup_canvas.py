"""Live 2D PCB Stackup Cross-Section Diagram (`wx.Panel`, zero matplotlib dependency)."""

from __future__ import annotations

from typing import Any

import wx


class StackupCrossSectionPanel(wx.Panel):
    """Draws a color-coded 2D PCB stackup cross-section with thickness, copper oz, and Er."""

    def __init__(self, parent: wx.Window, size: tuple[int, int] = (340, 320)) -> None:
        super().__init__(parent, size=size, style=wx.BORDER_SIMPLE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self._preset_name: str = ""
        self._layers: list[dict[str, Any]] = []
        self._total_mm: float = 1.6
        self._finish: str = "ENIG"
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)

    def set_stackup(
        self,
        preset_name: str,
        layers: list[dict[str, Any]],
        total_mm: float = 1.6,
        finish: str = "ENIG",
    ) -> None:
        self._preset_name = preset_name
        self._layers = list(layers)
        self._total_mm = float(total_mm)
        self._finish = finish
        self.Refresh()

    def _on_size(self, event: wx.SizeEvent) -> None:
        self.Refresh()
        event.Skip()

    def _layer_style(self, layer: dict[str, Any]) -> tuple[wx.Colour, int, str]:
        ltype = str(layer.get("type", "")).lower()
        name = str(layer.get("name", ""))
        thick = layer.get("thickness_mm")
        er = layer.get("epsilon_r")
        if "copper" in ltype:
            oz = f"{thick / 0.035:.1f}oz" if thick else ""
            lbl = f"{name}  ({thick:.4f} mm {oz})" if thick else name
            return wx.Colour(217, 119, 6), 24, lbl
        if "prepreg" in ltype:
            lbl = f"Prepreg ({thick:.4f} mm, Er={er})" if thick and er else f"Prepreg {name}"
            return wx.Colour(163, 230, 53), 26, lbl
        if "core" in ltype:
            lbl = f"FR4 Core ({thick:.3f} mm, Er={er})" if thick and er else f"Core {name}"
            return wx.Colour(74, 222, 128), 44, lbl
        if "mask" in ltype:
            lbl = f"{name} (Mask, Er={er})" if er else name
            return wx.Colour(22, 163, 74), 16, lbl
        if "silk" in ltype:
            return wx.Colour(241, 245, 249), 14, name
        return wx.Colour(203, 213, 225), 14, name

    def _on_paint(self, event: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBrush(wx.Brush(wx.Colour(250, 250, 252)))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(0, 0, w, h)

        # Header
        dc.SetTextForeground(wx.Colour(15, 23, 42))
        title = self._preset_name or "Select a stackup preset"
        dc.DrawText(title, 10, 8)
        dc.SetTextForeground(wx.Colour(71, 85, 105))
        dc.DrawText(f"Total: {self._total_mm:.2f} mm  |  Finish: {self._finish}", 10, 26)

        if not self._layers:
            return

        # Filter out paste for cleaner cross-section visual
        vis_layers = [l for l in self._layers if "paste" not in str(l.get("type", "")).lower()]
        styles = [self._layer_style(l) for l in vis_layers]
        raw_total_h = sum(s[1] for s in styles)
        avail_h = max(60, h - 64)
        scale = min(1.2, avail_h / max(1, raw_total_h))

        y = 50
        bar_x = 14
        bar_w = max(80, w - 28)
        for col, base_h, label in styles:
            lh = max(13, int(round(base_h * scale)))
            dc.SetBrush(wx.Brush(col))
            dc.SetPen(wx.Pen(wx.Colour(51, 65, 85), 1))
            dc.DrawRectangle(bar_x, y, bar_w, lh)
            dc.SetTextForeground(wx.Colour(15, 23, 42))
            tw, th = dc.GetTextExtent(label)
            dc.DrawText(label, bar_x + 8, y + max(0, (lh - th) // 2))
            y += lh
