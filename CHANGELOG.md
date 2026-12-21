# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Project skeleton: package `kube_power`, JSON logs, tests pipeline (ruff, pytest, 90 % coverage
  threshold, coverage badge) and Dependabot for pip, Docker and GitHub Actions.
- Settings read from `/etc/kube-power/config.yaml` (`KUBE_POWER_CONFIG`), with kube-tower's formats:
  camelCase keys, durations such as `5m`, the same `clusters` and `auth` sections; plus `protected`,
  `operators` (operator recipes), `timeouts` and `historySize`.
- Cluster registry like kube-tower's (Secrets in the Argo CD format or with a `kubeconfig` key, Argo CD's
  own cluster Secrets), with where the Applications of each cluster live: its own Argo CD, or a central
  one on another registered cluster (`clusters.argocd.cluster`, Applications filtered by destination).
- `deploy/remote-cluster-rbac.yaml` and `deploy/cluster-secret.example.yaml` to register a remote cluster.
