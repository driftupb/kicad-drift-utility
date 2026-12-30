"""Shared headless core for the KiCad 9/10 GUI Plugin Suite and MCP servers.

Provides one single source of truth for:
- Via Stitch Undoer (`via_stitch`)
- Smart Decoupling Fanout & Plane Auto-Detection (`decoupling`)
- QSPICE / LTspice PDN Impedance Analysis with Vendor SPICE Matching (`pdn_sim`)
- KiCad 9/10 IPC API Client & Canvas Overlay Manager (`pcb_ipc`)
- Tagged Non-Electrical Schematic Badge Engine (`sch_badges`)
- Standalone Schematic Cross-Reference Annotator (`sch_xrefs`)
- Sidecar Schematic Crop Renderer (`sch_crop`)
- 3D Link `${KIPRJMOD}` Portability Fixer (`lib_3d_fix`)
- Unified MCP Backend Facade (`wrappers`)
"""

from __future__ import annotations

__version__ = "1.0.0"
