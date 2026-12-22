"""A Formula's text (execution-model.md 5.5): numbers, pi, + - * /, brackets, sqrt, min, max and $i, evaluated on
numbers or numpy arrays (one value per run)."""
from __future__ import annotations

import ast
import re

import numpy as np

_FUNCTIONS = {"sqrt": np.sqrt, "min": lambda *a: np.minimum.reduce(np.broadcast_arrays(*a)),
              "max": lambda *a: np.maximum.reduce(np.broadcast_arrays(*a))}


def compile_formula(text: str):
    """The formula as a function of its arguments (a sequence: $0, $1, ...)."""
    tree = ast.parse(re.sub(r"\$(\d+)", r"_a\1", text), mode="eval")

    def ev(node, args):
        if isinstance(node, ast.Expression):
            return ev(node.body, args)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id == "pi":
                return np.pi
            if node.id.startswith("_a"):
                return args[int(node.id[2:])]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = ev(node.operand, args)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, right = ev(node.left, args), ev(node.right, args)
            return {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide}[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS:
            return _FUNCTIONS[node.func.id](*(ev(a, args) for a in node.args))
        raise ValueError(f"not in a Formula's grammar: {ast.dump(node)[:80]}")

    ev(tree, _Probe())      # fails now on anything outside the grammar
    return lambda args: ev(tree, args)


class _Probe:
    def __getitem__(self, i):
        return 1.0
