"""kube-power: turn Argo CD applications off and on to free Kubernetes cluster resources."""

from __future__ import annotations

import os
import tomllib
from importlib import metadata
from pathlib import Path

# pyproject.toml of a source checkout (development, tests); absent from the image
PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _metadata_version() -> str | None:
    try:
        return metadata.version("kube-power")
    except metadata.PackageNotFoundError:
        return None


def read_version() -> str:
    """The version of kube-power: set at image build time from the git tag (KUBE_POWER_VERSION, see the
    Dockerfile), else the one of pyproject.toml (sources) or of the installed package, else 0.0.0-dev."""
    if version := os.environ.get("KUBE_POWER_VERSION"):
        return version
    if PYPROJECT.is_file():
        return tomllib.loads(PYPROJECT.read_text())["project"]["version"]
    return _metadata_version() or "0.0.0-dev"


__version__ = read_version()
