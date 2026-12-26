from types import SimpleNamespace

from closure.presets import provision, register, revise, task

__all__ = ["task", "worker", "world"]


def worker(kernel, project, runtime, gateway=False):
    i = register(kernel.command, project, runtime, kernel.settings.clock())
    token = kernel.bootstrap(i, gateway)
    return i, kernel.authenticate(token), token


class World(SimpleNamespace):
    def graph(self, tasks, edges=(), mappings=None):
        pr = self.kernel.row("projects", self.project)
        m = self.kernel.row("missions", self.mission)
        body = revise(pr, m["data"]["criteria_version"], tasks, edges, mappings)
        return self.kernel.command("graph.revise", body, pr["version"])["id_map"]

    def claim(self):
        from closure import execution

        receipt = self.kernel.atomic(
            lambda tx: execution.claim(tx, {"runtime_ids": [self.runtime]}), self.w
        )["lease"]
        assert receipt is not None
        pair = self.kernel.atomic(
            lambda tx: execution.exchange(tx, {"claim_id": receipt["claim_id"]}), self.w
        )
        actor = self.kernel.authenticate(pair["run_token"])
        lease = self.kernel.atomic(
            lambda tx: execution.lease(tx, tx.get("runs", receipt["run_id"])), actor
        )
        return lease, actor

    def schedule(self):
        from closure import decision

        return self.kernel.atomic(lambda tx: decision.schedule(tx, self.project))


def world(kernel, limit=1000):
    w = World(kernel=kernel, **provision(kernel.command, kernel.settings.clock(), limit, True))
    w.worker, w.w, w.worker_token = worker(kernel, w.project, w.runtime)
    return w
