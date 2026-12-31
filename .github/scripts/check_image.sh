#!/usr/bin/env bash
# Starts an image of kube-power with the MCP server on, without any cluster, and asks /mcp for its tools: the unit tests
# do not see what the Dockerfile leaves out. Usage: check_image.sh <image>
set -euo pipefail

config="$(mktemp -d)"
key="kp_$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
cat > "$config/config.yaml" <<'YAML'
clusters: {inCluster: false}
auth: {enabled: true, url: "https://kp.test/", apiKeys: [{name: ci, keyEnv: CI_KEY}], oidc: {issuer: "https://idp.test", clientId: ui}}
mcp: {enabled: true, oauth: {enabled: true, clientId: ai}}
YAML
chmod -R a+rX "$config"

container="$(docker run -d -p 127.0.0.1::8080 -e CI_KEY="$key" -v "$config:/etc/kube-power:ro" "$1")"
trap 'docker rm -f "$container" > /dev/null; rm -rf "$config"' EXIT

for _ in $(seq 30); do
  address="$(docker port "$container" 8080 2> /dev/null | head -1)"
  if [ -n "$address" ] && curl -fsS "http://$address/healthz" > /dev/null 2>&1; then
    tools="$(curl -fsS "http://$address/mcp" -H "X-API-Key: $key" -H 'Content-Type: application/json' \
      -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}')"
    echo "$tools" | grep -q '"list_apps"' && echo "the MCP server answers" && exit 0
    echo "unexpected answer of /mcp: $tools" >&2
    exit 1
  fi
  sleep 1
done
echo "kube-power did not start" >&2
docker logs "$container" >&2
exit 1
