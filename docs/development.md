# Development

kube-power is a Python package (`src/kube_power`) with FastAPI, Jinja templates and a small JavaScript file,
no frontend framework and no build step. Its design is in
[the design spec](superpowers/specs/2026-12-21-kube-power-design.md). The code of
[kube-tower](https://github.com/Arcanexus/kube-tower) is its reference: copied and adapted, never imported.

## Setup

```sh
python3.15 -m venv .venv && . .venv/bin/activate
pip install -r src/requirements.txt -r tests/requirements.txt   # pytest finds src/ by itself
```

## Checks

Every PR passes them (`.github/workflows/tests.yml`):

```sh
ruff format --check . && ruff check . && pytest && helm lint charts/kube-power
```

Tests come first, and coverage stays at 90 % or more. Most tests use in-memory fakes of the clusters
(`tests/conftest.py`), no cluster needed.

## Screenshots

`.github/scripts/screenshots.py` starts the UI on demo data and takes the screenshots of `docs/images/` with
Playwright. Take again only those showing what changed:

```sh
CHROMIUM=/path/to/chromium python .github/scripts/screenshots.py cards detail
python .github/scripts/screenshots.py --serve   # the demo UI on http://127.0.0.1:8765
```

They are in English, with every state in the demo data.

## Languages

The texts of the UI are in `src/kube_power/web/locales/`, one JSON file per language. To add a language, copy
`en.json` to its code (`de.json`), translate the values and keep the `{fields}`: it appears in the user menu, no
code to change. Templates and Python call `t("key", field=…)`, `kube-power.js` the same for the prefixes listed in
`i18n.py`; `tn` chooses between `_one` and `_other`. `tests/test_i18n.py` checks that every language has the same
keys and fields, and that every text used exists.

## End-to-end test

`tests/e2e/run.sh` runs on a kind cluster with the image loaded as `kube-power:e2e`
(`.github/workflows/e2e.yml`): Argo CD, a root-like parent Application, two child apps, stop and start
through the API.

## Documentation and website

`docs/` is the only source: the wiki is generated from it by `.github/scripts/docs_to_wiki.py` on every
merge to main (`.github/workflows/wiki.yml`); a new page must be added to its `PAGES`. The website is
`site/`, published on GitHub Pages with the screenshots of `docs/images/` (`.github/workflows/pages.yml`).

## Releases

One version for the app, the image and the chart: `pyproject.toml` `version` = `Chart.yaml` `version` =
`appVersion`. Rename `[Unreleased]` in `CHANGELOG.md` to `[X.Y.Z] - <date>`, then tag `vX.Y.Z` on main (or
`vX.Y.Z-rc.N`): the image, the chart and the GitHub Release are published from the tag, and
`.github/scripts/release.py` refuses a tag that does not match. The SBOM of the image joins the release a few minutes later.
