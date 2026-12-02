#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
PROFILE=${GATEWAY_PROFILE:-tbank-sre-gateway}
NAMESPACE=taskboard-lab
MANIFESTS=deploy/k8s
GATEWAY=$MANIFESTS/gateway
ENVOY_NAMESPACE=envoy-gateway-system
ENVOY_VERSION=v1.10.0
IMAGE=tbank-sre-taskboard

k() { kubectl --context "$PROFILE" --namespace "$NAMESPACE" "$@"; }

case "${1:-}" in
  start)
    PROFILE="$PROFILE" bash scripts/k8s.sh start
    ;;
  build)
    for version in v1 v2; do
      docker build --build-arg "APP_VERSION=$version" -t "$IMAGE:$version" services/taskboard
      minikube -p "$PROFILE" image load "$IMAGE:$version"
    done
    ;;
  install-envoy)
    helm upgrade --install envoy-gateway oci://docker.io/envoyproxy/gateway-helm \
      --version "$ENVOY_VERSION" --kube-context "$PROFILE" --namespace "$ENVOY_NAMESPACE" \
      --create-namespace --wait --timeout 5m
    ;;
  deploy)
    k apply -f "$MANIFESTS/namespace.yaml" -f "$MANIFESTS/configmap.yaml"
    PROFILE="$PROFILE" K8S_CREDENTIALS=homework/08/.env bash scripts/k8s.sh secret
    k apply -f "$MANIFESTS/postgres.yaml"
    k rollout status statefulset/postgres --timeout=180s
    k delete job taskboard-migrate --ignore-not-found --wait=true
    kubectl set image --local -f "$MANIFESTS/migrate.yaml" "migrate=$IMAGE:v1" -o yaml | k apply -f -
    k wait --for=condition=complete job/taskboard-migrate --timeout=180s
    k apply -k "$GATEWAY/versions"
    k rollout restart deployment/taskboard-v1 deployment/taskboard-v2
    k rollout status deployment/taskboard-v1 --timeout=120s
    k rollout status deployment/taskboard-v2 --timeout=120s
    k apply -f "$GATEWAY/gateway.yaml" -f "$GATEWAY/routes/v1.yaml"
    k wait --for=condition=Programmed gateway/taskboard --timeout=180s
    ;;
  validate)
    k apply --dry-run=server -k "$GATEWAY/versions"
    k apply --dry-run=server -k "$GATEWAY/rolling"
    k apply --dry-run=server -f "$GATEWAY/gateway.yaml"
    for route in "$GATEWAY"/routes/*.yaml; do
      k apply --dry-run=server -f "$route"
    done
    ;;
  forward)
    selector="gateway.envoyproxy.io/owning-gateway-namespace=$NAMESPACE,gateway.envoyproxy.io/owning-gateway-name=taskboard"
    service=$(kubectl --context "$PROFILE" -n "$ENVOY_NAMESPACE" get service -l "$selector" -o name)
    [[ "$service" == service/* && "$service" != *$'\n'* ]] || { echo "Expected one Envoy Service, got: $service" >&2; exit 1; }
    exec kubectl --context "$PROFILE" -n "$ENVOY_NAMESPACE" port-forward \
      --address 127.0.0.1 "$service" "${GATEWAY_PORT:-18090}:80"
    ;;
  *) echo "Usage: $0 {start|build|install-envoy|deploy|validate|forward}" >&2; exit 1 ;;
esac
