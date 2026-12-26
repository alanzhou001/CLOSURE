"""Static checks for the v1.1.1 plan, acceptance tables and T15 fixtures."""
from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path


# Phase and numbering contracts. Edges and test ownership are read from both
# the Markdown tables and the machine-readable plan, not inferred from order.
PHASE_END = {"M0": "M0-02", "M1": "M1-10b", "M2": "M2-04",
             "M3": "M3-03", "R": "R-01"}
PHASES = tuple(PHASE_END)
ORIGINAL_COUNTS = (2, 10, 4, 3, 1)
SPLIT = {"M1-02", "M1-06", "M1-08", "M1-09", "M1-10", "M2-03", "M3-02"}
TEST_PHASE = {f"T{i:02d}": phase
              for phase, n in zip(PHASES, ((1, 1), (2, 15), (16, 19), (20, 22), (23, 23)))
              for i in range(n[0], n[1] + 1)}
FEATURE_PHASE = {f"F{i:02d}": phase for i, phase in
                 enumerate(["M1"] * 8 + ["M2", "M3", "R"], 1)}
JOINT_AT = {"review_input_race": "M1-10a", "ttl_unresolved": "M1-08b",
            "old_run_write": "M1-10b"}


# Independent minima prevent a synchronized edit of JSON and Markdown from
# silently moving a gate before its implementation or discarding a branch.
SIGN_OFF = {
    "M0-02": ("T01",), "M1-01": ("T02",), "M1-06a": ("T09",),
    "M1-08a": ("T06", "T07"), "M1-02b": ("T04",), "M1-06b": ("T10",),
    "M1-07": ("T05", "T11"), "M1-08b": ("T08", "T12", "T13"),
    "M1-09b": ("T14",), "M1-10b": ("T03", "T15"),
    "M2-01": ("T16",), "M2-02": ("T17",), "M2-03b": ("T18",),
    "M2-04": ("T19",), "M3-01": ("T20",), "M3-02b": ("T21",),
    "M3-03": ("T22",), "R-01": ("T23",),
}
IMPLEMENTATION_PATHS = (
    "M1-01 M1-02a M1-03 M1-04 M1-05 M1-06a M1-08a M1-10a",
    "M1-09a M1-10a M1-02b M1-07 M1-08b M1-09b M1-10b",
    "M1-10a M1-06b M1-08b",
    "M2-03a M2-01 M2-03b M2-04",
    "M2-03a M2-02 M2-03b",
    "M3-01 M3-02a M3-02b M3-03",
)
MIN_NEEDS = {
    "T01": "M0-01 M0-02", "T02": "M1-01",
    "T03": "M1-01 M1-03 M1-06a M1-06b M1-07 M1-09b M1-10b",
    "T04": "M1-02a M1-02b M1-06a", "T05": "M1-02b M1-05 M1-06a M1-07",
    "T06": "M1-03 M1-06a M1-08a", "T07": "M1-04 M1-06a M1-08a",
    "T08": "M1-05 M1-06a M1-06b M1-02b M1-07 M1-08b",
    "T09": "M1-01 M1-06a", "T10": "M1-01 M1-05 M1-06a M1-06b",
    "T11": "M1-05 M1-06a M1-07 M1-08a",
    "T12": "M1-08a M1-07 M1-08b",
    "T13": "M1-06b M1-08a M1-08b", "T14": "M1-09a M1-08b M1-09b",
    "T15": "M1-10a M1-07 M1-06b M1-08b M1-09b M1-10b",
    "T16": "M2-03a M2-01", "T17": "M2-03a M2-02",
    "T18": "M2-03a M2-03b", "T19": "M2-03b M2-04",
    "T20": "M3-01", "T21": "M3-01 M3-02a M3-02b",
    "T22": "M3-03", "T23": "M3-03 R-01",
    "old_run_write": "M1-06a M1-08a M1-02b M1-06b M1-07",
    "ttl_unresolved": "M1-02b M1-06b M1-07",
    "review_input_race": "M1-03 M1-04 M1-08a",
}
JOINT_TESTS = {
    "old_run_write": {"T03", "T09", "T11"},
    "ttl_unresolved": {"T04", "T05", "T10"},
    "review_input_race": {"T06", "T07", "T12", "T15"},
}


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _unique_object(items: list[tuple]) -> dict:
    result = {}
    for key, value in items:
        _require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _load(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    _require(isinstance(obj, dict), f"{path.name}: object required")
    return obj


def _ids(values: list, where: str, *, allow_empty: bool = False) -> set[str]:
    _require(isinstance(values, list) and (bool(values) or allow_empty),
             f"{where}: invalid or empty ID list")
    _require(all(isinstance(v, str) and v.strip() for v in values),
             f"{where}: invalid ID")
    _require(len(set(values)) == len(values), f"{where}: duplicate ID")
    return set(values)


def _rows_by_id(rows: list, expected: set[str], where: str) -> dict:
    _require(isinstance(rows, list), f"{where}: expected array")
    ids = [row["id"] for row in rows]
    _require(_ids(ids, where) == expected, f"{where}: missing or unknown ID")
    return {r["id"]: r for r in rows}


def _table(md: str, heading: str, width: int, where: str) -> dict[str, list[str]]:
    """Read a single handoff table. Empty cells and duplicate IDs are errors."""
    lines = md.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith(f"| {heading} |")]
    _require(len(starts) == 1, f"{where}: expected one table headed {heading}")
    rows = {}
    for offset, line in enumerate(lines[starts[0]:]):
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip()[1:-1].split("|")]
        _require(line.rstrip().endswith("|") and len(cells) == width and all(cells),
                 f"{where}: malformed row {line[:60]}")
        if offset == 0:
            continue
        if offset == 1:
            _require(all(re.fullmatch(r":?-{3,}:?", c) for c in cells),
                     f"{where}: missing table separator")
            continue
        key = cells[0]
        _require(key not in rows, f"{where}: duplicate row {key}")
        rows[key] = cells[1:]
    # A second row hidden after a blank line must not bypass the table check.
    for line in lines[:starts[0]] + lines[starts[0] + len(rows) + 2:]:
        if line.startswith("|") and line.count("|") == width + 1:
            key = line.split("|", 2)[1].strip()
            _require(key not in rows, f"{where}: duplicate row outside main table {key}")
    return rows


def _csv(ids: list[str]) -> str:
    return ",".join(ids) or "—"


def _work(plan: dict, doc05: str) -> dict[str, set[str]]:
    expected = {}
    for phase, count in zip(PHASES, ORIGINAL_COUNTS):
        for i in range(1, count + 1):
            source = f"{phase}-{i:02d}"
            for suffix in (("a", "b") if source in SPLIT else ("",)):
                expected[source + suffix] = source

    work = _rows_by_id(plan["tasks"], set(expected), "tasks")
    table = _table(doc05, "ID", 6, "05")
    _require(list(table) == list(work), "05: work IDs or order disagree with tasks")
    _require(plan["phase_end"] == PHASE_END, "incorrect phase endpoints")
    closure = {}
    signed = {}
    for key, row in work.items():
        phase = key.split("-")[0]
        _require(row["source"] == expected[key] and row["phase"] == phase,
                 f"{key}: wrong source or phase")
        deps = _ids(row["depends_on"], f"{key}.depends_on", allow_empty=True)
        _require(deps <= closure.keys(), f"{key}: non-topological, cyclic or unknown dependency")
        _require(all(PHASES.index(work[d]["phase"]) <= PHASES.index(phase) for d in deps),
                 f"{key}: dependency in later phase")
        closure[key] = {key}.union(*(closure[d] for d in deps))
        pos = PHASES.index(phase)
        if pos:
            _require(PHASE_END[PHASES[pos-1]] in closure[key],
                     f"{key}: bypasses prior phase gate")
        cases = _ids(row["acceptance"], f"{key}.acceptance", allow_empty=True)
        for case in cases:
            _require(case not in signed and TEST_PHASE.get(case) == phase,
                     f"{case}: duplicate assignment, wrong phase or invalid ID")
            signed[case] = key
        text = [row[field] for field in ("responsible_role", "deliverable", "local_acceptance")]
        _require(all(isinstance(s, str) and s.strip() for s in text), f"{key}: empty task details")
        _require(table[key] == [_csv(row["depends_on"]), *text, _csv(row["acceptance"])],
                 f"05: {key} row disagrees with tasks.json")
    for phase, end in PHASE_END.items():
        members = {k for k, row in work.items() if row["phase"] == phase}
        _require(members <= closure[end], f"{end}: phase gate misses {members - closure[end]}")
    for path in IMPLEMENTATION_PATHS:
        nodes = path.split()
        for predecessor, successor in zip(nodes, nodes[1:]):
            _require(predecessor in closure[successor],
                     f"{successor}: missing prerequisite {predecessor}")
    _require(signed == {test: gate for gate, cases in SIGN_OFF.items() for test in cases},
             "test signoff violates implementation milestones")
    gates = plan["test_gate"]
    _require(isinstance(gates, dict) and set(gates) == set(TEST_PHASE),
             "test_gate: test coverage must be T01–T23")
    _require(signed == {t: g["at"] for t, g in gates.items()},
             "test_gate: assignments disagree with task acceptance arrays")
    return closure


def _acceptance(plan: dict, closure: dict, doc01: str, doc06: str) -> None:
    requirements = _table(doc01, "ID", 4, "01 features")
    _require(set(requirements) == set(FEATURE_PHASE), "01: feature coverage incomplete")
    cases = _table(doc06, "ID", 5, "06 tests")
    features = _table(doc06, "需求", 3, "06 features")
    joint = _table(doc06, "检查", 5, "06 joint checks")
    _require(set(cases) == set(TEST_PHASE), "06: test IDs must be T01–T23")
    _require(isinstance(plan["features"], dict) and
             set(features) == set(plan["features"]) == set(FEATURE_PHASE),
             "06: feature IDs must be F01–F11")
    _require(set(joint) == set(JOINT_AT), "06: joint check coverage incomplete")
    checks = _rows_by_id(plan["cross_checks"], set(JOINT_AT), "cross_checks")

    for key, gate in {**plan["test_gate"], **checks}.items():
        at = gate["at"]
        needs = _ids(gate["needs"], f"{key}.needs")
        _require(set(MIN_NEEDS[key].split()) <= needs,
                 f"{key}: required coverage missing")
        _require(at in closure and needs <= closure[at],
                 f"{key}: unavailable prerequisites at {at}")
        _require(isinstance(gate["observe"], str) and gate["observe"].strip(),
                 f"{key}: missing observation")
        if key in cases:
            _require(cases[key][:2] == [at, _csv(gate["needs"])],
                     f"06: {key} signoff or prerequisites disagree")
        else:
            tests = _ids(gate["tests"], f"{key}.tests")
            _require(at == JOINT_AT[key] and JOINT_TESTS[key] <= tests and
                     all(TEST_PHASE.get(t) == "M1" for t in tests),
                     f"{key}: wrong gate or tests")
            _require(joint[key][:3] == [at, _csv(gate["needs"]), _csv(gate["tests"])],
                     f"06: {key} joint mapping disagrees")

    covered = set()
    for key, assigned in plan["features"].items():
        tests = _ids(assigned, key)
        _require(all(TEST_PHASE.get(t) == FEATURE_PHASE[key] for t in tests),
                 f"{key}: wrong test phase or unknown test")
        _require(features[key][-1] == _csv(assigned), f"06: {key} feature mapping disagrees")
        _require(requirements[key][1:] == [FEATURE_PHASE[key], _csv(assigned)],
                 f"01: {key} phase or feature mapping disagrees")
        covered.update(tests)
    _require(covered == set(TEST_PHASE) - {"T01"}, "feature coverage must include T02–T23")


def _fixture(folder: Path, doc06: str) -> None:
    oracle = _load(folder / "oracle.json")
    _require(set(oracle) == {"v1", "v2", "reject"}, "T15: unexpected oracle keys")
    rows = _table(doc06, "版本", 4, "06 T15")
    _require(set(rows) == {"v1", "v2"}, "06: expected v1 and v2 fixtures")
    for version, numbers in (("v1", [2, 4, 6, 8]), ("v2", [2, 4, 6, 12])):
        name = version + ".csv"
        raw = (folder / name).read_bytes()
        text = "x\n" + "".join(f"{value}\n" for value in numbers)
        _require(raw == text.encode("utf-8"), f"T15: unexpected bytes in {name}")
        n, total = len(numbers), sum(numbers)
        mean = total / n
        record = {"n": n, "sum": total, "mean": mean}
        report = f"n={n}, mean={mean:.1f}\n"
        expected = {
            "input": name, "input_sha256": sha256(raw).hexdigest(), "A": record,
            "B": report, "B_sha256": sha256(report.encode("utf-8")).hexdigest(),
        }
        _require(oracle[version] == expected, f"T15: incorrect {version} result or digest")
        _require(rows[version] == ["`" + json.dumps(text) + "`",
                                   f"n={n}，sum={total}，mean={mean:.1f}",
                                   "`" + json.dumps(report) + "`"],
                 f"06: T15 {version} does not match fixture")
    v1, v2 = oracle["v1"], oracle["v2"]
    reject = [
        {"input": "v1.csv", "A": {**v1["A"], "mean": 6.0}, "reason": "数值错误"},
        {"input": "v2.csv", "A": v2["A"], "evidence_input_sha256": v1["input_sha256"],
         "reason": "证据与目标版本不匹配"},
    ]
    _require(oracle["reject"] == reject, "T15: invalid wrong-value or stale-evidence control")


def _demo(doc06: str) -> None:
    """Recompute the expected author balance at each observed T15 checkpoint."""
    steps = _table(doc06, "步骤", 3, "06 T15 sequence")
    _require(list(steps) == [str(i) for i in range(1, 11)], "T15: expected steps 1–10")
    for number, markers in {
        "2": ("v1.csv", "0→1"), "4": ("/worker/receipts/{id}", "1/2"),
        "5": ("PostgreSQL", "暂停", "2/2"),
        "6": ("v2.csv", "new_input_confirmed=true", "1→2"),
        "7": ("mean=6.0", "2/2"), "9": ("work", "dispatch", "resume"),
    }.items():
        _require(all(marker in " ".join(steps[number]) for marker in markers),
                 f"T15: missing required detail at step {number}")
    # Each tuple names the new calls, outstanding reservations and accepted
    # criteria. A pause retains B’s reservation. Changing inputs keeps charges.
    checkpoints = (
        ("v1 图提交", 0, 0, 0),
        ("A 首次评审失败", 1, 0, 0),
        ("A 重试取回执，待评", 1, 0, 0),
        ("A 通过，B 入队", 0, 1, 1),
        ("暂停后重启", 0, 1, 1),
        ("B 通过", 1, 0, 2),
        ("已接受 v2，后继未入队", 0, 0, 0),
        ("A′ 通过", 1, 0, 1),
        ("B′ 通过", 1, 0, 2),
    )
    rows = _table(doc06, "主流程观测点", 5, "06 T15 ledger")
    _require(list(rows) == [item[0] for item in checkpoints], "T15: unexpected checkpoint order")
    spent = 0
    for point, calls, held, passed in checkpoints:
        spent += calls
        expected = [str(spent), str(held), str(10 - spent - held), f"{passed}/2"]
        _require(rows[point] == expected, f"T15: wrong balance or progress at {point}")


def check_plan(root: Path) -> str:
    """Check the handoff only, with no app, subprocess or network activity."""
    try:
        root = Path(root)
        plan = _load(root / "contracts/tasks.json")
        _require(plan.get("version") == "1.1", "expected tasks version 1.1")
        _require(plan.get("package_version") == "1.1.1", "expected package version 1.1.1")
        doc01 = (root / "docs/01-PRD.md").read_text(encoding="utf-8")
        doc05 = (root / "docs/05-Implementation-Plan.md").read_text(encoding="utf-8")
        doc06 = (root / "docs/06-Acceptance.md").read_text(encoding="utf-8")
        closure = _work(plan, doc05)
        _acceptance(plan, closure, doc01, doc06)
        _demo(doc06)
        _fixture(root / "examples/m1-reproduction", doc06)
    except (KeyError, TypeError, OSError, IndexError, AttributeError, ValueError) as exc:
        raise ValueError(f"plan check failed: {exc}") from exc
    return "tasks=27 phases=5 tests=23 features=11 joint=3 T15=2 fixtures + 2 negatives + 10 steps + 9 ledger checkpoints"


if __name__ == "__main__":
    print(check_plan(Path(__file__).resolve().parents[1]))
