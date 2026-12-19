"""Tests for the calculator tool."""

from __future__ import annotations

import math
import subprocess
import sys

import pytest

from openjarvis.tools.calculator import CalculatorTool, safe_eval


class TestSafeEval:
    def test_addition(self):
        assert safe_eval("2 + 3") == 5

    def test_subtraction(self):
        assert safe_eval("10 - 3") == 7

    def test_multiplication(self):
        assert safe_eval("4 * 5") == 20

    def test_division(self):
        assert safe_eval("10 / 4") == 2.5

    def test_floor_division(self):
        assert safe_eval("floor(10/3)") == 3

    def test_modulo(self):
        assert safe_eval("10 % 3") == 1

    def test_power(self):
        assert safe_eval("2^10") == 1024

    def test_negative(self):
        assert safe_eval("-5 + 3") == -2

    def test_nested_expressions(self):
        assert safe_eval("(2 + 3) * (4 - 1)") == 15

    def test_sqrt(self):
        assert safe_eval("sqrt(16)") == 4.0

    def test_log(self):
        assert abs(safe_eval("ln(e)") - 1.0) < 1e-10

    def test_pi_constant(self):
        assert abs(safe_eval("pi") - math.pi) < 1e-10

    def test_trig(self):
        assert abs(safe_eval("sin(0)")) < 1e-10
        assert abs(safe_eval("cos(0)") - 1.0) < 1e-10

    def test_division_by_zero(self):
        # meval returns infinity for division by zero
        assert safe_eval("1 / 0") == math.inf

    def test_syntax_error(self):
        with pytest.raises(ValueError):
            safe_eval("2 +")

    def test_unsupported_string_constant(self):
        with pytest.raises(ValueError):
            safe_eval("'hello'")

    def test_unknown_function(self):
        with pytest.raises(ValueError, match="Unknown function"):
            safe_eval("exec(1)")

    def test_unknown_variable(self):
        with pytest.raises(ValueError, match="unknown variable"):
            safe_eval("x + 1")


class TestCalculatorTool:
    def test_spec(self):
        tool = CalculatorTool()
        assert tool.spec.name == "calculator"
        assert tool.spec.category == "math"

    def test_basic_math(self):
        tool = CalculatorTool()
        result = tool.execute(expression="2 + 3 * 4")
        assert result.success is True
        assert result.content == "14.0"

    def test_empty_expression(self):
        tool = CalculatorTool()
        result = tool.execute(expression="")
        assert result.success is False

    def test_no_expression(self):
        tool = CalculatorTool()
        result = tool.execute()
        assert result.success is False

    def test_division_by_zero_error(self):
        tool = CalculatorTool()
        result = tool.execute(expression="1/0")
        # meval returns infinity for division by zero (not an error)
        assert result.success is True
        assert result.content == "inf"

    def test_invalid_expression_error(self):
        tool = CalculatorTool()
        result = tool.execute(expression="import os")
        assert result.success is False

    def test_openai_function_format(self):
        tool = CalculatorTool()
        fn = tool.to_openai_function()
        assert fn["function"]["name"] == "calculator"
        assert "expression" in fn["function"]["parameters"]["properties"]


# ---------------------------------------------------------------------------
# Resource bounds: no argument may make a single call unbounded
# ---------------------------------------------------------------------------
# ``round(5, -10**9)`` makes int.__round__ compute 10**(10**9).  That is C code
# holding the GIL: neither a thread timeout nor the 30 s tool timeout can cancel
# it.  The hostile cases therefore run in a child process with a hard timeout,
# so a regression FAILS (TimeoutExpired -> pytest.fail) instead of hanging the
# test run.

_PROBE = """
import sys
from openjarvis.tools.calculator import CalculatorTool, safe_eval

expression, mode = sys.argv[1], sys.argv[2]
if mode == "tool":
    result = CalculatorTool().execute(expression=expression)
    print("TOOL", result.success, result.content)
else:
    try:
        safe_eval(expression)
        print("EVALUATED")
    except ValueError as exc:
        print("REJECTED", exc)
"""

_HOSTILE_ROUND = [
    "round(5, -1000000000)",
    "round(5, -10**9)",
    "round(123456789, -2000000000)",
    "round(7, -999999999)",
]


def _probe(expression: str, mode: str = "eval", timeout: float = 8.0) -> str:
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PROBE, expression, mode],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"{expression!r} did not return within {timeout}s (unbounded)")
    return proc.stdout.strip()


class TestRoundIsBounded:
    @pytest.mark.parametrize("expression", _HOSTILE_ROUND)
    def test_huge_negative_ndigits_is_rejected_promptly(self, expression):
        out = _probe(expression)
        assert out.startswith("REJECTED"), out
        assert "ndigits" in out

    @pytest.mark.parametrize("expression", _HOSTILE_ROUND[:2])
    def test_the_tool_reports_a_clear_error_for_huge_ndigits(self, expression):
        out = _probe(expression, mode="tool")
        assert out.startswith("TOOL False"), out
        assert "ndigits" in out

    @pytest.mark.parametrize(
        "expression",
        [
            "round(1.5, 10**9)",
            "round(1.5, 1000000000)",
            "round(5, 16)",
            "round(5, -16)",
            "round(1.5, 100)",
        ],
    )
    def test_ndigits_beyond_15_is_rejected(self, expression):
        with pytest.raises(ValueError, match="ndigits"):
            safe_eval(expression)

    @pytest.mark.parametrize(
        "expression",
        ["round(5, 2.0)", "round(5, 2.5)", "round(5, True)", "round(5, 1j)"],
    )
    def test_ndigits_must_be_a_real_integer(self, expression):
        with pytest.raises(ValueError, match="ndigits"):
            safe_eval(expression)

    def test_keyword_ndigits_is_rejected_not_silently_ignored(self):
        with pytest.raises(ValueError, match="keyword"):
            safe_eval("round(5, ndigits=-1000000000)")
        with pytest.raises(ValueError, match="keyword"):
            safe_eval("round(5, ndigits=3)")

    def test_tool_returns_failure_for_out_of_range_ndigits(self):
        result = CalculatorTool().execute(expression="round(1.5, 10**9)")
        assert result.success is False
        assert "ndigits" in result.content

    @pytest.mark.parametrize(
        ("expression", "expected"),
        [
            ("round(3.14159, 2)", 3.14),
            ("round(1234, -2)", 1200),
            ("round(2.5)", 2),
            ("round(3.5)", 4),
            ("round(-1234.5678, 2)", -1234.57),
            ("round(5, 0)", 5),
            ("round(1.5, 15)", 1.5),
            ("round(5, -15)", 0),
            ("round(123456789012345678, -15)", 123000000000000000),
            ("round(1234, 1+1)", 1234),
            ("round(sqrt(2), 3)", 1.414),
        ],
    )
    def test_normal_calls_still_work(self, expression, expected):
        assert safe_eval(expression) == pytest.approx(expected)

    def test_tool_still_rounds(self):
        result = CalculatorTool().execute(expression="round(3.14159, 2)")
        assert result.success is True
        assert result.content == "3.14"


class TestOtherCallablesAreBounded:
    @pytest.mark.parametrize(
        "expression",
        [
            "abs(1, 2)",
            "abs()",
            "sqrt(1, 2)",
            "sin()",
            "cos(1, 2)",
            "ceil(1, 2)",
            "floor()",
            "log10(1, 2)",
            "log2()",
            "log(1, 2, 3)",
            "min()",
            "max()",
            "round()",
            "round(1, 2, 3)",
        ],
    )
    def test_wrong_argument_counts_are_a_clear_value_error(self, expression):
        with pytest.raises(ValueError, match="argument"):
            safe_eval(expression)

    def test_too_many_arguments_are_rejected(self):
        ok = "max(" + ",".join(["1"] * 32) + ")"
        too_many = "max(" + ",".join(["1"] * 33) + ")"
        assert safe_eval(ok) == 1
        with pytest.raises(ValueError, match="argument"):
            safe_eval(too_many)

    @pytest.mark.parametrize(
        "expression",
        ["max(1, 2, key=3)", "min(1, 2, default=0)", "log(8, base=2)", "abs(x=1)"],
    )
    def test_keyword_arguments_are_never_silently_ignored(self, expression):
        with pytest.raises(ValueError, match="keyword"):
            safe_eval(expression)

    @pytest.mark.parametrize("expression", ["pi(1)", "e(2)", "pi()"])
    def test_constants_are_not_callable(self, expression):
        with pytest.raises(ValueError, match="not callable"):
            safe_eval(expression)

    def test_legitimate_calls_are_unaffected(self):
        assert safe_eval("max(1, 5, 3)") == 5
        assert safe_eval("min(4, 2, 8)") == 2
        assert safe_eval("abs(-3.5)") == 3.5
        assert safe_eval("log(8, 2)") == pytest.approx(3)
        assert safe_eval("log10(1000)") == pytest.approx(3)
        assert safe_eval("log2(8)") == pytest.approx(3)
        assert safe_eval("ceil(2.1) + floor(2.9)") == 5
        assert safe_eval("sqrt(16) * pi") == pytest.approx(4 * math.pi)

    def test_power_limit_is_kept(self):
        with pytest.raises(ValueError, match="Exponent too large"):
            safe_eval("2**1001")
        with pytest.raises(ValueError, match="Exponent too large"):
            safe_eval("1000000000001**2")
        assert safe_eval("2**1000") == 2.0**1000


class TestIntermediateResultsAreCapped:
    def test_runaway_integer_growth_is_rejected(self):
        # 200 factors of 10**999 would reach ~660k bits; safe_eval has no
        # length cap of its own, so the size cap is what stops this.
        expression = "*".join(["(10**999)"] * 200)
        with pytest.raises(ValueError, match="too large"):
            safe_eval(expression)

    def test_large_but_bounded_intermediates_still_work(self):
        # ~6.6k-bit intermediate, small result.
        assert safe_eval("(10**999 * 10**999) % 7") == pow(10, 1998, 7)

    @pytest.mark.parametrize("expression", ["-" * 100_000 + "1", "(" * 100_000 + "1"])
    def test_pathological_nesting_is_a_value_error(self, expression):
        with pytest.raises(ValueError):
            safe_eval(expression)
