"""CLOSURE local service and controller."""

import argparse
import getpass
import json
import sys
from pathlib import Path

import httpx

from .client import Client, private_write
from .service import home, origin


def parse():
    parser = argparse.ArgumentParser(prog="closure")
    commands = parser.add_subparsers(dest="cmd", required=True)

    def add(name, *args):
        p = commands.add_parser(name)
        for item in args:
            p.add_argument(item)
        return p

    add("serve").add_argument("--auto", action="store_true")
    for action in (
        "issue",
        "pair",
        "pause",
        "resume",
        "status",
        "approvals",
        "receiver",
        "setup",
        "demo",
    ):
        add(action)
    add("reconcile").add_argument("list", choices=["list"])
    add("tick").add_argument("--until-idle", action="store_true")
    add("attach", "worker").add_argument("--gateway", action="store_true")
    add("export", "destination").add_argument("projects", nargs="+")
    commands.choices["export"].add_argument("--mode", choices=["simulated", "live"], default="simulated")
    add("m2-status")
    add("m3-status")
    add("brief")
    add("outbox-retry", "event")
    for action in ("policy", "replay"):
        add(action).add_argument("version", choices=["v1", "v2"])
    add("probe", "runtime")
    add("mcp-read").add_argument("edition", choices=["v1", "v2"])
    add("backup", "destination")
    add("inspect", "kind").add_argument("id", nargs="?")
    add("artifact").add_argument("op", choices=["import"])
    a = commands.choices["artifact"]
    a.add_argument("project")
    a.add_argument("source", type=Path)
    a.add_argument("--mime", default="text/csv")
    add("knowledge").add_argument("op", choices=["propose"])
    a = commands.choices["knowledge"]
    a.add_argument("project")
    a.add_argument("source", type=Path)
    a.add_argument("artifact")
    a.add_argument("--item")
    add("graph").add_argument("op", choices=["preview", "commit"])
    commands.choices["graph"].add_argument("document", type=Path)
    add("submit", "document").add_argument("--preview", action="store_true")
    add("evidence", "review", "kind", "id", "version")
    add("content", "id")
    return parser.parse_args()


def main(args):
    cmd = args.cmd
    if cmd == "serve":
        from .service import serve

        return serve(args.auto)
    from .local import control

    if cmd == "issue":
        print(control("issue"))
        return
    client = Client(origin())
    cookie = home() / "cli.session"
    try:
        if cmd == "pair":
            material = (
                getpass.getpass("Pairing token: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
            )
            private_write(cookie, client.pair(material))
            return client.status()
        session = cookie.read_text()
        client.restore(session)

        def request(action, **params):
            return control(action, session=session, **params)

        if cmd == "attach":
            return request(cmd, worker=args.worker, gateway=args.gateway)
        if cmd == "probe":
            return request(cmd, runtime=args.runtime)
        if cmd == "mcp-read":
            return request(cmd, edition=args.edition)
        if cmd in ("policy", "replay"):
            return request(cmd, version=args.version)
        if cmd == "outbox-retry":
            return request(cmd, event=args.event)
        if cmd in ("receiver", "m2-status", "brief", "m3-status"):
            return request(cmd)
        if cmd == "tick":
            return request(cmd, until_idle=args.until_idle)
        if cmd == "backup":
            return request(cmd, destination=str(Path(args.destination).absolute()))
        if cmd == "export":
            page = client.get(
                "snapshot", **({"project_id": args.projects[0]} if len(args.projects) == 1 else {})
            )
            return request(
                cmd,
                projects=args.projects,
                mode=args.mode,
                destination=str(Path(args.destination).absolute()),
                view_id=page["view_id"],
                cursor=page["as_of_cursor"],
            )
        if cmd == "status":
            return client.status()
        if cmd in ("pause", "resume"):
            return client.control(cmd == "pause")
        if cmd == "inspect":
            return (
                client.get(f"resources/{args.kind}/{args.id}") if args.id else client.resources(args.kind)
            )
        if cmd == "approvals":
            return client.resources("approvals")
        if cmd == "reconcile":
            return {k: client.resources(k) for k in ("effects", "reconciliations")}
        if cmd == "artifact":
            return client.upload(args.project, args.source, args.mime)
        if cmd == "knowledge":
            return client.propose(args.project, args.source, args.artifact, args.item)
        if cmd == "content":
            return client.get(f"artifact/{args.id}/content")
        if cmd == "evidence":
            return client.get(
                f"reviews/{args.review}/evidence/{args.id}", kind=args.kind, version=args.version
            )
        if cmd in ("graph", "submit"):
            body = json.loads(Path(args.document).read_text())
            if cmd == "graph" and body.get("type") != "graph.revise":
                raise ValueError("Expected graph.revise")
            preview = args.op == "preview" if cmd == "graph" else args.preview
            return client.post("preview" if preview else "commands", body)
        if cmd == "setup":
            return client.provision(replay=True)
        if cmd == "demo":
            from .contract import ROOT

            ids = client.provision()
            request("attach", worker=ids["worker"], gateway=False)
            source = ROOT / "examples/m1-reproduction/v1.csv"
            artifact = client.upload(ids["project"], source)
            item = client.propose(ids["project"], source, artifact["id"])["resource"]["id"]
            request("tick", until_idle=False)
            graph = client.graph(ids, item)
            client.post("preview", graph)
            client.post("commands", graph)
            request("tick", until_idle=True)
            return dict(
                mission=client.get("resources/missions/" + ids["mission"]),
                budget=client.get("resources/budgets/" + ids["author_budget"]),
            )
    finally:
        client.close()


if __name__ == "__main__":
    try:
        result = main(parse())
        if isinstance(result, bytes):
            sys.stdout.buffer.write(result)
        elif result is not None:
            print(json.dumps(result, ensure_ascii=False))
    except httpx.HTTPStatusError as e:
        print(e.response.text[:1500], file=sys.stderr)
        sys.exit(1)
    except (ValueError, OSError, httpx.HTTPError) as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
