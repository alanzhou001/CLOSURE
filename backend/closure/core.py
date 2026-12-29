"""Shared command context. Only the Kernel can create or commit a transaction."""

import hashlib
import secrets
from datetime import UTC, datetime
from uuid import uuid4

import rfc8785
from psycopg.types.json import Jsonb

from .contract import ERRORS, M4_SESSION_PREFIX, SCHEMA

OWNER = "00000000-0000-4000-8000-000000000001"
SYSTEM = "00000000-0000-4000-8000-000000000002"
GLOBAL = "00000000-0000-4000-8000-000000000003"
SINGULAR = {
    k["properties"]["kind"]["const"]: k["properties"]["kind"]["const"].removesuffix("s")
    for k in SCHEMA["$defs"]["Resource"]["oneOf"]
}
SINGULAR.update(
    identities="identity",
    knowledge="knowledge_item",
    agent_specs="spec",
    capabilities="capability",
    graphs="project",
    health="system",
    blackboard="project",
    system="system",
    outbox="outbox",
    _attempts="attempt",
)


def uid():
    return str(uuid4())


def stamp(dt=None):
    return (dt or datetime.now(UTC)).astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def digest(obj):
    return hashlib.sha256(rfc8785.dumps(obj)).hexdigest()


def fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()


def ref(row):
    kind = SINGULAR.get(row["kind"], row["kind"])
    return {"kind": kind, "id": row["id"], "version": row["version"]}


def public(row):
    return {k: row[k] for k in ("id", "version", "kind", "data")}


class DomainError(Exception):
    def __init__(self, code, message="", current_version=None, issues=None):
        self.status = ERRORS[code]
        self.code = code
        self.current_version = current_version
        self.message = message or code
        self.issues = issues or []
        super().__init__(self.message)


def fail(code, message="", current_version=None, issues=None):
    raise DomainError(code, message, current_version, issues)


def require(condition, code="INVALID_INPUT", message=""):
    if not condition:
        fail(code, message)


class Tx:
    def __init__(self, c, actor, settings, seq):
        self.c, self.actor, self.settings, self.seq = c, actor, settings, seq
        self.session_id = actor.get("session_id") or (
            actor.get("claim_id") if actor["role"] == "R" else None
        )
        self.now = self.live_now()
        self.files = settings.files
        self._rows = {}
        self._loaded = set()
        self._dirty = {}
        self._touched = set()
        self._new = set()
        self._guards = []
        self.pending_inputs = {}
        self.publish_input = None
        self._events = []
        self.id_map = {}
        self.trace_id = uid()
        self.system = self.get("system", SYSTEM)

    def live_now(self):
        return (
            self.settings.clock()
            if self.settings.clock and not getattr(self.settings.clock, "db_time", False)
            else self.c.exec_driver_sql("select clock_timestamp()").scalar()
        )

    def guard(self, callback):
        self._guards.append(callback)

    def finish(self):
        self.hook("before_commit")
        # No file for a preview or a failed SQL/command/guard check. Publish one
        # immutable source before the database can expose its reference.
        if self.publish_input:
            self.publish_input()

    def hook(self, name):
        if fn := self.settings.hooks.get(name):
            fn()

    @property
    def changed(self):
        return [
            r
            for k, r in self._dirty.items()
            if k in self._touched and k[0] in SINGULAR and not k[0].startswith("_")
        ]

    def find(self, kind, id):
        key = (kind, id)
        if key not in self._rows and kind not in self._loaded:
            row = (
                self.c.exec_driver_sql("SELECT * FROM resources WHERE kind=%s AND id=%s", (kind, id))
                .mappings()
                .first()
            )
            if row:
                self._rows[key] = dict(row)
        return self._rows.get(key)

    def get(self, kind, id):
        row = self.find(kind, id)
        if not row:
            fail("NOT_FOUND")
        return row

    def all(self, kind):
        if kind not in self._loaded:
            for row in self.c.exec_driver_sql(
                "SELECT * FROM resources WHERE kind=%s ORDER BY created_at,id", (kind,)
            ).mappings():
                self._rows.setdefault((kind, row["id"]), dict(row))
            self._loaded.add(kind)
        return [v for (k, _), v in self._rows.items() if k == kind]

    def add(self, kind, data, meta=None, id=None):
        rid = id or uid()
        key = (kind, rid)
        require(key not in self._rows, "STALE_VERSION")
        row = dict(id=rid, kind=kind, data=data, meta=meta or {}, version=1, created_at=stamp(self.now))
        self._rows[key] = row
        self._new.add(key)
        return self.touch(row)

    def private(self, row):
        self._dirty[row["kind"], row["id"]] = row
        return row

    def touch(self, row):
        key = row["kind"], row["id"]
        if key not in self._touched:
            if key not in self._new:
                row["version"] += 1
            self._touched.add(key)
        return self.private(row)

    def event(self, event_type, subject_row, reason=None, refs=None):
        self._events.append((event_type, subject_row, reason, refs or []))

    def check_version(self, row, expected):
        if expected != row["version"]:
            fail("STALE_VERSION", current_version=row["version"])

    def project(self, row):
        d = row["data"]
        kind = row["kind"]
        if kind == "projects":
            return row["id"]
        if "project_id" in d:
            return d["project_id"]
        if "home_project_id" in d:
            return d["home_project_id"]
        if row["meta"].get("project_id"):
            return row["meta"]["project_id"]
        if d.get("scope", {}).get("kind") == "project":
            return d["scope"]["id"]
        for field, k in [
            ("task_id", "tasks"),
            ("parent_task_id", "tasks"),
            ("item_id", "knowledge"),
            ("agent_id", "agents"),
            ("run_id", "runs"),
            ("intent_id", "effects"),
        ]:
            if kind != k and d.get(field) and (parent := self.find(k, d[field])):
                return self.project(parent)
        return None

    def ancestors(self, project_id):
        p = self.get("projects", project_id)
        m = self.get("missions", p["data"]["mission_id"])
        return [self.get("spaces", m["data"]["space_id"]), m, p]

    def scope_active(self, project_id):
        return all(a["data"]["state"] == "active" for a in self.ancestors(project_id))

    def participating(self, agent_id):
        # M1 principals without a directory entry keep their original permissions.
        actor = self.find("agents", agent_id)
        relation = self.find("participations", actor["meta"].get("seat_id", agent_id) if actor else agent_id)
        return relation is None or relation["data"]["state"] == "active"

    def allowed(self, agent_id, project_id, action, capability_id=None, task_id=None):
        if not agent_id or not project_id or not self.scope_active(project_id):
            return False
        ancestors = {GLOBAL, *(a["id"] for a in self.ancestors(project_id))}
        if task_id:
            ancestors.add(task_id)
        agent = self.find("agents", agent_id)
        if not agent:
            return False
        choices = None
        seen = set()
        while agent:
            aid = agent["id"]
            a = agent["data"]
            if (
                aid in seen
                or not self.participating(aid)
                or a["state"] != "ready"
                or a["home_project_id"] != project_id
                or (a["expires_at"] and parse(a["expires_at"]) <= self.now)
            ):
                return False
            seen.add(aid)
            grants = set()
            for g in self.all("grants"):
                d = g["data"]
                if (
                    d["principal_id"] != aid
                    or d["scope"]["id"] not in ancestors | {aid}
                    or d["revoked_at"]
                ):
                    continue
                if d["expires_at"] and parse(d["expires_at"]) <= self.now:
                    continue
                cap = self.find("capabilities", d["capability_id"])
                if cap and cap["data"]["enabled"] and action in d["actions"]:
                    grants.add(cap["id"])
            choices = grants if choices is None else choices & grants
            if not choices:
                return False
            if not a["parent_id"]:
                break
            agent = self.get("agents", a["parent_id"])
        return capability_id in choices if capability_id else bool(choices)

    def actions(self, run):
        d = run["data"]
        if d["segment_kind"] == "dispatch":
            return []
        project = self.project(self.get("tasks", d["task_id"]))
        names = SCHEMA["$defs"]["RunCredential"]["properties"]["allowed_actions"]["items"]["enum"]
        return [a for a in names if self.allowed(d["agent_id"], project, a, task_id=d["task_id"])]

    def issue(self, role, id, expires_at, **extra):
        token = secrets.token_urlsafe(36)
        if role == "O" and self.settings.m4:
            token = M4_SESSION_PREFIX + token
        actor = dict(role=role, id=id, **extra)
        actor["instance_epoch"] = self.system["meta"]["instance_epoch"]
        self.c.exec_driver_sql(
            "INSERT INTO tokens(token_hash,role,actor,expires_at) VALUES (%s,%s,%s,%s)",
            (fingerprint(token), role, Jsonb(actor), expires_at),
        )
        return token
