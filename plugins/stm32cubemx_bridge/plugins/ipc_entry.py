"""Standalone IPC Action Entrypoint for Plugin 4 — Drift STM32CubeMX Pin Bridge."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _bootstrap_paths() -> None:
    here = Path(__file__).resolve().parent
    bundle = here / "_bundle"
    if bundle.is_dir() and str(bundle) not in sys.path:
        sys.path.insert(0, str(bundle))
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    for p in here.parents:
        if (p / "tools" / "kicad_toolkit_core").is_dir():
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
            break


def main(argv: list[str] | None = None) -> int:
    _bootstrap_paths()
    parser = argparse.ArgumentParser(description="Drift STM32CubeMX Pin Bridge (KiCad 9/10 Plugin)")
    parser.add_argument("--sch", default="", help="Path to root .kicad_sch file")
    parser.add_argument("--ioc", default="", help="Path to .ioc or .ioc2 file")
    args = parser.parse_args(argv)

    import wx
    from frame import Stm32CubeMxBridgeFrame

    app = wx.App(False)
    frame = Stm32CubeMxBridgeFrame(None, sch_path=args.sch or None, ioc_path=args.ioc or None)
    frame.Show()
    app.MainLoop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
