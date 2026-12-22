# kube-power: working rules

kube-power turns Argo CD applications off and on, by hand or on a schedule, to free cluster resources. Design:
`docs/superpowers/specs/2026-12-21-kube-power-design.md`; plan: `docs/superpowers/plans/2026-12-21-kube-power-v1.md`.

## Never

- Never delete anything in a cluster. The ClusterRole has no `delete` or `create` verb on workloads; PVCs,
  databases, Secrets, Services and Ingresses are never deleted or changed.
- Never let Argo CD restart an app behind the user's back, and never leave auto-sync paused after a start.
- Never allow stopping what everything else depends on (Argo CD, the identity provider, the ingress,
  external-secrets, storage drivers, kube-power itself): they are protected.
- Never stop an automation platform in the middle of a job (operator recipes `blockIfPods`).
- Never require editing every Application in git for kube-power to work.
- Never import or install kube-tower: its code (https://github.com/Arcanexus/kube-tower) is the reference,
  copied and adapted into `kube_power`. No shared image, chart, Secret, ConfigMap, namespace, cookie or API call.

## Every PR

- Tests first (they fail, then pass); coverage stays at 90 % or more.
- `CHANGELOG.md` `[Unreleased]` updated.
- `docs/` updated when behavior changes; the chart and `docs/chart-values.md` when values change.
- README.md, `site/` and the screenshots reviewed and updated; only the screenshots showing what changed are taken again
  (`CHROMIUM=/opt/pw-browsers/chromium python .github/scripts/screenshots.py <names>`, demo data, no cluster needed).
- One version for app, image and chart: `pyproject.toml` version = `Chart.yaml` `version` = `appVersion`.
- Names: package `kube_power`, image `ghcr.io/arcanexus/kube-power`, chart `oci://ghcr.io/arcanexus/charts/kube-power`,
  annotations and labels `power.arcanexus.com/*`, metrics `kube_power_*`.

## Checks

```sh
ruff format --check . && ruff check . && pytest && helm lint charts/kube-power
```
