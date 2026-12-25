"""A calculator that can only do arithmetic.

The expression comes from the language model, which may have been steered by the
text of an uploaded document, so it must never reach eval().
"""
import ast
import math
import operator

_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}
_FUNCTIONS = {
    name: getattr(math, name)
    for name in (
        "sqrt", "exp", "log", "log2", "log10", "sin", "cos", "tan", "asin", "acos",
        "atan", "atan2", "sinh", "cosh", "tanh", "degrees", "radians", "floor",
        "ceil", "fabs", "hypot",
    )
}
_FUNCTIONS.update({"abs": abs, "round": round, "min": min, "max": max})

_MAX_LENGTH = 300
_MAX_NUMBER = 1e100


def _check(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("only numbers are supported")
    if abs(value) > _MAX_NUMBER:
        raise ValueError("the number is too large")
    return value


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        return _check(node.value)
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("the exponent is too large")
        if isinstance(node.op, ast.Pow) and abs(left) > 1 and abs(right) * math.log10(abs(left)) > 100:
            raise ValueError("the result is too large")
        return _check(_BINARY[type(node.op)](left, right))
    if isinstance(node, ast.Call):
        func = node.func
        # Accept both sqrt(2) and math.sqrt(2).
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "math":
            name = func.attr
        elif isinstance(func, ast.Name):
            name = func.id
        else:
            name = None
        if name in _FUNCTIONS and not node.keywords:
            return _check(_FUNCTIONS[name](*[_eval(a) for a in node.args]))
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "math"
        and node.attr in _CONSTANTS
    ):
        return _CONSTANTS[node.attr]
    raise ValueError("only arithmetic is supported")


def calculate(expression: str) -> float | int:
    if len(expression) > _MAX_LENGTH:
        raise ValueError("the expression is too long")
    return _eval(ast.parse(expression.strip(), mode="eval"))
