"""Publish only checked cells. Free-form research commentary stays in the raw artifact."""

import re
from decimal import Decimal

_METRICS = {"count": "样本数", "mean": "均值", "min": "最小值", "max": "最大值", "sum": "合计"}

# Optional literal code=label entries in the approved dictionary. Retain the code
# even for a fully specified label. Never complete partial mappings from prose.
_LABEL = re.compile(
    r"(?<!\w)([A-Za-z][A-Za-z0-9_]{0,23})\s*[=＝]\s*([^=＝、,，。;；\s]{1,24})(?=\s*(?:[、,，。;；]|$))"
)
_PAIR = re.compile(
    r"(?<![a-zA-Z_0-9])([a-zA-Z][a-zA-Z_0-9]{0,23})\s*−\s*([a-zA-Z][a-zA-Z_0-9]{0,23})(?![a-zA-Z_0-9])"
)


def labels(dictionary, codes):
    """Resolve direct mappings or one unambiguous, fully declared two-factor grid."""
    entries = {}
    for key, label in _LABEL.findall(dictionary):
        if key in entries:
            return {}, {}
        entries[key] = label
    direct = {code: entries[code] for code in codes if code in entries}
    if direct:
        return direct, {}
    parts = {}
    for code in codes:
        splits = [
            (code[:i], code[i:])
            for i in range(1, len(code))
            if code[:i] in entries and code[i:] in entries
        ]
        if len(splits) != 1:
            return {}, {}
        parts[code] = splits[0]
    first = {a for a, _ in parts.values()}
    second = {b for _, b in parts.values()}
    if first & second or min(len(first), len(second)) < 2 or len(first) * len(second) != len(codes):
        return {}, {}
    names = {k: entries[a] + " / " + entries[b] for k, (a, b) in parts.items()}
    factors = {a: [b for b in entries if b in second] for a in entries if a in first}
    return names, factors


def _studies(method, evidence):
    if method == "study":
        yield evidence
    if method == "synthesis":
        for ref in evidence["references"]:
            if ref.get("selection", {}).get("selected", True):
                yield from _studies(ref["method"], ref["data"])


def render(method, evidence, objective):
    """Local read model, after verification. No model input or receipt is changed."""
    tables = {}
    for table in _studies(method, evidence):
        prior = tables.setdefault(table["citation"], table)
        if prior["rows"] != table["rows"] or prior["comparison"] != table["comparison"]:
            raise ValueError("one citation with conflicting rows")
    if not tables:
        return None
    headings = []
    lines = []
    for table in tables.values():
        rows = {row["group"]: row for row in table["rows"]}
        refs = {row["group"]: row for row in table["comparison"]}
        if (
            not rows
            or rows.keys() != refs.keys()
            or len(rows) != len(table["rows"])
            or len(refs) != len(table["comparison"])
        ):
            raise ValueError("unmatched study evidence")
        passed = sum(ref["reproduced"] for ref in refs.values())
        headings.append(
            f"{table['locator']} · {_METRICS[table['metric']]} · 绝对容差 {table['tolerance']} · "
            f"{passed}/{len(rows)} 项相符，{len(rows) - passed} 项超出容差"
        )
        names, factors = labels(table["dictionary"], rows)
        # Group paired measurements in the dictionary's order.
        order = [a + b for b in next(iter(factors.values()), []) for a in factors] or rows
        for code in order:
            row = rows[code]
            ref = refs[code]
            label = f"（{names[code]}）" if code in names else ""
            status = "相符" if ref["reproduced"] else "超出容差"
            lines.append(
                f"{code}{label} · 样本 {row['n']} · 原文 {ref['reference']} · "
                f"复算 {row['estimate']} · 差额 {ref['delta']} · {status}"
            )
        # A signed task may request a literal contrast using the mathematical
        # minus sign. Differences are derived from estimates, never counted
        # as additional matches against the article.
        pairs = set(_PAIR.findall(objective))
        if len(pairs) == 1:
            a, b = next(iter(pairs))
            if a != b and a in factors and b in factors:
                for suffix in factors[a]:
                    x, y = a + suffix, b + suffix
                    delta = Decimal(rows[x]["estimate"]) - Decimal(rows[y]["estimate"])
                    lines.append(f"另算 · {x} − {y} = {delta:f}（两项复算值之差）")
    note = "原文按所附摘录。指标以数据字典为准，解释和差异原因需另行复核。"
    return "\n".join(headings + [note]), lines, tuple(sorted(tables))
