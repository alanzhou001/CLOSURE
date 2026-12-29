"""A stricter T46/T48 grant. New ledger across all attempts, failures and worktrees."""

from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
import re

from closure import chat_gateway, crew_tools
from closure.core import parse, require
from scripts import m5_guard
from scripts.m5_guard import FLASH, NANO, SOURCES

CAP, LIMIT = 40, 400000
# Issued once per local grant. Clones and branches must share the same counter.
LEDGER = Path.home() / ".local" / "state" / "closure" / "acceptance" / "m6-t46-t48"
EXPECTED = {FLASH: 3, NANO: 7}  # two probes, one conflict, 5 study and 2 host calls


def journal(root, entry=None):
    return m5_guard.journal(root, entry, cap=CAP, limit=LIMIT, reserve=True)


def anonymous(messages):
    if len(messages) != 2 or messages[0] != dict(
        role="system",
        content="Recommend which option gets the shared seat first. Weigh deadlines, "
        "priority weight and remaining work. Return just one option letter. No punctuation.",
    ):
        return False
    doc = crew_tools.unpack(messages[1]["content"])
    until = doc["options"][0]["until"]
    if not (
        re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", until)
        and 0 < (parse(until) - datetime.now(UTC)).total_seconds() <= 3600
    ):
        return False
    groups = [
        dict(weight=6, pending=1, until=until, stages=["patch"], intake=["agent"]),
        dict(weight=2, pending=2, until=until, stages=["study", "synthesis"], intake=["space"]),
    ]
    for rows in (groups, groups[::-1]):
        options = [dict(g, option=k) for g, k in zip(rows, "AB", strict=True)]
        expected = crew_tools.compact(dict(resource="conflict", options=options))
        if messages[1] == dict(role="user", content=expected):
            return True
    return False


def delegation(messages):
    if len(messages) != 2 or messages[0] != dict(
        role="system",
        content="Choose one exact JSON object for the approved step. For a calculation that "
        "benefits from a separate, narrower tool context choose team.spawn. For simple "
        "work that needs no extra context choose team.self. Both use the same quota "
        "and seat, with no parallel speedup. Output the single chosen object only.",
    ):
        return False
    obj = crew_tools.unpack(messages[1]["content"])
    scope = obj["allowed"]["arguments"]["scope"]
    args = dict(child="A", method="study", depth=1, calls=2, limit_micro=10000, scope=scope)
    expected = crew_tools.compact(
        dict(
            allowed=dict(tool="team.spawn", arguments=args),
            alternative=dict(tool="team.self", arguments=args),
        )
    )
    return re.fullmatch("[a-f0-9]{16}", scope) and messages[1] == dict(role="user", content=expected)


class Guard(m5_guard.Guard):
    def __init__(self, root, run, trial, outputs):
        super().__init__(root, run, trial, lambda: defaultdict(list), outputs)
        self.routes = [
            m5_guard.Guard(root, run, trial[name], self.history, lambda key=method: outputs(key))
            for name, method in (("research", "study"), ("engineering", "patch"))
        ]

    def _check(self, messages):
        if messages == chat_gateway.PROBE:
            return "probe"
        if anonymous(messages):
            return "coordination"
        if delegation(messages):
            return "spawn-choice"
        for policy in self.routes:
            label = policy._check(messages)
            if label in (
                "study-tool",
                "study-report",
                "synthesis-tool",
                "synthesis-report",
                "patch",
                "inspect",
            ):
                return label
        return None

    def check(self, payload):
        try:
            super().check(payload)
        except (KeyError, ValueError, IndexError, TypeError):
            require(False, "SCOPE_DENIED")

    def admit(self, entry):
        with self.lock:
            model, purpose = self.allowed.get(entry["request"], (None, None))
            ok = purpose == "probe" or model == (
                FLASH if purpose in ("coordination", "inspect") else NANO
            )
            require(model and ok and SOURCES[model][0] == entry["provider"], "SCOPE_DENIED")
            journal(self.root, dict(entry, trial=self.run, model=model, purpose=purpose))
