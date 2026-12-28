"""Independent evidence checks. Do not call the worker's aggregation functions."""

import csv
import io
from fractions import Fraction
from hashlib import sha256

from .crew_tools import METHODS, REPRODUCE, REVISION, unpack


def _decimal(x, places=None):
    if places is None:
        # Column precision <= 6 places and metric conversion <= 3 places.
        if (x * 10**9).denominator != 1:
            raise ValueError("precision")
        return _decimal(x, 9).rstrip("0").rstrip(".") if x else "0"
    scaled = round(x * (10**places))
    whole, part = divmod(abs(scaled), 10**places)
    return ("-" if scaled < 0 else "") + str(whole) + "." + str(part).zfill(places)


def difference(raw, columns):
    lines = list(csv.reader(io.StringIO(raw.removeprefix("\ufeff"), newline=""), strict=True))
    indices = [lines[0].index(col) for col in columns]
    rows = [tuple(r[i].strip() for i in indices) for r in lines[1:]]
    seen = set()
    sample = []
    repeats = updates = 0
    for i, row in enumerate(rows):
        k = row[0]
        if k in seen:
            old = next(j for j in range(i - 1, -1, -1) if rows[j][0] == k)
            if lines[old + 1] == lines[i + 1]:
                repeats += 1
            else:
                updates += 1
        seen.add(k)
        if all(later[0] != k for later in rows[i + 1 :]):
            sample.append(row)
    # Derive the conversion by base-unit family independently of the tool table.
    scales = {
        "g": {"kg": 1000, "g": 1, "mg": Fraction(1, 1000)},
        "m": {"km": 1000, "m": 1, "cm": Fraction(1, 100), "mm": Fraction(1, 1000)},
        "s": {"min": 60, "ms": Fraction(1, 1000), "s": 1},
        "元": {"分": Fraction(1, 100), "元": 1, "万元": 10000},
        "1": {"1": 1},
    }
    results = []
    for name in sorted({s[1] for s in sample}):
        selected = [s for s in sample if s[1] == name]
        base = next(k for k, v in scales.items() if all(s[-1] in v for s in selected))
        pairs = [
            (Fraction(before) * scales[base][u], Fraction(after) * scales[base][u])
            for _, _, before, after, u in selected
            if all(v.lower() not in ("-", "na", "n/a", "", "null") for v in [before, after])
        ]
        delta = sum((p[1] for p in pairs), Fraction(0)) - sum((p[0] for p in pairs), Fraction(0))
        results.append(
            {
                "group": name,
                "n": len(pairs),
                "unit": base,
                "missing": len(selected) - len(pairs),
                "delta": _decimal(delta),
            }
        )
    return {"rows": results, "corrections": updates, "duplicates": repeats}


def study(raw, spec):
    table = list(csv.DictReader(io.StringIO(raw.lstrip("\ufeff"), newline=""), strict=True))
    name = spec["group"]
    rows = []
    for group in sorted({row[name].strip() for row in table}):
        values = [Fraction(row[spec["value"]].strip()) for row in table if row[name].strip() == group]
        observed = {
            "count": len(values),
            "sum": sum(values),
            "mean": sum(values) / len(values),
            "min": min(values),
            "max": max(values),
        }[spec["metric"]]
        rows.append({"group": group, "n": len(values), "estimate": _decimal(observed, 6)})
    from .crew_tools import citation

    references = list(csv.reader(io.StringIO(spec["table"].lstrip("\ufeff"), newline=""), strict=True))
    mapping = {key.strip(): value.strip() for key, value in references[1:]}
    if (
        references[0] != ["group", "reference"]
        or len(references) != len(rows) + 1
        or len(mapping) != len(rows)
    ):
        raise ValueError("missing references")
    comparison = []
    for row in rows:
        x = mapping[row["group"]]
        delta = Fraction(row["estimate"]) - Fraction(x)
        comparison.append(
            dict(
                group=row["group"],
                reference=x,
                delta=_decimal(delta),
                reproduced=abs(delta) <= Fraction(spec["tolerance"]),
            )
        )
    return {
        "rows": rows,
        "comparison": comparison,
        "tolerance": spec["tolerance"],
        "citation": sha256(citation(spec).encode()).hexdigest(),
        "metric": spec["metric"],
        "locator": spec["locator"],
        "source": spec["source"],
        "dictionary": spec["dictionary"],
        "columns": [name, spec["value"]],
        "script": REPRODUCE,
    }


def table_evidence(method, expected):
    if method == "compare":
        return [expected]
    if method == "synthesis":
        return [
            ref["data"]
            for ref in expected["references"]
            if ref["method"] == "compare" and ref.get("selection", {}).get("selected", True)
        ]
    return []


def check_signals(method, expected, result):
    """Independently verify model decisions, including which row has missing data."""
    signals = []
    for table in table_evidence(method, expected):
        for row in table["rows"]:
            change = Fraction(row["delta"])
            direction = "up" if change > 0 else "down" if change < 0 else "flat"
            coverage = "gap" if row["missing"] else "full"
            signals.append(direction + "/" + coverage if row["n"] else "empty")
    if not signals:
        return "signals" not in result
    return result.get("signals") == signals


def supported_numbers(finding, method, expected, columns=()):
    """Reject new figures in prose. The full table, units and row associations
    are checked in the structured result. Meaning remains subject to owner review."""
    import re
    import unicodedata

    tables = table_evidence(method, expected)
    if not tables:
        return True
    permitted = set()
    for t in tables:
        permitted.update((str(t["corrections"]), str(t["duplicates"])))
        for row in t["rows"]:
            permitted.update(str(row[k]) for k in ("n", "missing", "delta"))
    # A supplied header like cohort_c194ea is a label, not two new measurements.
    # Only exempt an exact, whole, non-numeric identifier from the approved schema.
    # In particular, keep checking figures attached to unknown labels or units.
    labels = {key for key in columns if re.fullmatch(r"[a-zA-Z][a-zA-Z_0-9]*", key)}
    text = re.sub(
        r"[a-zA-Z_0-9]+",
        lambda m: " " if m[0] in labels else m[0],
        unicodedata.normalize("NFKC", finding),
    )
    # The summary discusses method and limitations. Only the structured,
    # row-checked statements may attribute an observation to a particular group.
    for t in tables:
        for row in t["rows"]:
            group = unicodedata.normalize("NFKC", row["group"]).strip()
            if not group:
                return False
            name = re.escape(group)
            if group.isascii() and not group.isdecimal():
                pattern = rf"(?<![A-Za-z_0-9]){name}(?![A-Za-z_0-9])"
            else:
                pattern = rf"(?:{name}\s*组|组\s*{name})"
            if re.search(pattern, text, re.IGNORECASE):
                return False
    if re.search(r"(?:第\s*[一二三四五六七八九十0-9]+|甲|乙|丙|丁)\s*组", text):
        return False
    figures = re.findall(r"[+-]?\d+(?:[.]\d+)?", text)
    return all(n in permitted for n in figures)


def verify(raw, *, method, policy, source, inbox, receipt, case=None):
    """Verify fields against frozen material. Unsupported judgments remain manual."""
    from .core import digest

    try:
        result = unpack(raw.decode("utf-8"))
        if (
            set(result) - {"signals"} != {"receipt", "method", "revision", "evidence", "value", "finding"}
            or not receipt
            or receipt != result["receipt"]
            or method != result["method"]
            or type(result["revision"]) is not int
            or result["revision"] != REVISION
            or not isinstance(result["finding"], str)
            or not result["finding"].strip()
        ):
            return False
        if method == "compare":
            expected = difference(source, policy["columns"])
            anchor = expected["rows"][0]["delta"]
        elif method == "study":
            expected = study(source, policy["study"])
            anchor = expected["rows"][0]["estimate"]
        elif method == "synthesis":
            if not inbox:
                return False
            expected = {"references": inbox}
            anchor = inbox[0]["value"]
        elif method in ("memo", "extract"):
            expected = {
                "excerpt": source[:600],
                "count": len(source),
                "source": sha256(source.encode()).hexdigest(),
            }
            anchor = str(len(source))
        elif method in ("patch", "inspect"):
            from .engineering import verify_case

            return "signals" not in result and verify_case(
                method, source, inbox, result, case, policy["engineering"]
            )
        else:
            return False
        if not check_signals(method, expected, result):
            return False
        if not supported_numbers(result["finding"], method, expected, policy.get("columns", ())):
            return False
        if result["value"] != anchor or digest(result["evidence"]) != digest(expected):
            return False
        return None if method == "memo" else True
    except (
        ArithmeticError,
        ValueError,
        KeyError,
        StopIteration,
        IndexError,
        TypeError,
        csv.Error,
        UnicodeError,
        RecursionError,
    ):
        return False


def checks(tx, request, run):
    from . import knowledge, teamwork

    context = teamwork.inputs(tx, run, review=True)
    method = context["method"]
    outputs = run["data"]["result_refs"]
    value = False
    if len(outputs) == 1:
        raw = knowledge.raw_bytes(tx, outputs[0])
        value = verify(
            raw,
            method=method,
            policy=context["policy"],
            source=context["source"],
            inbox=context["inbox"],
            receipt=run["meta"].get("tool_receipt"),
            case=tx.settings.engineering,
        )
    return {
        c["key"]: value if c["text"].strip() == METHODS[method] else None
        for c in request["required_checks"]
    }
