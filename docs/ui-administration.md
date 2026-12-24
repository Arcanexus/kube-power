# Administration page

In the user menu, for the roles with the `settings` [permission](rbac.md) (`admin` has it): what this kube-power is configured with. The page
only shows: the configuration is changed in the values of the chart, see [configuration](configuration.md).

## Settings

![Settings](images/administration.png)

- Every setting in use, one table per section, with the names of the [configuration](configuration.md). What is not set shows its default.
- The values that differ from the defaults of kube-power are highlighted. Some come from the defaults of the chart, which turns the login on for
  example.
- What kube-power adds by itself is there too: `argocd` and `kube-power` in the protected apps, the namespaces of Argo CD and its own.
- The whole configuration as YAML is at the bottom of the page.

**Secrets are never shown.** Passwords, API keys and tokens are not in the configuration, only the file or the environment variable they are
read from. What could be one is replaced by `••••••`: the URL, the topic and the chat of the [notification targets](notifications.md), the client
ID of the SSO, the values of the headers sent to Prometheus, the user, the password and the parameters of any URL.

The tab shows the configuration of the whole instance: a role with `settings` that is limited to some clusters also reads there the names of the
others (rules, overrides, roles).

## Clusters

![Clusters](images/administration-clusters.png)

Every declared cluster your role sees: its API server and where it comes from (its own cluster, a Secret or an Argo CD Secret), whether it
answers now or the error, its Kubernetes version when kube-power started, its apps, its Argo CD and its Prometheus. A Secret that cannot be read
or used is listed with the reason. See [clusters](clusters.md).

## API

The link to the [API](api.md) reference and, with the login on, the keys of `auth.apiKeys`: name, role, expiration, and whether each one is
**valid**, **expired**, in the **wrong format** or its **key missing**, never the key itself. See [authentication](authentication.md).
