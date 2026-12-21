# Quick start

You need a cluster with Argo CD 3.1 or later (kube-power pauses auto-sync with
`spec.syncPolicy.automated.enabled`) and Helm 3.

1. Install the chart in its own namespace:

   ```sh
   helm install kube-power oci://ghcr.io/arcanexus/charts/kube-power -n kube-power --create-namespace
   ```

2. Read the password of the built-in `admin` account, created at the first start:

   ```sh
   kubectl -n kube-power get secret kube-power-auth -o jsonpath='{.data.admin\.password}' | base64 -d; echo
   ```

3. Open the UI:

   ```sh
   kubectl -n kube-power port-forward svc/kube-power 8080:80
   ```

   then <http://localhost:8080>, and log in as `admin`.

Every Argo CD Application of the cluster shows up as a card with a switch. `argocd` and `kube-power` are
protected; before you stop anything, add the apps everything else depends on (identity provider, ingress,
external-secrets, cert-manager, storage drivers) to `config.protected`, see [installation](installation.md#protected-apps).

If your Applications are managed by an app of apps, give the parent the `ignoreDifferences` of
[app of apps](recipes.md#app-of-apps) first, or its self-heal will turn auto-sync back on.
