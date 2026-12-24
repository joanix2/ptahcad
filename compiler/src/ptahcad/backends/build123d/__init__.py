"""build123d / OpenCascade backend (``cad`` extra), ADR-005.

The backend works in millimetres, the unit STEP and STL files conventionally
use; the Geometry IR is in metres, so every length is scaled by 1000 here.
"""

from ptahcad.backends.build123d.evaluate import BackendResult, realise
from ptahcad.backends.build123d.export import ExportReport, export_3mf, export_step, export_stl
from ptahcad.backends.build123d.validate import SolidReport, validate

__all__ = [
    "BackendResult",
    "ExportReport",
    "SolidReport",
    "export_3mf",
    "export_step",
    "export_stl",
    "realise",
    "validate",
]
