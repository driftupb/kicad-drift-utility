"""Consistent color tokens and visual styling for all 4 KiCad GUI plugins."""

from __future__ import annotations

from typing import Tuple

RGB = Tuple[int, int, int]

COLORS: dict[str, RGB] = {
    "red_fg": (150, 18, 28),
    "red_bg": (255, 235, 238),
    "red_border": (210, 38, 48),
    "amber_fg": (146, 64, 14),
    "amber_bg": (255, 248, 225),
    "amber_border": (217, 119, 6),
    "green_fg": (22, 101, 52),
    "green_bg": (220, 252, 231),
    "green_border": (22, 163, 74),
    "teal_fg": (17, 94, 89),
    "teal_bg": (224, 247, 244),
    "teal_border": (13, 148, 136),
    "purple_fg": (91, 33, 182),
    "purple_bg": (243, 232, 255),
    "purple_border": (124, 58, 237),
    "gray_fg": (75, 85, 99),
    "gray_bg": (243, 244, 246),
    "gray_border": (156, 163, 175),
    "header_bg": (30, 41, 59),
    "header_fg": (248, 250, 252),
    "canvas_bg": (248, 250, 252),
    "changed_bg": (254, 249, 195),
}


def wx_colour(key: str):
    import wx

    r, g, b = COLORS.get(key, (50, 50, 50))
    return wx.Colour(r, g, b)
