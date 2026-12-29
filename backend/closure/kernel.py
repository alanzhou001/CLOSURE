"""Transactional boundary shared by HTTP, the local controller and trusted services."""

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from .contract import M4_SESSION_PREFIX, MATRIX, check, validator
from .core import GLOBAL, OWNER, SYSTEM, Tx, digest, fail, fingerprint, parse, ref, require, stamp, uid
from .store import persist


def utcnow():
    return datetime.now(UTC)


utcnow.db_time = True


@dataclass
class Settings:
    files: Path
    receiver: Path
    clock: object = utcnow
    hooks: dict = field(default_factory=dict)
    permits: dict = field(default_factory=dict)
    transport: object = None
    m4: bool = False
    chat: object = None
    models: object = None
    lease_seconds: int = 90
    global_slots: int = 4
    project_slots: int = 2
    legacy_dispatch: bool = False
    portfolio_quick: bool = False
    portfolio_ms: int = 12
    portfolio_lookahead: int = 8
    work_context_bytes: int = 4 * 8192
    tool_slots: dict = field(
        default_factory=lambda: {
            "table.difference": 2,
            "table.reproduce": 2,
            "sandbox.patch": 1,
            "sandbox.inspect": 1,
        }
    )
    verification_slots: int = 1
    engineering: object = None
    origin: str = "http://127.0.0.1:8640"
    view_seconds: int = 120
    token_seconds: int = 40
    approval_seconds: int = 900


def validate(name, value):
    try:
        return check(name, value)
    except ValidationError:
        error = next(validator(name).iter_errors(value))
        while error.context:
            children = error.context
            if (
                name == "Command"
                and isinstance(value, dict)
                and isinstance(value.get("type"), str)
                and value["type"] in MATRIX
            ):
                index = list(MATRIX).index(value["type"])
                branches = [e for e in children if list(e.schema_path)[0] == index]
                children = branches or children
            error = max(children, key=lambda e: len(e.absolute_path))
        path = "".join("/" + str(k).replace("~", "~0").replace("/", "~1") for k in error.absolute_path)
        fail(
            "INVALID_INPUT",
            "Request does not match " + name,
            issues=[dict(pointer=path, rule=str(error.validator), message="Invalid value")],
        )


def dispatch(tx, name, p, version):
    group = name.split(".")[0]
    if group == "mandate" or name in ("participation.role", "participation.reader"):
        from . import mandates as module
    elif group == "signal":
        from . import followup as module
    elif group in ("facet", "disclosure", "retrieval"):
        from . import facets as module
    elif group == "recipe":
        from . import recipes as module
    elif name == "delivery.decide":
        from . import handback as module
    elif group in ("intake", "proposal"):
        from . import intakes as module
    elif name in ("account.configure", "connection.configure"):
        from . import model_access as module
    elif group in ("conversation", "turn"):
        from . import conversations as module
    elif group == "connection" or name == "identity.route":
        from . import dialogue as module
    elif group in ("identity", "participation") or name == "space.contact":
        from . import identities as module
    elif group == "schedule":
        from . import schedule as module
    elif group in ("graph", "task"):
        from . import goals as module
    elif group == "knowledge":
        from . import knowledge as module
    elif group == "review":
        from . import verification as module
    elif group == "budget":
        from . import budget as module
    elif group in ("approval", "run"):
        from . import effects as module
    else:
        from . import organization as module
    return module.command(tx, name, p, version)


def current(tx):
    a = tx.actor
    if a.get("_hash"):
        r = (
            tx.c.exec_driver_sql("SELECT * FROM tokens WHERE token_hash=%s", (a["_hash"],))
            .mappings()
            .first()
        )
        require(
            r
            and not r["revoked"]
            and r["expires_at"] > tx.now
            and r["actor"]["instance_epoch"] == tx.system["meta"]["instance_epoch"],
            "INVALID_CREDENTIAL",
        )
        tx.guard(lambda: require(r["expires_at"] > tx.now, "INVALID_CREDENTIAL"))
    if a["role"] in ("R", "W"):
        row = tx.get("workers", a["worker_id"])
        require(
            row["data"]["enabled"]
            and parse(row["data"]["expires_at"]) > tx.now
            and row["meta"]["credential_epoch"]
            == a.get("credential_epoch", row["meta"]["credential_epoch"]),
            "INVALID_CREDENTIAL",
        )
        tx.guard(lambda: require(parse(row["data"]["expires_at"]) > tx.now, "INVALID_CREDENTIAL"))
        if a["role"] == "R":
            from . import execution

            execution.validate(tx, tx.get("runs", a["run_id"]))


def authorize(tx, name, p):
    role = tx.actor["role"]
    rule = MATRIX[name]
    require(
        {"O": "ownerSession", "R": "runToken", "V": "internalVerifier"}.get(role) in rule["principals"],
        "SCOPE_DENIED",
    )
    require(
        rule["min_phase"] == "M1"
        or rule["min_phase"] == "M4"
        and tx.settings.m4
        or tx.system["data"]["phase"] == "M3"
        and rule["min_phase"] == "M3",
        "FEATURE_DISABLED",
    )
    if p.get("mode") == "live":
        from .gateway import enabled

        require(
            role == "O" and name in {"capability.configure", "budget.configure"} and enabled(tx),
            "FEATURE_DISABLED",
        )
    if role == "R":
        run = tx.get("runs", tx.actor["run_id"])
        project = tx.project(run)
        require(not tx.system["data"]["paused"], "PAUSED")
        require(run["data"]["segment_kind"] != "dispatch" and name in tx.actions(run), "SCOPE_DENIED")
        if "project_id" in p:
            require(p["project_id"] == project, "SCOPE_DENIED")
        if "team_id" in p:
            require(tx.project(tx.get("teams", p["team_id"])) == project, "SCOPE_DENIED")
        if name == "task.delegate":
            require(p["parent_task_id"] == run["data"]["task_id"], "SCOPE_DENIED")
    if tx.system["data"]["paused"]:
        require(
            (name == "delivery.decide" and p["action"] == "stop")
            or name
            in {
                "system.pause",
                "connection.revoke",
                "account.configure",
                "turn.cancel",
                "intake.cancel",
                "proposal.expire",
                "participation.revoke",
                "disclosure.revoke",
                "worker.revoke",
                "approval.revoke",
                "run.reconcile",
                "budget.reconcile",
            }
            or (name == "recipe.license" and p["permission"] == "revoked")
            or name == "grant.configure"
            and p["action"] == "revoke",
            "PAUSED",
        )


class _Preview(Exception):
    pass


def issue_worker(tx, w, *, gateway):
    """Redeem a verified bootstrap or bind the controller's approved local worker."""
    require(tx.actor["role"] == "K" and not (gateway and w["meta"].get("commission")), "SCOPE_DENIED")
    worker_id = w["id"]
    expires = parse(w["data"]["expires_at"])
    require(
        w["data"]["enabled"] and expires > tx.now and not w["meta"].get("bound"),
        "INVALID_CREDENTIAL",
    )
    w["data"]["trust_class"] = "gateway" if gateway else "business"
    w["meta"]["bound"] = True
    tx.touch(w)
    token = tx.issue(
        "W",
        worker_id,
        expires,
        worker_id=worker_id,
        credential_epoch=w["meta"]["credential_epoch"],
    )
    return dict(worker_token=token, expires_at=stamp(expires))


class Kernel:
    internal = {"role": "K", "id": SYSTEM}
    owner = {"role": "O", "id": OWNER}

    def __init__(self, engine, settings):
        self.engine = engine
        self.settings = settings
        settings.files.mkdir(exist_ok=True, parents=True, mode=0o700)
        from .backup import REVISION

        with self.engine.begin() as c:
            require(
                c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == REVISION,
                "FEATURE_DISABLED",
            )
            c.exec_driver_sql("INSERT INTO control(id) VALUES(1) ON CONFLICT DO NOTHING")
            c.exec_driver_sql("SELECT id FROM control WHERE id=1 FOR UPDATE")
            control = dict(
                paused=False,
                reason=None,
                phase="M1",
                live_effects=False,
                execution_epoch=1,
                global_scope_id=GLOBAL,
            )
            meta = dict(instance_epoch=uid(), policy_version=1, global_epoch=0, auth_epoch=0)
            c.exec_driver_sql(
                "INSERT INTO resources VALUES (%s,%s,1,%s,%s,%s) ON CONFLICT DO NOTHING",
                ("system", SYSTEM, Jsonb(control), Jsonb(meta), stamp()),
            )

    def transaction(self, c, actor):
        seq = c.exec_driver_sql("SELECT seq FROM control WHERE id=1 FOR UPDATE").scalar_one()
        tx = Tx(c, actor, self.settings, seq)
        require(
            not tx.system["meta"].get("readback") and not tx.system["meta"].get("source_retired"),
            "FEATURE_DISABLED",
        )
        current(tx)
        return tx

    def atomic(self, fn, actor=None):
        with self.engine.begin() as c:
            tx = self.transaction(c, actor or self.internal)
            out = fn(tx)
            persist(tx)
            tx.finish()
            return out

    def rows(self, kind):
        with self.engine.connect() as c:
            return [
                dict(r)
                for r in c.exec_driver_sql(
                    "SELECT * FROM resources WHERE kind=%s ORDER BY created_at,id", (kind,)
                ).mappings()
            ]

    def row(self, kind, id):
        with self.engine.connect() as c:
            row = (
                c.exec_driver_sql("SELECT * FROM resources WHERE kind=%s AND id=%s", (kind, id))
                .mappings()
                .first()
            )
            if not row:
                fail("NOT_FOUND")
            return dict(row)

    def events(self, after=0):
        with self.engine.connect() as c:
            if after < c.exec_driver_sql("SELECT floor FROM control WHERE id=1").scalar():
                fail("CURSOR_EXPIRED")
            return list(
                c.exec_driver_sql(
                    "SELECT payload FROM events WHERE seq>%s ORDER BY seq", (after,)
                ).scalars()
            )

    def authenticate(self, token):
        with self.engine.connect() as c:
            token_hash = fingerprint(token)
            row = c.exec_driver_sql(
                "SELECT actor,expires_at FROM tokens WHERE token_hash=%s AND NOT revoked", (token_hash,)
            ).first()
            require(row and row[1] > self.settings.clock(), "INVALID_CREDENTIAL")
            if row[0]["role"] == "O":
                require(token.startswith(M4_SESSION_PREFIX) == self.settings.m4, "INVALID_CREDENTIAL")
            return dict(row[0], _hash=token_hash)

    def pairing(self, worker_id=None, gateway=False):
        def make(tx):
            if worker_id:
                worker = tx.get("workers", worker_id)
                require(
                    worker["data"]["enabled"] and not worker["meta"].get("bound"), "INVALID_CREDENTIAL"
                )
                worker["meta"]["pending_gateway"] = gateway
                tx.private(worker)
            key = "bootstrap" if worker_id else "pairing"
            if worker_id:
                tx.c.exec_driver_sql(
                    "UPDATE tokens SET revoked=true WHERE role='bootstrap' AND actor->>'id'=%s",
                    (worker_id,),
                )
            return tx.issue(key, worker_id or OWNER, tx.now + timedelta(minutes=5))

        return self.atomic(make)

    def pair(self, key, worker_id=None):
        def redeem(tx):
            role = "bootstrap" if worker_id else "pairing"
            data = tx.c.exec_driver_sql(
                "UPDATE tokens SET revoked=true WHERE token_hash=%s AND NOT revoked AND role=%s AND expires_at>%s RETURNING actor",
                (fingerprint(key), role, tx.now),
            ).scalar()
            require(
                data
                and data["id"] == (worker_id or OWNER)
                and data["instance_epoch"] == tx.system["meta"]["instance_epoch"],
                "INVALID_CREDENTIAL",
            )
            if not worker_id:
                return tx.issue(
                    "O",
                    OWNER,
                    tx.now + timedelta(hours=12),
                    session_id=uid(),
                    csrf_seed=secrets.token_urlsafe(28),
                )
            w = tx.get("workers", worker_id)
            return issue_worker(tx, w, gateway=w["meta"].pop("pending_gateway", False))

        return self.atomic(redeem)

    def bootstrap(self, worker_id, gateway=False):
        return self.pair(self.pairing(worker_id, gateway), worker_id)["worker_token"]

    def revoke_session(self, session_id):
        def revoke(tx):
            require(
                bool(
                    tx.c.exec_driver_sql(
                        "UPDATE tokens SET revoked=true WHERE actor->>'session_id'=%s AND NOT revoked RETURNING 1",
                        (session_id,),
                    ).first()
                ),
                "NOT_FOUND",
            )
            tx.c.exec_driver_sql("DELETE FROM views WHERE session_id=%s", (session_id,))
            tx.event("system.changed", tx.system, "Session revoked")

        self.atomic(revoke)

    def command(self, name, p, expected=None, actor=None, key=None, preview=False):
        body = validate("Command", dict(type=name, payload=p, expected_version=expected))
        return self.operation(
            name,
            body,
            lambda tx: dispatch(tx, name, p, expected),
            actor or self.owner,
            key or uid(),
            preview,
            True,
        )

    def operation(self, name, body, fn, actor, key, preview=False, command_result=False):
        principal = actor["role"] + ":" + actor["id"]
        if actor["role"] == "R":
            principal += ":" + actor["run_id"]
        h = digest([name, body, principal])
        try:
            with self.engine.begin() as c:
                sql = c.exec_driver_sql
                tx = self.transaction(c, actor)
                if name in MATRIX:
                    authorize(tx, name, body["payload"])
                prior = (
                    sql(
                        "SELECT * FROM commands WHERE key=%s AND (principal_id=%s OR worker_id=%s)",
                        (key, principal, actor.get("worker_id")),
                    )
                    .mappings()
                    .first()
                )
                if prior and not preview:
                    require(h == prior["request_hash"], "IDEMPOTENCY_CONFLICT")
                    return prior["response"]
                primary = fn(tx)
                if preview:
                    raise _Preview(
                        dict(
                            valid=True,
                            issues=[],
                            affected=[ref(r) for r in tx.changed if (r["kind"], r["id"]) not in tx._new][
                                :200
                            ],
                            requires_approval=False,
                        )
                    )
                persist(tx)
                cmd = uid()
                if command_result:
                    refs = [ref(r) for r in tx.changed] or [ref(primary)]
                    reply = check(
                        "CommandResult",
                        dict(
                            command_id=cmd,
                            resource=ref(primary),
                            version=primary["version"],
                            changed_refs=refs[:200],
                            id_map=tx.id_map,
                            cursor=tx.seq,
                            refresh_required=len(refs) > 200,
                        ),
                    )
                else:
                    reply = primary
                sql(
                    "INSERT INTO commands VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        principal,
                        key,
                        actor.get("worker_id"),
                        actor.get("run_id"),
                        h,
                        cmd,
                        Jsonb(reply),
                        tx.seq,
                    ),
                )
                tx.finish()
                return reply
        except _Preview as exc:
            return check("Preview", exc.args[0])
