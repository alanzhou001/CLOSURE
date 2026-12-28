"""Sealed, single-file engineering exercises. No checkout paths in model or browser input.

Pure bounded integer functions are interpreted here. Neither checkout code nor a
proposed patch can import modules, spawn commands or access the machine.
"""

import ast
import operator
import os
from pathlib import Path
import re
import stat
from uuid import UUID

from .core import digest, require
from .crew_tools import unpack
from .hosts import apply_patch

BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
FUNCS = {"min": min, "max": max, "abs": abs}
HOSTS = {"patch": "codex", "inspect": "claude"}
_HEX = re.compile("[0-9a-f]{64}")


def _integer(v):
    if type(v) is not int or abs(v) >= 2**63:
        raise ValueError("bounded integer required")
    return v


def expression(source):
    if (
        type(source) is not str
        or len(source.encode()) > 2048
        or not source.endswith("\n")
        or "\r" in source
        or "\x00" in source
    ):
        raise ValueError("invalid source")
    try:
        module = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise ValueError("invalid syntax") from exc
    if len(module.body) != 1:
        raise ValueError("one definition required")
    fn = module.body[0]
    if (
        not isinstance(fn, ast.FunctionDef)
        or fn.decorator_list
        or fn.returns
        or fn.type_comment
        or getattr(fn, "type_params", None)
        or not re.fullmatch("[a-z][A-Za-z0-9_]{0,39}", fn.name)
    ):
        raise ValueError("one plain function required")
    args = fn.args
    if (
        args.defaults
        or args.kw_defaults
        or args.kwonlyargs
        or args.posonlyargs
        or args.vararg
        or args.kwarg
        or not 1 <= len(args.args) <= 5
        or any(a.annotation or not a.arg.isascii() for a in args.args)
    ):
        raise ValueError("positional integer arguments required")
    names = tuple(a.arg for a in args.args)
    if len(set(names)) != len(names) or set(names) & set(FUNCS):
        raise ValueError("invalid names")
    if len(fn.body) != 1:
        raise ValueError("one return statement required")
    stmt = fn.body[0]
    if not isinstance(stmt, ast.Return) or stmt.value is None or len(list(ast.walk(stmt))) > 100:
        raise ValueError("one bounded return expression required")

    def build(node):
        # Validate ALL arms, including branches no public test would take.
        if isinstance(node, ast.Name) and node.id in names:
            return lambda values: values[node.id]
        if isinstance(node, ast.Constant):
            n = _integer(node.value)
            return lambda values: n
        if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.USub, ast.UAdd):
            sign = -1 if type(node.op) is ast.USub else 1
            arg = build(node.operand)
            return lambda values: _integer(sign * _integer(arg(values)))
        if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
            left, right, op = build(node.left), build(node.right), BINARY[type(node.op)]
            return lambda values: _integer(op(_integer(left(values)), _integer(right(values))))
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in COMPARE:
            left, right, op = build(node.left), build(node.comparators[0]), COMPARE[type(node.ops[0])]
            return lambda values: op(_integer(left(values)), _integer(right(values)))
        if isinstance(node, ast.IfExp):
            condition, yes, no = build(node.test), build(node.body), build(node.orelse)
            return lambda values: (yes if condition(values) else no)(values)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FUNCS
            and not node.keywords
            and (len(node.args) == 1 if node.func.id == "abs" else 2 <= len(node.args) <= 6)
        ):
            items, call = [build(a) for a in node.args], FUNCS[node.func.id]
            return lambda values: _integer(call(*[_integer(a(values)) for a in items]))
        raise ValueError("unsupported expression")

    evaluate = build(stmt.value)

    def invoke(xs):
        return _integer(evaluate(dict(zip(names, map(_integer, xs), strict=True))))

    return (fn.name, names), invoke


def suite(source, cases):
    _, invoke = expression(source)
    if type(cases) is not list or not 1 <= len(cases) <= 64:
        raise ValueError("empty or oversized suite")
    seen = set()
    for case in cases:
        if (
            type(case) is not dict
            or set(case) != {"args", "expected"}
            or not isinstance(case["args"], list)
            or len(case["args"]) > 5
            or tuple(map(_integer, case["args"])) in seen
        ):
            raise ValueError("invalid case")
        seen.add(tuple(case["args"]))
        _integer(case["expected"])
    results = []
    for case in cases:
        try:
            results.append(invoke(case["args"]) == case["expected"])
        except ArithmeticError:
            results.append(False)
    return dict(passed=sum(results), total=len(results), suite=digest(cases), outcomes=digest(results))


def lock(path):
    """Only the local operator can install an immutable input and binaries at startup."""
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 32768
            or info.st_nlink != 1
        ):
            raise ValueError("private case file required")
        case = unpack(f.read(32769).decode())
    check(case)
    return case


def check(case):
    if (
        set(case) != {"id", "file", "source", "public", "holdout", "repository", "hosts"}
        or str(UUID(case["id"])) != case["id"]
        or not _HEX.fullmatch(case["repository"])
        or not re.fullmatch("[a-z][a-z0-9_]{0,48}\\.py", case["file"])
        or set(case["hosts"]) != {"codex", "claude"}
    ):
        raise ValueError("invalid case document")
    for h in case["hosts"].values():
        if (
            set(h) != {"executable", "sha256", "version"}
            or not Path(h["executable"]).is_absolute()
            or not _HEX.fullmatch(h["sha256"])
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", h["version"])
        ):
            raise ValueError("invalid host manifest")
    # Confirm a failure and disjoint tests before a worker can claim any work.
    before = suite(case["source"], case["public"])
    if before["passed"] == before["total"]:
        raise ValueError("no public regression")
    suite(case["source"], case["holdout"])
    if {tuple(c["args"]) for c in case["public"]} & {tuple(c["args"]) for c in case["holdout"]}:
        raise ValueError("holdout overlaps public tests")
    return {"case_id": case["id"], "digest": digest(case)}


def validate_case(tx, spec, source):
    case = tx.settings.engineering
    require(
        case is not None and check(case) == spec and case["source"] == source,
        "SCOPE_DENIED",
        "本机未启用相符的隔离代码案例，或输入、测试与宿主已变化。",
    )
    return case


def regression(case, delta):
    name = case["file"]
    source = case["source"]
    new = apply_patch({name: source}, delta)[name]
    if expression(new)[0] != expression(source)[0]:
        raise ValueError("changed function or parameters")
    return {
        "baseline": suite(source, case["public"]),
        "public": suite(new, case["public"]),
        "holdout": suite(new, case["holdout"]),
        "before": digest(source),
        "after": digest(new),
        "repository": case["repository"],
    }


def passed(tests):
    return tests["baseline"]["passed"] < tests["baseline"]["total"] and all(
        tests[k]["passed"] == tests[k]["total"] for k in ("public", "holdout")
    )
