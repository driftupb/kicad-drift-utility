"""Interactive Log-Log PDN |Z(f)| Plot Widget (`wx.Panel` rendered natively with `wx.DC`).

Zero matplotlib dependency so it renders crisply inside KiCad 10's bundled wxPython runtime.
Clicking near a resonance peak invokes `on_peak_click(freq_mhz, z_ohm)` to highlight the
responsible decoupling capacitors directly on KiCad's PCB canvas.
"""

from __future__ import annotations

import math
from typing import Any, Callable

import wx


class PdnImpedancePlotPanel(wx.Panel):
    """Log-log |Z_PDN(f)| curve with Z_target overlay, resonance peaks, and click callback."""

    def __init__(
        self,
        parent: wx.Window,
        on_peak_click: Callable[[float, float], None] | None = None,
        size: tuple[int, int] = (520, 260),
    ) -> None:
        super().__init__(parent, size=size, style=wx.BORDER_SIMPLE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self._on_peak_click = on_peak_click
        self._freqs: list[float] = []
        self._z_mag: list[float] = []
        self._target_z: float = 0.5
        self._peaks: list[dict[str, Any]] = []
        self._title: str = "Run PDN AC Sweep (QSPICE / LTspice) to plot |Z_PDN(f)|"
        self._subtitle: str = ""
        self._peak_hitboxes: list[tuple[int, int, float, float]] = []
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)

    def set_data(
        self,
        freqs_hz: list[float],
        z_mag_ohm: list[float],
        *,
        target_z_ohm: float = 0.5,
        peaks: list[dict[str, Any]] | None = None,
        title: str = "",
        subtitle: str = "",
    ) -> None:
        self._freqs = [float(f) for f in freqs_hz if f > 0]
        self._z_mag = [max(float(z), 1e-6) for z in z_mag_ohm[: len(self._freqs)]]
        self._target_z = max(float(target_z_ohm), 1e-4)
        self._peaks = list(peaks or [])
        self._title = title or "PDN Impedance |Z(f)|"
        self._subtitle = subtitle
        self.Refresh()

    def _on_size(self, event: wx.SizeEvent) -> None:
        self.Refresh()
        event.Skip()

    def _on_left_down(self, event: wx.MouseEvent) -> None:
        if not self._on_peak_click or not self._peak_hitboxes:
            return
        mx, my = event.GetX(), event.GetY()
        best = min(
            self._peak_hitboxes,
            key=lambda hb: math.hypot(mx - hb[0], my - hb[1]),
        )
        if math.hypot(mx - best[0], my - best[1]) <= 28.0:
            self._on_peak_click(best[2], best[3])

    def _on_paint(self, event: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        w, h = self.GetClientSize()
        dc.SetBrush(wx.Brush(wx.Colour(255, 255, 255)))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(0, 0, w, h)

        dc.SetTextForeground(wx.Colour(15, 23, 42))
        dc.DrawText(self._title, 12, 6)
        if self._subtitle:
            dc.SetTextForeground(wx.Colour(71, 85, 105))
            dc.DrawText(self._subtitle, 12, 22)

        self._peak_hitboxes = []
        if len(self._freqs) < 2 or len(self._z_mag) < 2:
            dc.SetTextForeground(wx.Colour(100, 116, 139))
            dc.DrawLabel("No impedance curve data yet.", wx.Rect(20, 50, max(10, w - 40), max(10, h - 70)), wx.ALIGN_CENTER)
            return

        left, right, top, bottom = 58, 18, 44, 34
        pw = max(40, w - left - right)
        ph = max(40, h - top - bottom)

        f_min = min(self._freqs)
        f_max = max(self._freqs)
        lf_min = math.floor(math.log10(max(f_min, 1.0)))
        lf_max = math.ceil(math.log10(max(f_max, f_min * 10.0)))

        z_min = min(min(self._z_mag), self._target_z * 0.2)
        z_max = max(max(self._z_mag), self._target_z * 2.5)
        lz_min = math.floor(math.log10(max(z_min, 1e-4)))
        lz_max = math.ceil(math.log10(max(z_max, z_min * 10.0)))
        if lz_max <= lz_min:
            lz_max = lz_min + 1

        def _x(f_hz: float) -> int:
            t = (math.log10(max(f_hz, 1.0)) - lf_min) / max(1e-6, lf_max - lf_min)
            return left + int(round(max(0.0, min(1.0, t)) * pw))

        def _y(z_ohm: float) -> int:
            t = (math.log10(max(z_ohm, 1e-5)) - lz_min) / max(1e-6, lz_max - lz_min)
            return top + ph - int(round(max(0.0, min(1.0, t)) * ph))

        # Plot frame & log grid
        dc.SetBrush(wx.Brush(wx.Colour(248, 250, 252)))
        dc.SetPen(wx.Pen(wx.Colour(148, 163, 184), 1))
        dc.DrawRectangle(left, top, pw, ph)

        dc.SetPen(wx.Pen(wx.Colour(226, 232, 240), 1))
        dc.SetTextForeground(wx.Colour(71, 85, 105))
        for dec in range(lf_min, lf_max + 1):
            fx = 10.0 ** dec
            gx = _x(fx)
            dc.DrawLine(gx, top, gx, top + ph)
            lbl = f"{int(fx / 1e6)}M" if fx >= 1e6 else (f"{int(fx / 1e3)}k" if fx >= 1e3 else f"{int(fx)}")
            dc.DrawText(lbl, gx - 10, top + ph + 4)

        for dec in range(lz_min, lz_max + 1):
            zy = 10.0 ** dec
            gy = _y(zy)
            dc.DrawLine(left, gy, left + pw, gy)
            lbl = f"{zy * 1e3:.0f}m" if zy < 1.0 else f"{zy:.0f}Ω"
            dc.DrawText(lbl, 6, gy - 7)

        # Target impedance dashed red line
        ty = _y(self._target_z)
        dc.SetPen(wx.Pen(wx.Colour(220, 38, 38), 2, wx.PENSTYLE_LONG_DASH))
        dc.DrawLine(left, ty, left + pw, ty)
        dc.SetTextForeground(wx.Colour(185, 28, 28))
        dc.DrawText(f"Z_target = {self._target_z * 1e3:.0f} mΩ", left + 6, max(top + 2, ty - 16))

        # Impedance curve polyline
        pts = [wx.Point(_x(f), _y(z)) for f, z in zip(self._freqs, self._z_mag)]
        dc.SetPen(wx.Pen(wx.Colour(37, 99, 235), 2))
        dc.DrawLines(pts)

        # Resonance peak markers (clickable!)
        for pk in self._peaks[:5]:
            f_mhz = float(pk.get("freq_mhz", 0.0))
            z_o = float(pk.get("z_ohm", 0.0))
            if f_mhz <= 0 or z_o <= 0:
                continue
            px = _x(f_mhz * 1e6)
            py = _y(z_o)
            self._peak_hitboxes.append((px, py, f_mhz, z_o))
            dc.SetBrush(wx.Brush(wx.Colour(234, 88, 12)))
            dc.SetPen(wx.Pen(wx.Colour(154, 52, 18), 1))
            dc.DrawCircle(px, py, 5)
            dc.SetTextForeground(wx.Colour(154, 52, 18))
            dc.DrawText(f"{z_o:.2f}Ω@{f_mhz:.1f}M", min(px + 6, left + pw - 78), max(top + 2, py - 14))
