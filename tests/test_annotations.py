from kube_power import annotations as ann
from kube_power.model import AppState


def test_names():
    assert ann.STATE == "power.arcanexus.com/state"
    assert ann.REPLICAS == "power.arcanexus.com/replicas"
    assert ann.SUSPEND == "power.arcanexus.com/suspend"
    assert all(name.startswith(ann.PREFIX) for name in (ann.BY, ann.AT, ann.ERROR, ann.AUTOSYNC))


def test_state_of():
    assert ann.state_of({}) == AppState.ON
    assert ann.state_of(None) == AppState.ON
    assert ann.state_of({ann.STATE: "off"}) == AppState.OFF
    assert ann.state_of({ann.STATE: "stopping"}) == AppState.STOPPING
    assert ann.state_of({ann.STATE: "starting"}) == AppState.STARTING
    assert ann.state_of({ann.STATE: "error"}) == AppState.ERROR
    assert ann.state_of({ann.STATE: "sleeping"}) == AppState.ERROR


def test_replicas_round_trip():
    assert ann.saved_replicas({ann.REPLICAS: "3"}) == 3
    assert ann.saved_replicas({ann.REPLICAS: "0"}) == 0
    assert ann.saved_replicas({}) is None
    assert ann.saved_replicas({ann.REPLICAS: "lots"}) is None
    assert ann.dump_replicas(2) == "2"


def test_suspend_round_trip():
    assert ann.saved_suspend({ann.SUSPEND: "true"}) is True
    assert ann.saved_suspend({ann.SUSPEND: "false"}) is False
    assert ann.saved_suspend({}) is None
    assert ann.dump_suspend(True) == "true" and ann.dump_suspend(False) == "false"


def test_app_annotations_to_clear():
    assert set(ann.APP_KEYS) >= {ann.STATE, ann.BY, ann.AT, ann.ERROR, ann.AUTOSYNC}
    assert ann.cleared(ann.APP_KEYS) == {k: None for k in ann.APP_KEYS}
