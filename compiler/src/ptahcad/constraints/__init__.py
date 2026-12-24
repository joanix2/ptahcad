"""Linear constraint problems over dimensioned unknowns, with provenance (LINK-001).

The problem model (:mod:`ptahcad.constraints.linear`) is pure Python; solvers
are adapters (:mod:`ptahcad.constraints.z3_backend`).
"""

from ptahcad.constraints.linear import (
    Constraint,
    Lin,
    Problem,
    Relation,
    Solution,
    Status,
)

__all__ = ["Constraint", "Lin", "Problem", "Relation", "Solution", "Status"]
