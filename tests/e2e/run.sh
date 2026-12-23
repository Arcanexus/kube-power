#!/usr/bin/env bash
# End-to-end test on a kind cluster, with the kube-power:e2e image loaded in it: Argo CD, a root-like parent
# Application with self-heal managing the child Applications demo and fake-operator (tests/e2e/apps), and
# kube-power from the chart of this commit. Stopping an app pauses its auto-sync, which the parent leaves
# alone, and brings its pods to 0; starting puts back the replicas (2, which no manifest says) and the
# CronJob, and Argo CD shows the app Synced and Healthy with auto-sync on again. The operator is stopped
# before its worker, and a running job refuses the stop.
# Usage: tests/e2e/run.sh [revision]  (default: the commit checked out, which Argo CD fetches from GitHub)
set -euo pipefail

cd "$(dirname "$0")/../.."
REVISION=${1:-$(git rev-parse HEAD)}
NS=kube-power
CLUSTER=in-cluster
ARGOCD_CHART=10.20.13  # Argo CD v3.6.7: a fixed version, so that only a commit changes what is tested
API=http://127.0.0.1:8080

log() { echo "--- $*"; }

diagnose() {
    log "diagnostics"
    kubectl get applications -A -o wide || true
    kubectl get pods -A -o wide || true
    kubectl -n "$NS" logs deploy/kube-power --tail=100 || true
    kubectl -n fake-operator logs deploy/operator --tail=30 || true
    curl -fsS -u "admin:${PASSWORD:-}" "$API/api/apps" || true
}
trap 'diagnose' ERR

# Waits until the command succeeds: wait_for <seconds> <description> <command...>
wait_for() {
    local timeout=$1 what=$2
    shift 2
    local end=$((SECONDS + timeout))
    until "$@" >/dev/null 2>&1; do
        if ((SECONDS > end)); then
            echo "timeout after ${timeout}s: $what" >&2
            "$@" || true
            return 1
        fi
        sleep 5
    done
    log "$what"
}

app_field() { kubectl -n argocd get application "$1" -o jsonpath="$2"; }
synced_healthy() { [[ "$(app_field "$1" '{.status.sync.status}/{.status.health.status}')" == Synced/Healthy ]]; }
autosync() { app_field "$1" '{.spec.syncPolicy.automated.enabled}'; }
pods() { kubectl -n "$1" get pods --no-headers --field-selector=status.phase!=Succeeded 2>/dev/null | wc -l; }
no_pods() { [[ "$(pods "$1")" == 0 ]]; }
replicas() { kubectl -n "$1" get deploy "$2" -o jsonpath='{.spec.replicas}/{.status.readyReplicas}'; }
has_replicas() { [[ "$(replicas "$1" "$2")" == "$3/$3" ]]; }

api() { curl -fsS -u "admin:$PASSWORD" "$@"; }
state() { api "$API/api/apps" | jq -r --arg app "$1" '.[] | select(.name == $app) | .state'; }
is_state() { [[ "$(state "$1")" == "$2" ]]; }
action() { curl -sS -o /dev/stderr -w '%{http_code}' -u "admin:$PASSWORD" -X POST "$API/api/clusters/$CLUSTER/apps/$1/$2"; }

log "Argo CD"
helm repo add argo https://argoproj.github.io/argo-helm >/dev/null
helm upgrade --install argocd argo/argo-cd --version "$ARGOCD_CHART" -n argocd --create-namespace -f tests/e2e/argocd-values.yaml --wait --timeout 10m
kubectl -n argocd get deploy argocd-server -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'

log "root Application at $REVISION"
sed "s/REVISION/$REVISION/g" tests/e2e/root.yaml | kubectl apply -f -
wait_for 300 "child Applications created" kubectl -n argocd get application demo fake-operator
wait_for 300 "demo Synced and Healthy" synced_healthy demo
wait_for 300 "fake-operator Synced and Healthy" synced_healthy fake-operator
wait_for 120 "worker created by the operator" has_replicas fake-operator worker 2
# A live value that no manifest has: only kube-power's saved value can bring it back
kubectl -n demo scale deploy web --replicas=2
wait_for 120 "web at 2 replicas" has_replicas demo web 2

log "kube-power"
helm upgrade --install kube-power charts/kube-power -n "$NS" --create-namespace -f tests/e2e/values.yaml --wait --timeout 5m
wait_for 120 "auth Secret created" kubectl -n "$NS" get secret kube-power-auth
PASSWORD=$(kubectl -n "$NS" get secret kube-power-auth -o jsonpath='{.data.admin\.password}' | base64 -d)
kubectl -n "$NS" port-forward svc/kube-power 8080:80 >/dev/null 2>&1 &
FORWARD=$!
trap 'kill "$FORWARD" 2>/dev/null || true' EXIT
wait_for 60 "API answers" api "$API/readyz"
wait_for 120 "demo is on" is_state demo on
wait_for 60 "fake-operator is on" is_state fake-operator on
[[ "$(action root stop 2>/dev/null)" == 409 ]] || { echo "the protected root app was stopped" >&2; exit 1; }
log "root is protected"

log "stop demo"
[[ "$(action demo stop)" == 202 ]]
wait_for 240 "demo is off" is_state demo off
wait_for 120 "no pod left in demo" no_pods demo
[[ "$(autosync demo)" == false ]]
[[ "$(kubectl -n demo get cronjob report -o jsonpath='{.spec.suspend}')" == true ]]
log "auto-sync paused and the CronJob suspended; waiting 120 s for a self-heal of the parent"
kubectl -n argocd annotate application root argocd.argoproj.io/refresh=hard --overwrite >/dev/null
sleep 120
[[ "$(autosync demo)" == false ]] || { echo "the parent turned auto-sync back on" >&2; exit 1; }
no_pods demo || { echo "Argo CD restarted demo" >&2; exit 1; }
log "still paused and stopped after 120 s"

log "start demo"
[[ "$(action demo start)" == 202 ]]
wait_for 600 "demo is on" is_state demo on
wait_for 120 "demo Synced and Healthy" synced_healthy demo
has_replicas demo web 2
[[ "$(autosync demo)" == true ]]
[[ "$(kubectl -n demo get cronjob report -o jsonpath='{.spec.suspend}')" == false ]]
log "web back at 2 replicas, the CronJob resumed, auto-sync on"

log "a running job refuses the stop of fake-operator"
kubectl -n fake-operator run job --image=registry.k8s.io/pause:3.10 --labels=e2e-job-id=1
wait_for 60 "job pod running" kubectl -n fake-operator wait pod/job --for=condition=Ready --timeout=5s
[[ "$(action fake-operator stop)" == 409 ]]
kubectl -n fake-operator delete pod job --wait=true
log "refused while the job ran"

log "stop fake-operator"
[[ "$(action fake-operator stop)" == 202 ]]
wait_for 240 "fake-operator is off" is_state fake-operator off
wait_for 120 "no pod left in fake-operator" no_pods fake-operator
[[ "$(autosync fake-operator)" == false ]]
sleep 30
[[ "$(kubectl -n fake-operator get deploy worker -o jsonpath='{.spec.replicas}')" == 0 ]]
no_pods fake-operator
log "the operator did not scale its worker back"

log "start fake-operator"
[[ "$(action fake-operator start)" == 202 ]]
wait_for 600 "fake-operator is on" is_state fake-operator on
wait_for 120 "fake-operator Synced and Healthy" synced_healthy fake-operator
has_replicas fake-operator worker 2
has_replicas fake-operator operator 1
[[ "$(autosync fake-operator)" == true ]]
api "$API/api/history" | jq -e '[.[] | select(.result == "off" or .result == "on")] | length >= 4' >/dev/null
log "e2e passed"
