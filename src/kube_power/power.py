"""PowerExecutor: runs a stop or start plan step by step against a KubeOps.

Every step can be replayed without side effects: a workload's previous replicas (or suspend) is written
before it is changed and only if not written yet, so a retry after a crash never loses it; restoring sets
the value first and removes the annotation after. Nothing is ever deleted.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from kube_power import annotations as ann
from kube_power.classify import Step
from kube_power.history import Entry, History
from kube_power.kubeops import KubeOps, explain
from kube_power.model import SCALED_KINDS, App, AppState, Workload
from kube_power.resources import requests_annotation

log = logging.getLogger(__name__)
POLL_INTERVAL = 2.0  # seconds between two checks while waiting


def about(app: App) -> dict:
    """The fields of a log line about an app: what the log tools filter and the Logs tab colours."""
    return {"cluster": app.cluster, "app": app.name}


class WaitTimeout(Exception):
    pass


class PauseNotKept(Exception):
    pass


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def selector_of(workload: dict) -> str:
    labels = ((workload.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
    return ",".join(f"{k}={v}" for k, v in sorted(labels.items()))


class PowerExecutor:
    def __init__(
        self,
        ops: KubeOps,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], str] = utc_now,
        history: History | None = None,
    ):
        self.ops, self.clock, self.sleep, self.now, self.history = ops, clock, sleep, now, history
        self.reason = ""  # why the last action failed

    async def run(self, app: App, steps: list[Step], user: str, timeout: int, freed: tuple | None = None) -> AppState:
        """Run the steps; the final state is written on the Application and returned. A failure or a timeout
        leaves the app in ERROR with the reason, the saved values untouched (stop or start again). `freed` (CPU and
        memory requests of the app, memory it uses) is written at stop, so that the app shows what it frees while off."""
        stopping = next((s.value for s in steps if s.action == "annotate_app"), "") == AppState.STOPPING.value
        started, at = self.clock(), self.now()
        result = await self._run(app, steps, user, timeout, freed, stopping)
        await self._record(app, "stop" if stopping else "start", user, result, at, self.clock() - started)
        return result

    async def _run(self, app: App, steps: list[Step], user: str, timeout: int, freed: tuple | None, stopping: bool) -> AppState:
        deadline = self.clock() + timeout
        restored: list[tuple[Workload, int]] = []
        try:
            for step in steps:
                target = f" {step.target.kind} {step.target.namespace}/{step.target.name}" if step.target else ""
                log.debug("%s/%s: %s%s", app.cluster, app.name, step.action, target, extra=about(app))
                if step.action == "wait_healthy":
                    await self._wait_healthy(app, restored, deadline, timeout)
                elif step.action == "wait_gone":
                    await self._wait_gone(app, step.target, deadline, timeout)
                elif step.action == "scale" and not stopping:
                    self._restore_replicas(step.target, int(step.value))
                    restored.append((step.target, int(step.value)))
                elif step.action == "annotate_app":
                    self._annotate_app(app, step, user, freed if stopping else None)
                else:
                    getattr(self, f"_{step.action}")(app, step, user, stopping)
        except Exception as exc:  # noqa: BLE001 - every failure ends in the error state, shown to the user
            message = explain(exc)
            self.reason = message
            self._set_error(app, message)
            return AppState.ERROR
        if stopping:
            self.ops.patch_application(app.name, {"metadata": {"annotations": {ann.STATE: AppState.OFF.value}}})
            return AppState.OFF
        return AppState.ON

    async def _record(self, app: App, action: str, user: str, result: AppState, at: str, duration: float) -> None:
        """One history entry, one Event on the Application and one JSON log line per action. A failure here is
        logged and never fails the action."""
        failed = result == AppState.ERROR
        log.log(
            logging.WARNING if failed else logging.INFO,
            "%s %s/%s by %s: %s after %d s%s",
            action, app.cluster, app.name, user, result.value, round(duration), f": {self.reason}" if failed else "",
            extra={"event": "power", "action": action, "cluster": app.cluster, "app": app.name, "user": user,
                   "result": result.value, "durationS": round(duration, 1)},
        )  # fmt: skip
        reason = (
            {"stop": "Stopped", "start": "Started"}[action]
            if not failed
            else {"stop": "StopFailed", "start": "StartFailed"}[action]
        )
        try:
            application = self.ops.get_application(app.name)
            self.ops.create_event(application, reason, f"{action} by {user} via kube-power: {result.value}")
        except Exception:  # noqa: BLE001
            log.warning("cannot create the Event of %s %s/%s", action, app.cluster, app.name, exc_info=True, extra=about(app))
        if self.history is not None:
            entry = Entry(at, app.cluster, app.name, action, user, result.value, round(duration, 1))
            try:
                await asyncio.to_thread(self.history.add, entry)
            except Exception:  # noqa: BLE001
                log.warning("cannot add %s %s/%s to the history", action, app.cluster, app.name, exc_info=True, extra=about(app))

    # --- Application ------------------------------------------------------------------------------
    def _annotate_app(self, app: App, step: Step, user: str, freed: tuple | None) -> None:
        annotations: dict[str, str | None] = {ann.STATE: str(step.value), ann.BY: user, ann.AT: self.now(), ann.ERROR: None}
        if step.value == AppState.STOPPING.value:
            application = self.ops.get_application(app.name)
            current = (application.get("metadata") or {}).get("annotations") or {}
            # a retry keeps the first values: by then the pods are gone and the paused app may have drifted
            if freed is not None and ann.REQUESTS not in current:
                annotations[ann.REQUESTS] = requests_annotation(*freed)
            if ann.SYNCED not in current:
                sync = ((application.get("status") or {}).get("sync") or {}).get("status")
                annotations[ann.SYNCED] = "true" if sync == "Synced" else "false"
        self.ops.patch_application(app.name, {"metadata": {"annotations": annotations}})

    def _set_error(self, app: App, message: str) -> None:
        annotations = {ann.STATE: AppState.ERROR.value, ann.ERROR: message[:1000]}
        try:
            self.ops.patch_application(app.name, {"metadata": {"annotations": annotations}})
        except Exception:  # noqa: BLE001 - the cluster may be the reason of the failure
            log.exception("cannot write the error of %s/%s", app.cluster, app.name, extra=about(app))

    def _pause_argo(self, app: App, step: Step, user: str, stopping: bool) -> None:
        """Turn auto-sync off, only when it is on: an Application synced by hand, or paused by someone else,
        is left as it is, and start will not turn on what kube-power did not turn off."""
        application = self.ops.get_application(app.name)
        automated = ((application.get("spec") or {}).get("syncPolicy") or {}).get("automated")
        annotations = (application.get("metadata") or {}).get("annotations") or {}
        if automated is None or (automated.get("enabled", True) is False and annotations.get(ann.AUTOSYNC) != "true"):
            return
        self.ops.patch_application(
            app.name,
            {"metadata": {"annotations": {ann.AUTOSYNC: "true"}}, "spec": {"syncPolicy": {"automated": {"enabled": False}}}},
        )
        application = self.ops.get_application(app.name)
        automated = ((application.get("spec") or {}).get("syncPolicy") or {}).get("automated") or {}
        if automated.get("enabled", True) is not False:
            self.ops.patch_application(app.name, {"metadata": {"annotations": {ann.AUTOSYNC: None}}})
            raise PauseNotKept(
                "the pause of auto-sync was not kept, nothing was turned off: kube-power needs Argo CD 3.1 or later, and an "
                "app of apps needs the ignoreDifferences of the documentation"
            )

    def _resume_argo(self, app: App, step: Step, user: str, stopping: bool) -> None:
        application = self.ops.get_application(app.name)
        if ((application.get("metadata") or {}).get("annotations") or {}).get(ann.AUTOSYNC) == "true":
            # with its mark: from here on, a pause is someone else's, even if the start fails
            self.ops.patch_application(
                app.name,
                {"metadata": {"annotations": {ann.AUTOSYNC: None}}, "spec": {"syncPolicy": {"automated": {"enabled": True}}}},
            )

    def _clear_app(self, app: App, step: Step, user: str, stopping: bool) -> None:
        self.ops.patch_application(app.name, {"metadata": {"annotations": ann.cleared(ann.APP_KEYS)}})

    # --- workloads --------------------------------------------------------------------------------
    def _scale(self, app: App, step: Step, user: str, stopping: bool) -> None:
        """Stop: save the live replicas (first time only), then set the new value."""
        w = step.target
        live = self.ops.get_workload(w.kind, w.namespace, w.name)
        annotations = (live.get("metadata") or {}).get("annotations") or {}
        replicas = (live.get("spec") or {}).get("replicas")
        if ann.REPLICAS not in annotations:
            saved = ann.dump_replicas(1 if replicas is None else replicas)
            self.ops.patch_workload(w.kind, w.namespace, w.name, {"metadata": {"annotations": {ann.REPLICAS: saved}}})
        if replicas != step.value:
            self.ops.patch_workload(w.kind, w.namespace, w.name, {"spec": {"replicas": int(step.value)}})

    def _restore_replicas(self, w: Workload, replicas: int) -> None:
        patch = {"spec": {"replicas": replicas}, "metadata": {"annotations": {ann.REPLICAS: None}}}
        self.ops.patch_workload(w.kind, w.namespace, w.name, patch)

    def _suspend(self, app: App, step: Step, user: str, stopping: bool) -> None:
        w = step.target
        if not stopping:
            patch = {"spec": {"suspend": bool(step.value)}, "metadata": {"annotations": {ann.SUSPEND: None}}}
            self.ops.patch_workload(w.kind, w.namespace, w.name, patch)
            return
        live = self.ops.get_workload(w.kind, w.namespace, w.name)
        annotations = (live.get("metadata") or {}).get("annotations") or {}
        suspend = bool((live.get("spec") or {}).get("suspend"))
        if ann.SUSPEND not in annotations:
            self.ops.patch_workload(
                w.kind, w.namespace, w.name, {"metadata": {"annotations": {ann.SUSPEND: ann.dump_suspend(suspend)}}}
            )
        if suspend != step.value:
            self.ops.patch_workload(w.kind, w.namespace, w.name, {"spec": {"suspend": bool(step.value)}})

    # --- waits ------------------------------------------------------------------------------------
    def _pods_left(self, workloads: list[Workload]) -> list[str]:
        names: list[str] = []
        for w in workloads:
            selector = selector_of(self.ops.get_workload(w.kind, w.namespace, w.name))
            if selector:
                names += [p["metadata"]["name"] for p in self.ops.list_pods(w.namespace, selector)]
        return sorted(set(names))

    async def _wait_gone(self, app: App, target: Workload | None, deadline: float, timeout: int) -> None:
        workloads = [target] if target else [w for w in app.workloads if w.kind in SCALED_KINDS]
        while left := self._pods_left(workloads):
            if self.clock() >= deadline:
                raise WaitTimeout(f"pods still running after {timeout}s: {', '.join(left)}")
            await self.sleep(POLL_INTERVAL)

    def _not_ready(self, app: App, restored: list[tuple[Workload, int]]) -> list[str]:
        application = self.ops.get_application(app.name)
        status = application.get("status") or {}
        waiting = []
        sync, health = (status.get("sync") or {}).get("status"), (status.get("health") or {}).get("status")
        # Synced only if it was Synced at stop (ann.SYNCED): an app always OutOfSync only needs to be Healthy
        need_sync = ((application.get("metadata") or {}).get("annotations") or {}).get(ann.SYNCED) != "false"
        if (need_sync and sync != "Synced") or health != "Healthy":
            waiting.append(f"Application {sync or 'Unknown'}/{health or 'Unknown'}")
        for w, replicas in restored:
            live = self.ops.get_workload(w.kind, w.namespace, w.name)
            ready = (live.get("status") or {}).get("readyReplicas") or 0
            if ready < replicas:
                waiting.append(f"{w.kind} {w.name} {ready}/{replicas} ready")
        return waiting

    async def _wait_healthy(self, app: App, restored: list[tuple[Workload, int]], deadline: float, timeout: int) -> None:
        while waiting := self._not_ready(app, restored):
            if self.clock() >= deadline:
                raise WaitTimeout(f"not Synced and Healthy after {timeout}s: {', '.join(waiting)}")
            await self.sleep(POLL_INTERVAL)
