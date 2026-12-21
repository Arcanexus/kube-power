# Upgrading

kube-power has one version for the app, the image and the chart (`0.1.0` = image `0.1.0` = chart `0.1.0`).
Upgrade with Helm (or by changing `targetRevision` if Argo CD deploys kube-power):

```sh
helm upgrade kube-power oci://ghcr.io/arcanexus/charts/kube-power -n kube-power --version <version> -f values.yaml
```

Read the [changelog](../CHANGELOG.md) of every version between yours and the new one first.

The chart uses the `Recreate` strategy: the old pod stops before the new one starts. An action running at
that moment is left `interrupted`; open the app and click **Reprendre** to finish it. Nothing is lost: the
saved replicas stay on the workloads until the app is back on.

Apps that are off stay off across an upgrade: their state is on their Application, not in kube-power.
