"""Stop and start of an app, whoever asks for it: a click (web/api.py) or a schedule rule (schedule.py)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from kube_power.classify import Step, blockers, start_plan, stop_plan
from kube_power.config import OperatorRecipe, Settings
from kube_power.kubeops import KubeOps
from kube_power.metrics import ACTIONS
from kube_power.model import App, AppState
from kube_power.notify import Problem
from kube_power.power import PowerExecutor, about, utc_now
from kube_power.state import StateCache

log = logging.getLogger(__name__)
BUSY = "an action is already running"


class Actions:
    """Plans the actions and runs them in the background of this process (StateCache.running, one per app)."""

    def __init__(
        self,
        cache: StateCache,
        settings: Settings,
        executor: Callable[[KubeOps], PowerExecutor],
        notify: Callable[[Problem], None] = lambda problem: None,
    ):
        self.cache, self.settings, self.executor, self.notify = cache, settings, executor, notify
        self.tasks: set[asyncio.Task] = set()

    async def _job_pods(self, app: App, recipe: OperatorRecipe | None) -> list[dict]:
        """The pods of the recipe's running jobs, read live: the cached pods are up to 30 s old, and a job started
        since must still refuse the stop. Raises when the cluster cannot tell."""
        if recipe is None or not recipe.block_if_pods:
            return []
        ops = self.cache.ops(app.cluster)
        pods: list[dict] = []
        for namespace in recipe.namespaces:
            pods += await asyncio.to_thread(ops.list_pods, namespace, recipe.block_if_pods)
        return pods

    async def plan(self, app: App, action: str) -> tuple[list[Step], list[str]]:
        """The steps of the action and why it is refused now (empty: allowed)."""
        # an app that is not on may always start (it may have become protected or unstoppable since its stop)
        if not app.switchable and (action == "stop" or app.state == AppState.ON):
            return [], [f"{app.name} has no switch ({app.kind.value}: {app.reason})"]
        if (app.cluster, app.name) in self.cache.running:
            return [], [BUSY]
        recipe = self.settings.operators.get(app.name)
        if action != "stop":
            if not self.cache.listed(app.cluster):
                return [], ["the workloads of the cluster are not read yet: their saved values are unknown"]
            return start_plan(app, recipe), []
        try:
            pods = await self._job_pods(app, recipe)
        except Exception as exc:  # noqa: BLE001 - never stop a platform that may be running a job
            log.warning("%s/%s: cannot check the running jobs: %s", app.cluster, app.name, exc, extra=about(app))
            return stop_plan(app, recipe), [f"cannot check the running jobs: {exc}"]
        return stop_plan(app, recipe), blockers(app, pods, recipe)

    def launch(self, app: App, action: str, steps: list[Step], user: str) -> bool:
        """Run a plan in the background. False: another action began since the plan was made."""
        key = (app.cluster, app.name)
        if key in self.cache.running:
            return False
        stopping, freed = action == "stop", None
        if stopping:
            resources = self.cache.resources(app.cluster, app.name)
            freed = (resources.cpu_request, resources.mem_request, resources.mem_used)
        self.cache.running[key] = AppState.STOPPING if stopping else AppState.STARTING
        self.cache.rebuild(app.cluster)
        fields = {**about(app), "action": action, "user": user, "event": "request"}
        log.info("%s %s/%s asked by %s", action, app.cluster, app.name, user, extra=fields)
        task = asyncio.create_task(self._run(app, action, steps, user, freed))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return True

    async def _run(self, app: App, action: str, steps: list[Step], user: str, freed: tuple | None) -> None:
        cache, timeouts, failure = self.cache, self.settings.timeouts, None
        try:
            timeout = timeouts.stop if action == "stop" else timeouts.start
            executor = self.executor(cache.ops(app.cluster))
            result = await executor.run(app, steps, user, timeout, freed)
            ACTIONS.labels(app.cluster, app.name, action, AppState(result).value).inc()
            if result == AppState.ERROR:
                failure = executor.reason
        except Exception as exc:
            log.exception("%s/%s: the action failed", app.cluster, app.name, extra=about(app))
            failure = str(exc) or exc.__class__.__name__
        finally:
            if failure is not None:
                self.notify(Problem("failed", utc_now(), app.cluster, app.name, action, user, failure))
            try:  # the counts as the action left them, not up to 30 seconds later
                await cache.reread_pods(app.cluster)
            except Exception as exc:  # noqa: BLE001 - the refresh loop reads them again
                log.debug("%s/%s: the pods were not read after the action: %s", app.cluster, app.name, exc)
            # the Application as the action left it, so that the end of `running` never shows "interrupted"
            try:
                application = await asyncio.to_thread(cache.ops(app.cluster).get_application, app.name)
                cache.apply(app.cluster, "Application", "MODIFIED", application)
            except Exception as exc:  # noqa: BLE001 - the watch brings it anyway
                log.debug("%s/%s: no fresh Application after the action: %s", app.cluster, app.name, exc)
            cache.running.pop((app.cluster, app.name), None)
            cache.rebuild(app.cluster)
