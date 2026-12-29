"""Purpose-bound retrieval of reviewed evidence. No conversations enter this index."""

from . import decision, goals, knowledge, mandates
from .core import DomainError, digest, parse, ref, require, stamp


def member(tx, project, identity):
    seat = mandates.participant(tx, project, identity)
    require(seat and tx.scope_active(project), "SCOPE_DENIED")
    agent = tx.get("agents", seat["data"]["agent_id"])
    decision._authorized_agent(tx, agent)
    knowledge._access(tx, None, agent["id"], project, [dict(kind="knowledge_version")])
    return seat


def _version(tx, version_id, *, guard=False):
    version = tx.get("knowledge_versions", version_id)
    d = version["data"]
    item = tx.get("knowledge", d["item_id"])["data"]
    pid = item["project_id"]
    require(
        item["visibility"] == "project"
        and d["status"] == "accepted"
        and item["head_accepted_id"] == version_id
        and tx.scope_active(pid),
        "SNAPSHOT_STALE",
    )
    # A provenance link never authorizes a private attachment or its raw text.
    require(
        all(r["kind"] in ("artifact", "knowledge_version") for r in d["provenance"]),
        "SCOPE_DENIED",
        "只可索引已核准的项目证据。",
    )
    for r in d["provenance"]:
        knowledge.binding(tx, pid, r, guard=guard)
        knowledge.raw_bytes(tx, r)
    knowledge.raw_bytes(tx, ref(version))
    return version, pid


def _index(tx, p, expected):
    v, pid = _version(tx, p["version_id"], guard=True)
    tx.check_version(v, expected)
    require(not tx.find("facets", v["id"]), "STALE_VERSION")
    if p["scope"] == "identity":
        member(tx, pid, p["identity_id"])
    else:
        require(p["identity_id"] is None)
    return tx.add(
        "facets",
        dict(**p, project_id=pid, revision=v["data"]["revision"], sha256=v["data"]["sha256"]),
        id=v["id"],
    )


def _within(tx, f, pid, identity):
    if f["scope"] == "identity":
        return f["identity_id"] == identity
    if f["scope"] == "space":
        return tx.ancestors(pid)[0]["id"] == tx.ancestors(f["project_id"])[0]["id"]
    return True


def _grant(tx, p, expected):
    facet = tx.get("facets", p["facet_id"])
    tx.check_version(facet, expected)
    f = facet["data"]
    _, source = _version(tx, f["version_id"], guard=True)
    target = p["project_id"]
    require(source != target and _within(tx, f, target, p["identity_id"]), "SCOPE_DENIED")
    seat = member(tx, target, p["identity_id"])
    expiry = parse(p["expires_at"])
    require(tx.now < expiry, "APPROVAL_STALE")
    tx.guard(lambda: require(tx.now < expiry, "APPROVAL_STALE"))
    require(not _grant_for(tx, facet, p), "STALE_VERSION")
    return tx.add(
        "disclosures", dict(**p, revoked_at=None, source_project_id=source), dict(seat=seat["id"])
    )


def _grant_for(tx, facet, q):
    for row in tx.all("disclosures"):
        d = row["data"]
        if (
            not d["revoked_at"]
            and tx.now < parse(d["expires_at"])
            and d["facet_id"] == facet["id"]
            and all(d[k] == q[k] for k in ("project_id", "identity_id", "purpose"))
            and tx.participating(row["meta"]["seat"])
        ):
            return row
    return None


def _entry(tx, facet, q, *, guard=False):
    f = facet["data"]
    require(_within(tx, f, q["project_id"], q["identity_id"]), "NOT_FOUND")
    share = None
    if f["project_id"] != q["project_id"]:
        share = _grant_for(tx, facet, q)
        require(share, "NOT_FOUND")
        if guard:
            end = parse(share["data"]["expires_at"])
            tx.guard(lambda: require(tx.now < end, "SNAPSHOT_STALE"))
    version, _ = _version(tx, f["version_id"], guard=guard)
    d = version["data"]
    require(d["revision"] == f["revision"] and d["sha256"] == f["sha256"], "SNAPSHOT_STALE")
    text = " · ".join((f["category"], f["context"], "v" + str(f["revision"]))) + "\n" + d["body"]
    hit = dict(
        facet_id=facet["id"],
        version_id=version["id"],
        revision=d["revision"],
        sha256=d["sha256"],
        bytes=len(text.encode()),
        disclosure_id=share and share["id"],
    )
    return hit, text


def freeze(tx, q):
    seat = member(tx, q["project_id"], q["identity_id"])
    hits, omitted = [], []
    used = excluded = 0
    query = q["query"].strip().casefold()
    require(query)
    for facet in sorted(tx.all("facets"), key=lambda r: (r["created_at"], r["id"]), reverse=True):
        try:
            hit, text = _entry(tx, facet, q)
        except DomainError:
            # Never expose even a count or a hash of unauthorized candidates.
            continue
        if query != "*" and query not in text.casefold():
            excluded += 1
            continue
        size = hit["bytes"] + int(bool(hits))
        if len(hits) >= 200 or used + size > q["limit_bytes"]:
            if len(omitted) < 200:
                omitted.append(dict(facet_id=facet["id"], reason="limit" if len(hits) >= 200 else "size"))
            else:
                excluded += 1
            continue
        _entry(tx, facet, q, guard=True)
        hits.append(hit)
        used += size
    data = dict(**q, hits=hits, omitted=omitted, excluded=excluded, used_bytes=used, at=stamp(tx.now))
    return tx.add("retrievals", dict(**data, sha256=digest(data)), dict(seat=seat["id"]))


def read(tx, row, *, guard=False):
    d = row["data"]
    seat = member(tx, d["project_id"], d["identity_id"])
    require(
        seat["id"] == row["meta"]["seat"]
        and d["sha256"] == digest({k: v for k, v in d.items() if k != "sha256"}),
        "SNAPSHOT_STALE",
    )
    texts = []
    for hit in d["hits"]:
        current, text = _entry(tx, tx.get("facets", hit["facet_id"]), d, guard=guard)
        require(hit == current, "SNAPSHOT_STALE")
        texts.append(text)
    text = "\n".join(texts)
    require(len(text.encode()) == d["used_bytes"] <= d["limit_bytes"], "SNAPSHOT_STALE")
    return text


def current(tx, row):
    try:
        read(tx, row)
        return True
    except DomainError:
        return False


def pin(tx, draft):
    """Exactly one explicitly named, terminal non-host step may consume the brief."""
    o = draft["orchestration"]
    if not (key := o.get("retrieval_id")):
        return None
    row = tx.get("retrievals", key)
    d = row["data"]
    targets = [
        t
        for t in draft["tasks"]
        if t["assignee_id"] == d["identity_id"] and t["objective"] == d["purpose"]
    ]
    require(
        draft.get("target", {}).get("project_id") == d["project_id"]
        and len(targets) == 1
        and targets[0]["method"] in ("extract", "compare", "study", "memo", "synthesis")
        and not any(targets[0]["key"] in t["depends_on"] for t in draft["tasks"])
        and d["hits"]
        and d["used_bytes"] <= 2048,
        "SCOPE_DENIED",
        "只允许指定项目、成员与用途一致的末端任务使用不超过 2 KiB 的证据。",
    )
    read(tx, row, guard=True)
    return dict(id=key, sha256=d["sha256"], key=targets[0]["key"])


def attach(tx, task):
    if not (rid := task["meta"].get("retrieval_id")):
        return ""
    row = tx.get("retrievals", rid)
    d = row["data"]
    require(
        task["meta"]["assignment"]["identity_id"] == d["identity_id"]
        and task["data"]["objective"] == d["purpose"]
        and tx.project(task) == d["project_id"]
        and d["sha256"] == task["meta"]["retrieval_digest"],
        "SCOPE_DENIED",
    )
    return read(tx, row, guard=True)


def invalidate(tx, version_id):
    targets = {
        s["data"]["project_id"]
        for s in tx.all("disclosures")
        if s["data"]["facet_id"] == version_id and not s["data"]["revoked_at"]
    }
    for target in sorted(targets):
        goals.refresh(tx, target)


def command(tx, name, p, version):
    if name == "facet.index":
        return _index(tx, p, version)
    if name == "disclosure.grant":
        return _grant(tx, p, version)
    if name == "disclosure.revoke":
        r = tx.get("disclosures", p["disclosure_id"])
        tx.check_version(r, version)
        require(not r["data"]["revoked_at"], "INVALID_TRANSITION")
        tx.touch(r)["data"]["revoked_at"] = stamp(tx.now)
        goals.refresh(tx, r["data"]["project_id"])
        return r
    require(name == "retrieval.freeze")
    return freeze(tx, p)
