# Notifications

A rule that fails at night has nobody in front of the screen. kube-power can send a message when:

| `type` of the problem | When |
| --- | --- |
| `failed` | A stop or a start ends in error, asked by someone or by a [schedule rule](schedules.md) |
| `skipped` | A rule gives up on an app after 30 minutes, because a job runs for example |
| `unreachable` | A rule gives up on a cluster that did not answer for 30 minutes, when it had something to do there |

Nothing is sent when all goes well. Problems that come within 30 seconds go in one message, with ten lines at most:

```text
kube-power: 2 problems
✗ litellm (in-cluster): stop failed, by the rule litellm-night
  pods still running after 300s: litellm-0
– immich (lab): start given up, by the rule media-morning
  1 job running
https://kube-power.example.com/
```

The link is `auth.url`, left out when it is empty.

## Targets

In the values of the chart, as many as you want. What is secret goes in a Secret of the release namespace, never in the values:

```yaml
notifications:
  language: en                    # or fr; the reasons stay in English
  targets:
    - name: phone
      type: ntfy
      url: https://ntfy.sh
      topic: a-name-nobody-can-guess
    - name: chat
      type: discord
      existingSecret: kube-power-discord
    - name: family
      type: telegram
      chatId: "-1001234567890"
      existingSecret: kube-power-telegram
    - name: automation
      type: webhook
      url: https://n8n.example.com/webhook/kube-power
```

| Type | Keys | In the Secret |
| --- | --- | --- |
| `ntfy` | `url` (the server) and `topic`; [`priorities`](#priorities), optional | `tokenKey`: an access token, optional |
| `discord` | none | `urlKey` (`url`): the whole URL of the webhook, from the settings of the channel, Integrations |
| `telegram` | `chatId`; `url` for a Bot API server of your own | `tokenKey` (`token`): the token of the bot, from @BotFather. Write to the bot first, or add it to the group |
| `webhook` | `url`, unless it is a secret | `urlKey` for a secret URL; `tokenKey`: sent as `Authorization: Bearer`, optional |

```sh
kubectl -n kube-power create secret generic kube-power-discord --from-literal=url='https://discord.com/api/webhooks/…'
```

A missing or unknown key stops kube-power at startup with a message that says which. A new value in a Secret is used without restart, about a
minute later. If the Secret is missing, kube-power runs, and its logs say that the message was not sent.

**On the public ntfy.sh, anyone who knows a topic can read it**, and the messages name your apps, pods and clusters: choose a name that
cannot be guessed, or a topic with access control and a token.

## Priorities

ntfy rings according to the priority of a message, from 1 (silent, at the bottom of the list) to 5 (urgent, vibrates for long). kube-power
chooses it from what happened:

| Key | Message | Priority |
| --- | --- | --- |
| `start` | A start failed: the app is not back | 5 |
| `stop` | A stop failed | 4 |
| `unreachable` | A cluster did not answer to a rule | 4 |
| `skipped` | A rule gave up on an app | 3 |
| `test` | The test of the About page | 3 |

A message with several problems takes the highest one. To change some of them, for each target:

```yaml
notifications:
  targets:
    - name: phone
      type: ntfy
      url: https://ntfy.sh
      topic: a-name-nobody-can-guess
      priorities:
        start: 4
        skipped: 2                     # seen in the list, without a sound
```

For the ntfy of the chart, the same keys go in `ntfy.priorities`. The sound and the vibration of each priority are set in the ntfy app of the
phone. Discord, Telegram and the webhook have no priority: the webhook gets the `type` and the `action` of each problem.

## ntfy of the chart

The chart can deploy an [ntfy](https://ntfy.sh) server of your own, off by default. The messages then stay on your cluster, behind users and
passwords. kube-power writes to it through its Service: it is a target named `ntfy`, with nothing to add to `notifications.targets`.

```yaml
ntfy:
  enabled: true
  url: https://ntfy.example.com        # for your phone and your browser: a host name of its own, without a path
  existingSecret: kube-power-ntfy
  config:                              # keys of server.yml, see the documentation of ntfy
    auth-access:
      - "kube-power:kube-power:wo"     # user kube-power, topic kube-power: write only
      - "alex:kube-power:ro"           # user alex, the same topic: read only
  ingress:
    enabled: true
    className: traefik
```

Nobody reads or writes without an account (`auth-default-access: deny-all`). The accounts are in the Secret, with three keys:

| Key | Value |
| --- | --- |
| `users` | `<name>:<hash of the password>:<user or admin>`, separated by commas |
| `tokens` | `kube-power:<token>` |
| `token` | The same token alone: kube-power sends it |

```sh
docker run --rm -it binwiederhier/ntfy:v2.39.0 user hash        # once for each user: asks for the password, prints its hash
docker run --rm binwiederhier/ntfy:v2.39.0 token generate       # tk_…

kubectl -n kube-power create secret generic kube-power-ntfy \
  --from-literal=users='kube-power:$2a$10$…:user,alex:$2a$10$…:user' \
  --from-literal=tokens='kube-power:tk_…' --from-literal=token='tk_…'
```

ntfy reads the Secret when it starts: after a change, restart it (`kubectl -n kube-power rollout restart deployment kube-power-ntfy`, the name
of the Deployment being `<release>-ntfy`). In the app of the phone, add the topic `kube-power` with **Use another server**, the address of
`ntfy.url`, then the name and the password.

- **It is down when the cluster is**, and says nothing then. A target outside the cluster next to it, or an uptime monitor elsewhere, covers that.
- **iPhone**: Apple only lets ntfy.sh wake the app. Without `config.upstream-base-url: https://ntfy.sh`, the messages can come hours late. With it,
  ntfy.sh learns that there is a message, never what it says.
- **Retention**: ntfy keeps the messages for `ntfy.retention` (`12h`; `30m` or `7d` for example), for the phones that were offline and as a
  history. With `0` they are not kept.
- **Storage**: the messages are lost when the pod is replaced, unless `ntfy.existingClaim` names a PVC: set it with a long retention. The
  chart creates none. ntfy writes there as user 65532. On NFS, SQLite needs working file locks (NFS 4).
- Without `existingSecret`, `config.auth-default-access: read-write` opens the server to whoever reaches it. Then choose an `ntfy.topic` that
  cannot be guessed.
- The Helm chart named in the documentation of ntfy is made by a third party. This one uses the official image, with the same restrictions as
  the kube-power pod: not root, read-only root filesystem.

## Try it

The **About** page lists the targets with the result of the last message since the start, and its **Send a test** button sends one to each at
once: a wrong token is found now, not the night of a failure. It needs the `settings` [permission](rbac.md), which admin has. The same with the
API:

```sh
curl -H "X-API-Key: $KEY" -X POST https://kube-power.example.com/api/notifications/test
```

![About page](images/about.png)

## The webhook

A `POST` with this JSON, for n8n, an Apprise server or a script:

```json
{
  "title": "kube-power: 1 problem",
  "text": "kube-power: 1 problem\n✗ litellm (in-cluster): stop failed, by the rule litellm-night\n  pods still running after 300s: litellm-0",
  "url": "https://kube-power.example.com/",
  "events": [
    {"type": "failed", "at": "2026-12-23T19:05:00Z", "cluster": "in-cluster", "app": "litellm", "action": "stop",
     "user": "schedule:litellm-night", "reason": "pods still running after 300s: litellm-0"}
  ]
}
```

`user` is a person or `schedule:<rule>`, and `app` is empty for `unreachable`. `events` has every problem, also after the tenth.

## When a message does not leave

An action never waits for a message, and never fails because of one. When the target does not answer, or answers 429 or 5xx, kube-power
tries again after 5, 30 and 120 seconds, or later if it asks for it (`Retry-After`, 5 minutes at most). Other errors are final, and
redirects are not followed. The logs then say `notification <name>: not sent`, never with the URL or the token, and
`kube_power_notifications_total` counts it ([metrics](metrics.md)).

The messages that wait during a restart of kube-power are lost: the [history](api.md) still has the actions. If kube-power itself is down, it
sends nothing: watch `/readyz` with an uptime monitor.

With `networkPolicy.enabled`, the pod reaches port 443. A target on another port needs `networkPolicy.egress.extra`.
