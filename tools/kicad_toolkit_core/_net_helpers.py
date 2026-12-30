"""Zero-dependency pure-Python net & component classification helpers.

Allows `kicad_toolkit_core` and all 4 wxPython GUI plugins to boot cleanly inside
KiCad 10's bundled Python runtime without requiring `networkx` or `ortools` at import time.
"""

from __future__ import annotations

import re
from typing import Any


def is_gnd_net(net: str) -> bool:
    leaf = (net or "").rsplit("/", 1)[-1].upper()
    return bool(re.match(r"^(?:A|D|P|CHASSIS_?)?GND\d*$|^VSS\w*$", leaf))


def is_power_or_gnd_net(net_name: str) -> bool:
    if not net_name:
        return False
    leaf = net_name.rsplit("/", 1)[-1].upper()
    if is_gnd_net(leaf):
        return True
    if re.match(r"^[+-]?\d+(?:[._V]\d+)?V\d*$", leaf):
        return True
    return bool(
        re.match(
            r"^(?:VCC|VDD|VBUS|VBAT|VIN|VOUT|VREF|AVDD|DVDD|PVDD|PWR|SUP|3V3|5V|1V8|2V5|12V|24V)",
            leaf,
        )
    )


def ref_prefix(ref: str) -> str:
    m = re.match(r"^([A-Za-z_]+)", ref or "")
    return m.group(1).upper() if m else ""


def is_decoupling_cap(fp: dict[str, Any]) -> tuple[bool, str | None]:
    """Return `(True, rail_net)` if footprint is a 2-pin capacitor bridging a power rail to GND."""
    if ref_prefix(fp.get("ref", "")) != "C":
        return (False, None)
    nets = [p["net"] for p in fp.get("pads", []) if p.get("net")]
    uniq = sorted(set(nets))
    if len(uniq) != 2:
        return (False, None)
    a, b = uniq
    if is_gnd_net(a) and is_power_or_gnd_net(b) and not is_gnd_net(b):
        return (True, b)
    if is_gnd_net(b) and is_power_or_gnd_net(a) and not is_gnd_net(a):
        return (True, a)
    return (False, None)


def infer_rail_voltage(net_name: str) -> float | None:
    """Infer nominal DC voltage from common rail names (`+3V3`, `+1V8`, `5V`, `VBUS`, `GND`)."""
    if not net_name:
        return None
    leaf = net_name.rsplit("/", 1)[-1].upper()
    if is_gnd_net(leaf):
        return 0.0
    m = re.search(r"([+-]?)(\d+)V(\d+)", leaf)
    if m:
        sign = -1.0 if m.group(1) == "-" else 1.0
        return sign * float(f"{m.group(2)}.{m.group(3)}")
    m2 = re.search(r"([+-]?)(\d+(?:\.\d+)?)V(?:\b|_|$)", leaf)
    if m2:
        sign = -1.0 if m2.group(1) == "-" else 1.0
        return sign * float(m2.group(2))
    if "VBUS" in leaf:
        return 5.0
    return None


def segment_hits_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    rect: list[float],
    pad: float = 0.0,
) -> bool:
    """Liang-Barsky segment-vs-AABB intersection check."""
    xmin, ymin, xmax, ymax = rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - xmin), (dx, xmax - x1), (-dy, y1 - ymin), (dy, ymax - y1)):
        if abs(p) < 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1
