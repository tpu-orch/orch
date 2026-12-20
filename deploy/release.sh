#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /srv/travel
exec 9>/run/lock/travel-release.lock
flock -w 120 9

# The restricted SSH account selects a service and digest from the fixed packages.
read -r service
read -r digest
read -r actor
read -r manifest
case "$service" in
    orch) package="ghcr.io/tpu-orch/orch" ;;
    travel) package="ghcr.io/tpu-orch/controller" ;;
    *) echo "Unknown release service" >&2; exit 1 ;;
esac
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$actor" =~ ^[a-zA-Z0-9_.-]+(\[bot\])?$ ]]
[[ "$manifest" == "$(sha256sum compose.server.yml | cut -d' ' -f1)" ]] || {
    echo "Install the reviewed compose.server.yml on the host first" >&2
    exit 1
}
if [[ -f current-images ]]; then
    mapfile -t current_images < current-images
    [[ ${#current_images[@]} -eq 2 ]]
    previous_orch=${current_images[0]}
    previous_travel=${current_images[1]}
else
    # The first split release can roll back to the last shared image.
    read -r previous_orch < current-image
    previous_travel=$previous_orch
fi
[[ "$previous_orch" =~ ^ghcr\.io/tpu-orch/orch@sha256:[0-9a-f]{64}$ ]]
[[ "$previous_travel" =~ ^ghcr\.io/tpu-orch/(controller|orch)@sha256:[0-9a-f]{64}$ ]]

candidate="$package@$digest"
export ORCH_IMAGE_REF=$previous_orch TRAVEL_IMAGE_REF=$previous_travel
if [[ "$service" == orch ]]; then
    ORCH_IMAGE_REF=$candidate
else
    TRAVEL_IMAGE_REF=$candidate
fi

export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -f "$DOCKER_CONFIG/config.json"; rmdir "$DOCKER_CONFIG" || true' EXIT
docker login ghcr.io -u "$actor" --password-stdin
docker pull "$candidate"

compose=(docker compose -f compose.server.yml)

start_release() {
    # Reconcile both pinned references if an earlier run was interrupted.
    "${compose[@]}" up -d --wait --wait-timeout 180 || return 1
    "${compose[@]}" exec -T travel python -c \
        'import os; from urllib.request import urlopen; urlopen(os.environ["ORCH_URL"] + "/openapi.json", timeout=5).close()' || return 1
    curl -fsS --max-time 10 http://127.0.0.1:18082/api/tickets/cities >/dev/null || return 1
    curl -fsS --max-time 10 http://127.0.0.1:18082/api/hotels/cities >/dev/null || return 1
    curl -fsS --max-time 10 http://127.0.0.1:18082/openapi.json >/dev/null
}

if start_release &&
    printf '%s\n' "$ORCH_IMAGE_REF" "$TRAVEL_IMAGE_REF" > current-images.tmp &&
    mv -f current-images.tmp current-images; then
    echo "Deployed $service from $candidate"
    exit 0
fi

echo "Restoring the previous release" >&2
ORCH_IMAGE_REF=$previous_orch TRAVEL_IMAGE_REF=$previous_travel
start_release || echo "Rollback health checks failed" >&2
exit 1
