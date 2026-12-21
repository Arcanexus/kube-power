# Security policy

kube-power changes only what it needs to turn applications off and on: it pauses and resumes the
auto-sync of Argo CD Applications, sets the replicas of Deployments and StatefulSets, suspends and
resumes CronJobs, and writes `power.arcanexus.com/*` annotations. It never deletes anything, never
touches PVCs, Secrets, Services or Ingresses, and never displays secret values.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's
[private vulnerability reporting](https://github.com/Arcanexus/kube-power/security/advisories/new)
instead. You will get an answer as soon as possible.

## Supported versions

Only the latest release receives security fixes.
