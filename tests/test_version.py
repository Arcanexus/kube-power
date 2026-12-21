import json
import logging
import tomllib
from pathlib import Path

import kube_power
from kube_power import logger

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_version_matches_pyproject(monkeypatch):
    monkeypatch.delenv("KUBE_POWER_VERSION", raising=False)
    expected = tomllib.loads(PYPROJECT.read_text())["project"]["version"]
    assert kube_power.__version__ == expected
    assert kube_power.read_version() == expected


def test_version_from_image(monkeypatch):
    monkeypatch.setenv("KUBE_POWER_VERSION", "1.2.3")
    assert kube_power.read_version() == "1.2.3"


def test_version_fallback(monkeypatch, tmp_path):
    monkeypatch.delenv("KUBE_POWER_VERSION", raising=False)
    monkeypatch.setattr(kube_power, "PYPROJECT", tmp_path / "missing.toml")
    monkeypatch.setattr(kube_power, "_metadata_version", lambda: None)
    assert kube_power.read_version() == "0.0.0-dev"
    monkeypatch.setattr(kube_power, "_metadata_version", lambda: "0.2.0")
    assert kube_power.read_version() == "0.2.0"


def test_json_logs(capsys):
    logger.setup("INFO")
    logger.get("x").info("hi", extra={"app": "a"})
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["msg"] == "hi" and line["app"] == "a" and line["level"] == "INFO" and line["logger"] == "x"


def test_errors_go_to_stderr_and_debug_is_filtered(capsys):
    logger.setup("WARNING")
    log = logger.get("y")
    log.info("hidden")
    log.error("broken")
    out, err = capsys.readouterr()
    assert "hidden" not in out
    assert json.loads(err.strip())["msg"] == "broken"


def test_exception_logged(capsys):
    logger.setup("DEBUG")
    try:
        raise ValueError("boom")
    except ValueError:
        logger.get("z").exception("failed")
    line = json.loads(capsys.readouterr().err.strip())
    assert "ValueError: boom" in line["exc"]


def test_setup_level_name():
    logger.setup("debug")
    assert logging.getLogger().level == logging.DEBUG
