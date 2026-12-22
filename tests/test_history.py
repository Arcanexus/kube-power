import json
from unittest import mock

import pytest
from kubernetes import client

from kube_power.history import CONFIGMAP, KEY, Entry, History


class FakeCore:
    """CoreV1Api for one ConfigMap, with optimistic concurrency like the API server."""

    def __init__(self):
        self.cm = None
        self.version = 0
        self.conflicts = 0

    def read_namespaced_config_map(self, name, namespace):
        assert (name, namespace) == (CONFIGMAP, "kube-power")
        if self.cm is None:
            raise client.ApiException(status=404, reason="Not Found")
        return client.V1ConfigMap(
            metadata=client.V1ObjectMeta(name=name, namespace=namespace, resource_version=str(self.version)),
            data=dict(self.cm),
        )

    def create_namespaced_config_map(self, namespace, body):
        if self.cm is not None:
            raise client.ApiException(status=409, reason="AlreadyExists")
        self.cm, self.version = dict(body.data), 1

    def replace_namespaced_config_map(self, name, namespace, body):
        if self.conflicts:
            self.conflicts -= 1
            self.version += 1
            raise client.ApiException(status=409, reason="Conflict")
        if body.metadata.resource_version != str(self.version):
            raise client.ApiException(status=409, reason="Conflict")
        self.cm, self.version = dict(body.data), self.version + 1


def _entry(i, cluster="k3s", app="immich", user="alex", action="stop"):
    return Entry(f"2026-12-21T16:{i % 60:02d}:00Z", cluster, app, action, user, "off", 12.5)


def test_ring_buffer_trims_to_size():
    core = FakeCore()
    history = History(core, "kube-power", 100)
    for i in range(101):
        history.add(_entry(i, app=f"app-{i}"))
    entries = history.list()
    assert len(entries) == 100
    assert entries[0].app == "app-100" and entries[-1].app == "app-1"  # newest first, oldest dropped
    assert len(json.loads(core.cm[KEY])) == 100


def test_conflict_retry():
    core = FakeCore()
    history = History(core, "kube-power", 10)
    history.add(_entry(1))
    core.conflicts = 2
    history.add(_entry(2, app="b"))
    assert [e.app for e in history.list()] == ["b", "immich"]
    core.conflicts = 5
    with pytest.raises(client.ApiException):
        history.add(_entry(3))


def test_create_race():
    core = FakeCore()
    history = History(core, "kube-power", 10)
    original = core.read_namespaced_config_map
    calls = []

    def read(name, namespace):
        calls.append(1)
        if len(calls) == 1:
            core.cm = None
            raise client.ApiException(status=404, reason="Not Found")
        return original(name, namespace)

    def create(namespace, body):  # another pod created it in between
        core.cm, core.version = {KEY: "[]"}, 1
        raise client.ApiException(status=409, reason="AlreadyExists")

    with (
        mock.patch.object(core, "read_namespaced_config_map", side_effect=read),
        mock.patch.object(core, "create_namespaced_config_map", side_effect=create),
    ):
        history.add(_entry(1))
    assert [e.app for e in history.list()] == ["immich"]


def test_filters():
    history = History(FakeCore(), "kube-power", 10)
    history.add(_entry(1, cluster="k3s", app="immich", user="alex"))
    history.add(_entry(2, cluster="lab", app="immich", user="sam", action="start"))
    history.add(_entry(3, cluster="lab", app="web", user="alex"))
    assert [e.app for e in history.list(cluster="lab")] == ["web", "immich"]
    assert [e.cluster for e in history.list(app="immich")] == ["lab", "k3s"]
    assert [e.app for e in history.list(user="alex")] == ["web", "immich"]
    assert history.list(cluster="lab", user="sam")[0].action == "start"
    assert history.list(cluster="nope") == []


def test_empty_and_broken_configmap():
    core = FakeCore()
    history = History(core, "kube-power", 10)
    assert history.list() == []
    core.cm = {KEY: "not json"}
    assert history.list() == []
    core.cm = {}
    history.add(_entry(1))
    assert len(history.list()) == 1


def test_read_error_other_than_404():
    core = mock.Mock()
    core.read_namespaced_config_map.side_effect = client.ApiException(status=403, reason="Forbidden")
    with pytest.raises(client.ApiException):
        History(core, "kube-power", 10).list()


def test_entry_dict():
    assert _entry(1).as_dict() == {
        "at": "2026-12-21T16:01:00Z", "cluster": "k3s", "app": "immich", "action": "stop", "user": "alex",
        "result": "off", "durationS": 12.5, "reason": "",
    }  # fmt: skip
