"""What the validator and the planner ask of an Expression's tree (section 5.5 of ``docs/execution-model.md``): its degree in the
states that change, which is what the linearity rule (``formula.linear``) asks, and whether a ``min`` or ``max`` is over one.

The tree is that of the reading (``model.Apply``, ``Pi``, and the leaves); ``varying`` says of a leaf whether it reads a state that
changes.
"""

from __future__ import annotations

from typing import Callable

from modplan.execution.model import Apply

Varying = Callable[[object], bool]


def degree(node: object, varying: Varying) -> int:
    """The degree of the tree in the leaves that ``varying`` names: 0 for a constant, 1 for a linear formula; a product of two of
    them has degree 2, and so has a division by one (a ``times`` of several adds the degrees of its arguments)."""
    if not isinstance(node, Apply):
        return int(node is not None and varying(node))
    degrees = [degree(a, varying) for a in node.args]
    if node.op == "*":
        return sum(degrees)
    if node.op == "/":
        return degrees[0] if degrees[1] == 0 else 2
    return max(degrees, default=0)                           # + - neg, and min and max: piecewise linear, as linear as their arguments


def piecewise(node: object, varying: Varying) -> bool:
    """Whether a ``min`` or ``max`` has an argument that depends on a leaf that ``varying`` names (a state that changes): linear
    pieces, but not a linear formula, where the condition is watched over time (section 5.5)."""
    if not isinstance(node, Apply):
        return False
    if node.op in ("min", "max") and any(degree(a, varying) > 0 for a in node.args):
        return True
    return any(piecewise(a, varying) for a in node.args)
