"""Laser cutting: flat solids sliced into panels, nested on sheets, SVG (ADR-021).

The shapes to cut, boxes included, are written in the DSL (``stdlib/laser``,
ADR-022); this package only turns flat solids into cutting files.
"""

from ptahcad.laser.panel import Hole, Panel

__all__ = ["Hole", "Panel"]
