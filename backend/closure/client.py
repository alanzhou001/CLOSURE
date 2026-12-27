"""Unprivileged HTTP clients. No DB connection or file-store access."""

import base64
import os
from datetime import UTC, datetime

import httpx

from . import presets
from .contract import M4_COOKIE, M4_SESSION_PREFIX, OWNER_COOKIE, VERSION
from .core import uid


def private_write(path, text):
    tmp = path.with_name("." + uid())
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        f.write(text)
    tmp.replace(path)


class Client:
    def __init__(self, origin, token=None):
        headers = {"X-Closure-Contract": VERSION}
        if token:
            headers.update(Authorization="Bearer " + token)
        else:
            headers.update(Origin=origin)
        self.http = httpx.Client(
            base_url=origin + "/api/v1/", headers=headers, timeout=20, trust_env=False
        )

    def close(self):
        self.http.close()

    def request(self, method, path, **kwargs):
        res = self.http.request(method, path, **kwargs)
        res.raise_for_status()
        if res.status_code == 204:
            return
        if res.headers["Content-Type"].startswith("application/octet-stream"):
            return res.content
        return res.json()

    def get(self, path, **params):
        return self.request("GET", path, params=params)

    def post(self, path, body, key=None):
        return self.request("POST", path, json=body, headers={"Idempotency-Key": key or uid()})

    def command(self, name, p, expected=None, key=None, preview=False):
        return self.post(
            "preview" if preview else "commands",
            dict(type=name, payload=p, expected_version=expected),
            key,
        )

    def pair(self, material):
        self.http.cookies.clear()
        self.post("session/pair", dict(pairing_token=material))
        session = self.http.cookies.get(M4_COOKIE) or self.http.cookies[OWNER_COOKIE]
        self.csrf()
        return session

    def csrf(self):
        self.http.headers["X-CSRF-Token"] = self.get("session/csrf")["csrf_token"]

    def restore(self, session):
        cookie = M4_COOKIE if session.startswith(M4_SESSION_PREFIX) else OWNER_COOKIE
        self.http.cookies.clear()
        self.http.cookies.set(cookie, session, path="/api/v1")
        self.csrf()

    def resources(self, kind, **q):
        out = []
        while True:
            page = self.get("resources/" + kind, limit=200, **q)
            out.extend(page["items"])
            if not page["next_cursor"]:
                return out
            q["cursor"] = page["next_cursor"]

    def status(self):
        q = {"limit": 200}
        while True:
            page = self.get("snapshot", **q)
            for r in page["resources"]:
                if r["kind"] == "system":
                    return dict(r, cursor=page["as_of_cursor"])
            if not page["next_cursor"]:
                raise ValueError("missing system state")
            q.update(view_id=page["view_id"], cursor=page["next_cursor"])

    def control(self, paused):
        return self.command(
            "system.pause", dict(paused=paused, reason="Owner CLI"), self.status()["version"]
        )

    def upload(self, project, source, mime="text/csv"):
        return self.post(
            "artifact/import",
            dict(
                project_id=project,
                source=source.name,
                mime=mime,
                data_base64=base64.b64encode(source.read_bytes()).decode(),
            ),
        )

    def propose(self, project, source, artifact_id, item=None):
        old = self.get("resources/knowledge/" + item) if item else None
        return self.command(
            "knowledge.propose",
            dict(
                project_id=project,
                item_id=item,
                visibility="project",
                base_revision=old["data"]["accepted_revision"] if old else 0,
                body=source.read_bytes().decode(),
                provenance=[dict(kind="artifact", id=artifact_id, version=1)],
            ),
            old and old["version"],
        )

    def provision(self, replay=False):
        def submit(n, p):
            key = uid()
            r = self.command(n, p, key=key)
            if n == "mission.create" and replay and self.command(n, p, key=key) != r:
                raise ValueError("Mission receipt mismatch")
            return r

        now = datetime.now(UTC)
        ids = presets.provision(submit, now)
        ids["worker"] = presets.register(submit, ids["project"], ids["runtime"], now)
        ids["author_budget"] = submit(
            "budget.configure",
            dict(
                account_id=None,
                unit="calls",
                mode="simulated",
                scope=dict(kind="project", id=ids["project"]),
                limit_amount=10,
                parent_id=ids["account"],
            ),
        )["resource"]["id"]
        return ids

    def graph(self, ids, item, old=None):
        project = self.get("resources/projects/" + ids["project"])
        mission = self.get("resources/missions/" + ids["mission"])
        source = self.get("resources/knowledge/" + item)["data"]
        v = next(r for r in source["revision_refs"] if r["id"] == source["head_accepted_id"])
        old = old or {}
        tasks = [
            presets.task(
                k,
                criteria=[criterion],
                required_inputs=[v] if k == "A" else [],
                assigned_agent_id=ids["agent"],
                supersedes_id=old.get(k),
                new_input_confirmed=bool(old),
            )
            for k, criterion in [("A", "计算正确"), ("B", "报告可追溯")]
        ]
        graph = presets.revise(
            project,
            mission["data"]["criteria_version"],
            tasks,
            [("A", "B")],
            {"calculation": ["A"], "traceability": ["B"]},
            remove_task_ids=list(old.values()),
            remove_edges=[{"from": {"task_id": old["A"]}, "to": {"task_id": old["B"]}}] if old else [],
        )
        return dict(type="graph.revise", expected_version=project["version"], payload=graph)
