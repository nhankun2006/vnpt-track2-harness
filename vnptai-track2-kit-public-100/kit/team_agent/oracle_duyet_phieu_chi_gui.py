"""Compatibility shim exposing shared desktop GUI helpers for D5/D6 workflows.

The legacy D1 voucher oracle solver has been replaced by the 4-layer D1
Agentic Hybrid architecture (d1_tools, d1_gui, d1_visual, d1_duyet_phieu_chi_gui).
"""
try:
    from team_agent.d1_tools import gui_click as click, gui_desktop_batch as desktop
except ImportError:
    from d1_tools import gui_click as click, gui_desktop_batch as desktop

__all__ = ["click", "desktop"]
