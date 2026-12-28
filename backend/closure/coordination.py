"""Permission-scoped member discovery and typed subscriptions on the existing inbox.

Only internally published, versioned requests may supply a work input.
Ordinary messages stay ordinary even if their body looks like a command.
"""

from . import goals, knowledge
from .core import digest, require, stamp


def discover(tx, task):
    from .teamwork import scope

    app = scope(tx, task)
    team = tx.get("teams", app["data"]["team_id"])
    people = {m["agent_id"]: m["role"] for m in team["data"]["members"] if not m["left_at"]}
    own = task["meta"]["assignment"]["agent_id"]
    bound = {
        own,
        *[tx.get("tasks", i)["meta"]["assignment"]["agent_id"] for i in task["meta"]["handoff_ids"]],
    }
    for i in app["meta"]["mapping"].values():
        t = tx.get("tasks", i)
        if task["id"] in t["meta"]["handoff_ids"]:
            bound.add(t["meta"]["assignment"]["agent_id"])
    return {
        a: role
        for a, role in people.items()
        if a in bound
        and tx.get("participations", tx.get("agents", a)["meta"]["seat_id"])["data"]["state"] == "active"
    }


def _publish(tx, app, sender, recipient, kind, body, refs, *, task_id=None, reply=None):
    channel = app["data"]["team_id"]
    key = digest([channel, sender, recipient, kind, task_id, refs, reply])
    old = next((m for m in tx.all("messages") if m["meta"].get("work_key") == key), None)
    if old:
        return old
    return tx.add(
        "messages",
        dict(
            project_id=app["data"]["project_id"],
            sender_id=sender,
            recipient_id=recipient,
            channel=None if recipient else channel,
            body=body,
            refs=refs,
            reply_to=reply,
            created_at=stamp(tx.now),
        ),
        dict(commit_seq=tx.seq + 1, work_key=key, work_id=app["id"], task_id=task_id, type=kind),
    )


def publish(tx, app, source):
    require(goals.current_proof(tx, source), "SNAPSHOT_STALE")
    author = source["meta"]["assignment"]["agent_id"]
    run = tx.get("runs", source["meta"]["accepted_run_id"])
    [proof] = run["data"]["result_refs"]
    _publish(
        tx, app, author, None, "verified", "已独立核验，可按获批依赖交接。", [proof], task_id=source["id"]
    )
    for tid in app["meta"]["mapping"].values():
        target = tx.get("tasks", tid)
        if source["id"] not in target["meta"]["handoff_ids"]:
            continue
        _publish(
            tx,
            app,
            author,
            target["meta"]["assignment"]["agent_id"],
            "request",
            "请核对该版本，并按已批准的任务提交引用。",
            [proof],
            task_id=tid,
        )


def subscription(tx, run):
    task = tx.get("tasks", run["data"]["task_id"])
    people = discover(tx, task)
    links = set(task["meta"]["handoff_ids"])
    app = tx.get("applications", task["meta"]["work_id"])
    team = tx.get("teams", app["data"]["team_id"])
    return dict(
        work_id=app["id"],
        channel=team["id"],
        epoch=team["version"],
        members=sorted(people),
        agent_id=run["data"]["agent_id"],
        task_id=task["id"],
        sources=sorted(links),
        fence=run["data"]["fence"],
        token_epoch=run["meta"]["token_epoch"],
    )


def visible(sub, message):
    d, m = message["data"], message["meta"]
    if m.get("work_id") != sub["work_id"] or d["sender_id"] not in sub["members"]:
        return False
    if m.get("type") == "verified":
        return d["channel"] == sub["channel"] and m["task_id"] in sub["sources"]
    return d["recipient_id"] == sub["agent_id"] and m["task_id"] == sub["task_id"]


def request(tx, run, source, proof):
    from .views import inbox

    sender = source["meta"]["assignment"]["agent_id"]
    # Use the same discovery, subscription and version filter as Worker pagination.
    selected = [
        m
        for m in inbox(tx, run)
        if m["data"]["sender_id"] == sender
        and m["data"]["recipient_id"] == run["data"]["agent_id"]
        and tx.get("messages", m["id"])["meta"].get("type") == "request"
        and [knowledge.key(v) for v in m["data"]["refs"]] == [knowledge.key(proof)]
    ]
    require(len(selected) == 1, "SCOPE_DENIED", "缺少指定发件人的当前交接版本。")
    return selected[0]


def reply(tx, app, event, proof):
    request = tx.get("messages", event["id"])
    require(
        request["meta"].get("type") == "request"
        and request["meta"]["work_id"] == app["id"]
        and request["data"]["recipient_id"] == event["receiver"]
        and request["data"]["sender_id"] == event["sender"],
        "SCOPE_DENIED",
    )
    return _publish(
        tx,
        app,
        event["receiver"],
        event["sender"],
        "response",
        "已核对交接版本，候选成果已提交独立复核。",
        [proof],
        task_id=event["source_id"],
        reply=event["id"],
    )


def merge(tx, task, projections):
    """Every required dependency must pass. Select only comparable candidates.

    Score no prose and invent no quality confidence. Cost ceilings, then
    measured elapsed time and the approved task key break ties after PASS.
    """
    if len(projections) < 2:
        return projections
    attempts = []
    for tid, output in zip(task["meta"]["handoff_ids"], projections, strict=True):
        source = tx.get("tasks", tid)
        require(goals.current_proof(tx, source), "SNAPSHOT_STALE")
        plan = source["meta"]["assignment"]["plan"]
        run = tx.get("runs", source["meta"]["accepted_run_id"])
        review = tx.get("reviews", source["meta"]["review_id"])["data"]["request"]
        checks = tuple(sorted(c["text"] for c in review["required_checks"]))
        terms = (checks, plan["method"], source["meta"]["input_hash"])
        charges = sum(tx.get("turns", i)["data"]["ceiling_micro_usd"] for i in run["meta"]["turn_ids"])
        rank = (charges, run["meta"]["service_ms"], plan["key"])
        attempts.append((terms, rank, output))
    if len({a[0] for a in attempts}) > 1:
        return projections
    ranked = sorted(attempts, key=lambda record: record[1])
    winner = ranked[0][1]
    return [
        payload
        | {
            "selection": dict(
                key=rank[2],
                selected=rank == winner,
                reason="通过核验后按占额、耗时、编号择优"
                if rank == winner
                else "占额较高"
                if rank[0] != winner[0]
                else "耗时较长"
                if rank[1] != winner[1]
                else "同分按编号排序",
            )
        }
        for _, rank, payload in ranked
    ]
