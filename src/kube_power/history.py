"""History of the actions: the last ones in the kube-power-history ConfigMap, newest first.

Several kube-power pods (or an update while another one runs) may write at the same time: the ConfigMap is
replaced with its resourceVersion, and re-read and retried on a conflict.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import Literal

from kubernetes import client

log = logging.getLogger(__name__)

CONFIGMAP = "kube-power-history"
KEY = "history.json"
RETRIES = 3


@dataclass
class Entry:
    at: str
    cluster: str
    app: str
    action: Literal["stop", "start"]
    user: str
    result: str  # the final state: off, on, error; skipped: a schedule rule that gave up
    duration_s: float
    reason: str = ""  # why it was skipped

    def as_dict(self) -> dict:
        return {re.sub(r"_(\w)", lambda m: m[1].upper(), k): v for k, v in asdict(self).items()}


class History:
    def __init__(self, core: client.CoreV1Api, namespace: str, size: int):
        self.core, self.namespace, self.size = core, namespace, size

    def _read(self) -> tuple[client.V1ConfigMap | None, list[dict]]:
        try:
            cm = self.core.read_namespaced_config_map(CONFIGMAP, self.namespace)
        except client.ApiException as exc:
            if exc.status == 404:
                return None, []
            raise
        try:
            entries = json.loads((cm.data or {}).get(KEY) or "[]")
        except ValueError:
            log.warning("ConfigMap %s/%s: %s is not JSON, history starts again", self.namespace, CONFIGMAP, KEY)
            entries = []
        return cm, entries if isinstance(entries, list) else []

    def add(self, entry: Entry) -> None:
        for attempt in range(RETRIES + 1):
            cm, entries = self._read()
            data = {KEY: json.dumps([asdict(entry), *entries][: self.size])}
            try:
                if cm is None:
                    body = client.V1ConfigMap(metadata=client.V1ObjectMeta(name=CONFIGMAP, namespace=self.namespace), data=data)
                    self.core.create_namespaced_config_map(self.namespace, body)
                else:
                    cm.data = data
                    self.core.replace_namespaced_config_map(CONFIGMAP, self.namespace, cm)
                return
            except client.ApiException as exc:
                if exc.status != 409 or attempt == RETRIES:
                    raise
                log.debug("history: conflict, read again (attempt %d)", attempt + 1)

    def list(self, cluster: str | None = None, app: str | None = None, user: str | None = None) -> list[Entry]:
        entries = []
        for item in self._read()[1]:
            try:
                entry = Entry(**item)
            except TypeError:
                continue
            if (cluster and entry.cluster != cluster) or (app and entry.app != app) or (user and entry.user != user):
                continue
            entries.append(entry)
        return entries
