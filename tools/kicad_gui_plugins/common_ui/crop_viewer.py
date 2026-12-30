"""Built-in Sidecar Schematic Crop Viewer (`wx.Panel` + `wx.DC` live overlays, zero `.kicad_sch` writes)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from .theme import COLORS


class SidecarCropViewer(wx.Panel):
    """Renders a crisp zoomed-in schematic crop PNG from `%TEMP%` with live `wx.DC` callout overlays."""

    def __init__(self, parent: wx.Window, size: tuple[int, int] = (460, 340)) -> None:
        super().__init__(parent, size=size, style=wx.BORDER_SIMPLE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self._bitmap: wx.Bitmap | None = None
        self._image_size: tuple[int, int] = (0, 0)
        self._overlays: list[dict[str, Any]] = []
        self._caption: str = "Select a finding, subcircuit, or MCU pin to preview schematic crop (zero file writes)."
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)

    def clear(self, caption: str = "No schematic preview loaded.") -> None:
        self._bitmap = None
        self._overlays = []
        self._caption = caption
        self.Refresh()

    def set_crop_result(
        self,
        crop_result: dict[str, Any],
        *,
        overlays: list[dict[str, Any]] | None = None,
        caption: str = "",
    ) -> bool:
        """Load PNG produced by `render_sidecar_crop` and store live `wx.DC` overlays."""
        if not crop_result.get("ok") or not crop_result.get("png_path"):
            self.clear(crop_result.get("error", "Preview unavailable"))
            return False
        png = Path(crop_result["png_path"])
        if not png.is_file():
            self.clear(f"Preview image missing: {png}")
            return False
        img = wx.Image(str(png), wx.BITMAP_TYPE_PNG)
        if not img.IsOk():
            self.clear("Failed to decode preview PNG")
            return False
        self._bitmap = wx.Bitmap(img)
        self._image_size = (img.GetWidth(), img.GetHeight())
        self._overlays = list(overlays or [])
        self._caption = caption or Path(crop_result.get("sch_path", "")).name
        self.Refresh()
        return True

    def set_overlays(self, overlays: list[dict[str, Any]]) -> None:
        """Update live `wx.DC` callout markers without re-exporting the PDF/PNG."""
        self._overlays = list(overlays)
        self.Refresh()

    def _on_size(self, event: wx.SizeEvent) -> None:
        self.Refresh()
        event.Skip()

    def _on_paint(self, event: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBrush(wx.Brush(wx.Colour(*COLORS["canvas_bg"])))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(0, 0, w, h)

        if self._bitmap is None or not self._bitmap.IsOk():
            dc.SetTextForeground(wx.Colour(*COLORS["gray_fg"]))
            dc.DrawLabel(self._caption, wx.Rect(16, 16, max(10, w - 32), max(10, h - 32)), wx.ALIGN_CENTER)
            return

        header_h = 24
        avail_w = max(20, w - 8)
        avail_h = max(20, h - header_h - 8)
        iw, ih = self._image_size
        scale = min(avail_w / max(1, iw), avail_h / max(1, ih))
        dw = max(1, int(round(iw * scale)))
        dh = max(1, int(round(ih * scale)))
        ox = (w - dw) // 2
        oy = header_h + (avail_h - dh) // 2

        img = self._bitmap.ConvertToImage().Scale(dw, dh, wx.IMAGE_QUALITY_HIGH)
        dc.DrawBitmap(wx.Bitmap(img), ox, oy, False)

        # Draw live wx.DC vector overlays (frames & color-coded badges)
        for ov in self._overlays:
            color_key = ov.get("color", "amber")
            border_rgb = COLORS.get(f"{color_key}_border", COLORS["amber_border"])
            bg_rgb = COLORS.get(f"{color_key}_bg", COLORS["amber_bg"])
            fg_rgb = COLORS.get(f"{color_key}_fg", COLORS["amber_fg"])
            px = ox + int(round(float(ov.get("x_px", iw * 0.5)) * scale))
            py = oy + int(round(float(ov.get("y_px", ih * 0.5)) * scale))
            r = max(12, int(round(float(ov.get("radius_px", 24)) * scale)))

            dc.SetPen(wx.Pen(wx.Colour(*border_rgb), 2, wx.PENSTYLE_SHORT_DASH))
            dc.SetBrush(wx.TRANSPARENT_BRUSH)
            dc.DrawRectangle(px - r, py - r, 2 * r, 2 * r)

            label = str(ov.get("label", "")).strip()
            if label:
                tw, th = dc.GetTextExtent(label)
                bx = min(max(4, px + r + 4), max(4, w - tw - 14))
                by = min(max(header_h + 2, py - th // 2 - 4), max(header_h + 2, h - th - 10))
                dc.SetPen(wx.Pen(wx.Colour(*border_rgb), 1))
                dc.SetBrush(wx.Brush(wx.Colour(*bg_rgb)))
                dc.DrawRoundedRectangle(bx, by, tw + 10, th + 6, 3)
                dc.SetTextForeground(wx.Colour(*fg_rgb))
                dc.DrawText(label, bx + 5, by + 3)

        # Top caption bar
        dc.SetBrush(wx.Brush(wx.Colour(*COLORS["header_bg"])))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(0, 0, w, header_h)
        dc.SetTextForeground(wx.Colour(*COLORS["header_fg"]))
        dc.DrawText(f"Sidecar Preview (Read-Only): {self._caption}", 8, 4)
