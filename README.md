<h1 align="center">kube-power</h1>

<p align="center">
  <strong>Turn Argo CD applications off and on, by hand, to free CPU and memory on your Kubernetes clusters, without ever deleting data.</strong>
</p>

<p align="center">
  <a href="https://github.com/Arcanexus/kube-power/actions/workflows/tests.yml"><img src="https://github.com/Arcanexus/kube-power/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
  <a href="https://github.com/Arcanexus/kube-power/actions/workflows/tests.yml"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/Arcanexus/kube-power/main/.github/badges/coverage.json" alt="Coverage"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Arcanexus/kube-power" alt="License"></a>
</p>

---

![kube-power: apps as cards with a switch each](docs/images/cards.png)

kube-power is under construction: the design is in
[docs/superpowers/specs/2026-12-21-kube-power-design.md](docs/superpowers/specs/2026-12-21-kube-power-design.md)
and the implementation plan in [docs/superpowers/plans/2026-12-21-kube-power-v1.md](docs/superpowers/plans/2026-12-21-kube-power-v1.md).

## Documentation

- [Configuration](docs/configuration.md) and [clusters](docs/clusters.md)
- [Using the UI](docs/ui.md)
- [How apps are stopped and started](docs/recipes.md)
- [Authentication](docs/authentication.md) and [roles](docs/rbac.md)
- [API](docs/api.md) and [metrics](docs/metrics.md)
- [Helm chart values](docs/chart-values.md)
