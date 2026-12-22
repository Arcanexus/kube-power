"""The Jinja templates of the UI and their globals."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

from kube_power import __version__
from kube_power.web import i18n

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
# v1.2.3 for a release, the name as it is for a build of a branch (main)
templates.env.globals["version_label"] = f"v{__version__}" if __version__[:1].isdigit() else __version__
templates.env.globals.update(
    t=i18n.t,
    tn=i18n.tn,
    lang=i18n.current.get,
    languages=i18n.languages,
    script_texts=i18n.script_texts,
)
templates.env.filters.update(mem=i18n.mem, cpu=i18n.cpu, when=i18n.when)
templates.env.globals["asset"] = lambda name: f"static/{name}?v={STATIC_VERSION}"
