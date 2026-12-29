"""Aggregate public synthetic results. No project bodies, credentials or model outputs."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean


def summary(trials, oracle):
    data, offers = trials["dispatch"], trials["portfolio"]
    n = trials["trials"]
    if len(data) != n or len(offers) != n or len({r["hash"] for r in data}) != n:
        raise ValueError("duplicate or missing instance")
    for i, row in enumerate(data):
        if row["seed"] != trials["seed"] + i:
            raise ValueError("seed discontinuity")
        for item in row["policies"].values():
            if not (
                0 <= item["score"] <= row["value"]
                and 0 <= item["cost"] <= item["reserved"]
                and 0 <= item["calls"] <= item["bound"]
            ):
                raise ValueError("budget or reward")
    panels = []
    for group in zip(*offers, strict=True):
        if not all(
            r["budget"] == group[0]["budget"]
            and r["oracle"] == r["reward"] >= r["existing"] >= r["solo"]
            and all(a <= b for a, b in zip(r["used"], r["budget"], strict=True))
            for r in group
        ):
            raise ValueError("missing or mismatched certificate")
        panels.append(
            {
                "budget": group[0]["budget"],
                "matches": len(group),
                "improved": sum(r["reward"] > r["existing"] for r in group),
                "child_selected": sum(any(m == "child" for _, m in r["selected"]) for r in group),
                "expectation": {
                    k: round(mean(r[k] for r in group) / 1e6, 5) for k in ("solo", "existing", "reward")
                },
            }
        )
    proof = oracle["rows"]
    if len(proof) != oracle["n"] or not all(
        r["chosen"] <= r["optimal"] <= r["bound"]
        and (r["reason"] == "rollout" or r["chosen"] == r["optimal"])
        for r in proof
    ):
        raise ValueError("false or missing deadline certificate")
    candidates = [
        (r["seed"], r["group"], r["policies"]["early"]["score"] - r["policies"]["m5"]["score"])
        for r in data
    ]
    return {
        "seed": trials["seed"],
        "n": n,
        "inputs_sha256": sha256("".join(r["hash"] for r in data).encode()).hexdigest(),
        "total_weight": trials["value"],
        "strata": dict(Counter(r["group"] for r in data)),
        "policies": trials["overall"],
        "worst_early_vs_m5": min(candidates, key=lambda r: r[2]),
        "scores_by_stratum": {
            k: {p: s["score"] for p, s in stats.items()} for k, stats in trials["groups"].items()
        },
        "static": panels,
        "point_forecast": {k: v for k, v in oracle.items() if k != "rows"},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", type=Path)
    parser.add_argument("oracle", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            summary(json.loads(args.benchmark.read_text()), json.loads(args.oracle.read_text())),
            indent=2,
            sort_keys=True,
        )
    )
