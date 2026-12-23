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
| `ntfy` | `url` (the server) and `topic` | `tokenKey`: an access token, optional |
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
