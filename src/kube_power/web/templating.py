"""The Jinja templates of the UI and their globals."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

from kube_power import __version__

HERE = Path(__file__).parent
STATIC = HERE / "static"


def _static_version() -> str:
    """Changes with the content of the static files: browsers fetch them again after an upgrade."""
    digest = hashlib.sha256()
    for path in sorted(STATIC.glob("*")):
        digest.update(path.name.encode() + path.read_bytes())
    return digest.hexdigest()[:10]


STATIC_VERSION = _static_version()
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["version"] = __version__
templates.env.globals["asset"] = lambda name: f"static/{name}?v={STATIC_VERSION}"
