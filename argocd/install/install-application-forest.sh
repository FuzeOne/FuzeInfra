#!/usr/bin/env bash
# Install or refresh the read-only Application Forest extension on an existing
# Argo CD v3.4.4 server. Only the extension ConfigMap and argocd-server patch
# are applied; other Argo CD resources and server settings are left untouched.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$SCRIPT_DIR/application-forest"
EXPECTED_IMAGE="quay.io/argoproj/argocd:v3.4.4"

command -v kubectl >/dev/null || { echo "kubectl not found" >&2; exit 1; }

actual_image="$(kubectl -n argocd get deployment argocd-server \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="argocd-server")].image}')"
if [[ "$actual_image" != "$EXPECTED_IMAGE" ]]; then
  echo "Refusing Application Forest install: expected $EXPECTED_IMAGE, found ${actual_image:-<missing>}" >&2
  exit 1
fi

kubectl apply --server-side -k "$INSTALL_DIR"
kubectl -n argocd patch deployment argocd-server --type=strategic \
  --patch-file "$INSTALL_DIR/argocd-server-extension-patch.yaml"
kubectl -n argocd rollout status deployment/argocd-server --timeout=300s
echo "Application Forest installed on $EXPECTED_IMAGE"
