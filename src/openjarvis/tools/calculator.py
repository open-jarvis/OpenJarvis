"""Calculator tool — safe math evaluation via ``ast`` module."""

from __future__ import annotations

import ast
import math
import operator
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

# Allowed binary operators
_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

# Allowed unary operators
_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

# Allowed math functions (safe subset)
_MATH_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "log": math.log,
    "ln": math.log,  # alias: ln(x) == log(x)
    "log10": math.log10,
    "log2": math.log2,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "pi": math.pi,
    "e": math.e,
    "ceil": math.ceil,
    "floor": math.floor,
}

# --- Resource bounds -------------------------------------------------------
# A single call must never be able to run for an unbounded time: CPython
# integer operations are C code that holds the GIL, so a tool timeout cannot
# interrupt them (``round(5, -10**9)`` computes ``10**(10**9)``).  Every
# callable is therefore argument-checked *before* it runs, and every integer
# produced along the way is size-capped so no later operation can be made
# expensive by an earlier one.

#: ``round`` accepts ``ndigits`` only within +/- this many digits.
_MAX_ROUND_DIGITS = 15
#: Most arguments any single call may take (min/max are the only variadic ones).
_MAX_CALL_ARGS = 32
#: Largest integer (in bits, ~30k decimal digits) any intermediate may reach.
_MAX_INT_BITS = 100_000

#: name -> (min_args, max_args); keyword arguments are never accepted.
_CALL_ARITY: dict[str, tuple[int, int]] = {
    "abs": (1, 1),
    "round": (1, 2),
    "min": (1, _MAX_CALL_ARGS),
    "max": (1, _MAX_CALL_ARGS),
    "sqrt": (1, 1),
    "log": (1, 2),
    "ln": (1, 2),
    "log10": (1, 1),
    "log2": (1, 1),
    "sin": (1, 1),
    "cos": (1, 1),
    "tan": (1, 1),
    "ceil": (1, 1),
    "floor": (1, 1),
}


def _check_size(value: Any) -> Any:
    """Reject an integer too large to keep computing with safely."""
    if isinstance(value, int) and value.bit_length() > _MAX_INT_BITS:
        raise ValueError("Result too large")
    return value


def _check_call(fname: str, node: ast.Call, args: list[Any]) -> None:
    """Validate a whitelisted call's arguments before it is executed."""
    if node.keywords:
        raise ValueError(f"{fname}() does not accept keyword arguments")
    arity = _CALL_ARITY.get(fname)
    if arity is None:
        raise ValueError(f"{fname} is not callable")
    low, high = arity
    if not low <= len(args) <= high:
        expected = str(low) if low == high else f"{low} to {high}"
        raise ValueError(f"{fname}() takes {expected} argument(s), got {len(args)}")
    if fname == "round" and len(args) == 2:
        ndigits = args[1]
        if (
            isinstance(ndigits, bool)
            or not isinstance(ndigits, int)
            or abs(ndigits) > _MAX_ROUND_DIGITS
        ):
            raise ValueError(
                "round() ndigits must be an integer between "
                f"-{_MAX_ROUND_DIGITS} and {_MAX_ROUND_DIGITS}"
            )


def _safe_eval_node(node: ast.AST) -> Any:
    """Recursively evaluate an AST node using only whitelisted operations."""
    if isinstance(node, ast.Expression):
        return _safe_eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float, complex)):
            return _check_size(node.value)
        raise ValueError(f"Unsupported constant type: {type(node.value).__name__}")
    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type not in _BINOPS:
            raise ValueError(f"Unsupported operator: {op_type.__name__}")
        left = _safe_eval_node(node.left)
        right = _safe_eval_node(node.right)
        if op_type is ast.Pow and (abs(right) > 1000 or abs(left) > 1e12):
            raise ValueError("Exponent too large")
        return _check_size(_BINOPS[op_type](left, right))
    if isinstance(node, ast.UnaryOp):
        op_type = type(node.op)
        if op_type not in _UNARYOPS:
            raise ValueError(f"Unsupported unary operator: {op_type.__name__}")
        operand = _safe_eval_node(node.operand)
        return _UNARYOPS[op_type](operand)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only simple function calls are allowed")
        fname = node.func.id
        if fname not in _MATH_FUNCS:
            raise ValueError(f"Unknown function: {fname}")
        func = _MATH_FUNCS[fname]
        args = [_safe_eval_node(a) for a in node.args]
        _check_call(fname, node, args)
        return _check_size(func(*args))
    if isinstance(node, ast.Name):
        name = node.id
        if name in _MATH_FUNCS:
            val = _MATH_FUNCS[name]
            if isinstance(val, (int, float)):
                return val
        raise ValueError(f"unknown variable: {name}")
    raise ValueError(f"Unsupported expression type: {type(node).__name__}")


def safe_eval(expression: str) -> float:
    """Evaluate a math expression safely — Rust backend with Python fallback."""
    try:
        from openjarvis._rust_bridge import get_rust_module

        _rust = get_rust_module()
        return float(_rust.CalculatorTool().execute(expression))
    except ImportError:
        import ast as _ast

        # Support ^ as the power operator (common math/calculator notation).
        expression = expression.replace("^", "**")
        try:
            tree = _ast.parse(expression, mode="eval")
        except SyntaxError as exc:
            raise ValueError(f"Syntax error in expression: {exc}") from exc
        except (MemoryError, RecursionError) as exc:
            raise ValueError("Expression too complex") from exc
        try:
            return float(_safe_eval_node(tree.body))
        except ZeroDivisionError:
            return math.inf
        except RecursionError as exc:
            raise ValueError("Expression too complex") from exc


@ToolRegistry.register("calculator")
class CalculatorTool(BaseTool):
    """Safe math calculator using AST-based evaluation."""

    tool_id = "calculator"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="calculator",
            description=(
                "Evaluate a mathematical expression safely."
                " Supports arithmetic, math functions"
                " (sqrt, log, sin, cos), and constants."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": (
                            "Math expression to evaluate (e.g. '2+3*4', 'sqrt(16)')"
                        ),
                    },
                },
                "required": ["expression"],
            },
            category="math",
        )

    def execute(self, **params: Any) -> ToolResult:
        expression = params.get("expression", "")
        if not expression:
            return ToolResult(
                tool_name="calculator",
                content="No expression provided.",
                success=False,
            )
        if len(str(expression)) > 200:
            return ToolResult(
                tool_name="calculator",
                content="Error: expression too long",
                success=False,
            )
        try:
            result = safe_eval(expression)
            return ToolResult(
                tool_name="calculator",
                content=str(result),
                success=True,
            )
        except ZeroDivisionError:
            return ToolResult(
                tool_name="calculator",
                content="Error: division by zero",
                success=False,
            )
        except (ValueError, SyntaxError, TypeError, OverflowError) as exc:
            return ToolResult(
                tool_name="calculator",
                content=f"Error: {exc}",
                success=False,
            )


__all__ = ["CalculatorTool", "safe_eval"]
