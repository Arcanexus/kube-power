"""Names and values of the power.arcanexus.com/* annotations: the only state kube-power keeps.

On the Application: its state, who changed it and when, the error, whether kube-power paused its auto-sync,
and the requests it frees. On each workload: the replicas (or suspend) it had before the stop.
"""

from __future__ import annotations

from collections.abc import Iterable

from kube_power.model import AppState

PREFIX = "power.arcanexus.com/"
STATE = PREFIX + "state"
BY = PREFIX + "by"
AT = PREFIX + "at"
ERROR = PREFIX + "error"
# "true" when kube-power turned spec.syncPolicy.automated.enabled to false: only then does start turn it back on.
AUTOSYNC = PREFIX + "autosync"
# Requests freed by the stop, JSON {"cpu": cores, "mem": bytes}: an app that is off shows what it frees. Plus
# "used", the memory really used just before, when it was measured (Nodes view).
REQUESTS = PREFIX + "requests"
# "true" when the Application was Synced when it was stopped: only then does start wait for Synced again
# (an app always OutOfSync, because of a webhook or a manual sync, only needs to be Healthy).
SYNCED = PREFIX + "synced"
REPLICAS = PREFIX + "replicas"
SUSPEND = PREFIX + "suspend"
# Label of the Application naming its category in the Cards view.
CATEGORY = PREFIX + "category"

# Every annotation of the Application, removed once an app is back on.
APP_KEYS = (STATE, BY, AT, ERROR, AUTOSYNC, REQUESTS, SYNCED)

_STATES = {"stopping": AppState.STOPPING, "off": AppState.OFF, "starting": AppState.STARTING, "error": AppState.ERROR}


def state_of(app_annotations: dict[str, str] | None) -> AppState:
    """The state written on an Application: ON without annotation, ERROR for a value kube-power never writes."""
    value = (app_annotations or {}).get(STATE)
    if value is None:
        return AppState.ON
    return _STATES.get(value, AppState.ERROR)


def saved_replicas(workload_annotations: dict[str, str]) -> int | None:
    value = workload_annotations.get(REPLICAS)
    return int(value) if value is not None and value.isdigit() else None


def dump_replicas(replicas: int) -> str:
    return str(int(replicas))


def saved_suspend(workload_annotations: dict[str, str]) -> bool | None:
    value = workload_annotations.get(SUSPEND)
    return None if value not in ("true", "false") else value == "true"


def dump_suspend(suspend: bool) -> str:
    return "true" if suspend else "false"


def cleared(keys: Iterable[str]) -> dict[str, None]:
    """A merge patch of metadata.annotations removing these keys."""
    return dict.fromkeys(keys)
