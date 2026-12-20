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
[[ "$digest" == rollback || "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$actor" =~ ^[a-zA-Z0-9_.-]+(\[bot\])?$ ]]
[[ "$manifest" == "$(sha256sum compose.server.yml | cut -d' ' -f1)" ]] || {
    echo "Install the reviewed compose.server.yml on the host first" >&2
    exit 1
}
rollback_orch=
rollback_travel=
if [[ -f current-images ]]; then
    mapfile -t current_images < current-images
    [[ ${#current_images[@]} -eq 2 || ${#current_images[@]} -eq 4 ]]
    previous_orch=${current_images[0]}
    previous_travel=${current_images[1]}
    rollback_orch=${current_images[2]:-}
    rollback_travel=${current_images[3]:-}
else
    # The first split release can roll back to the last shared image.
    read -r previous_orch < current-image
    previous_travel=$previous_orch
fi
[[ "$previous_orch" =~ ^ghcr\.io/tpu-orch/orch@sha256:[0-9a-f]{64}$ ]]
[[ "$previous_travel" =~ ^ghcr\.io/tpu-orch/(controller|orch)@sha256:[0-9a-f]{64}$ ]]
[[ -z "$rollback_orch" || "$rollback_orch" =~ ^ghcr\.io/tpu-orch/orch@sha256:[0-9a-f]{64}$ ]]
[[ -z "$rollback_travel" || "$rollback_travel" =~ ^ghcr\.io/tpu-orch/(controller|orch)@sha256:[0-9a-f]{64}$ ]]

if [[ "$digest" == rollback ]]; then
    if [[ "$service" == orch ]]; then
        candidate=$rollback_orch
    else
        candidate=$rollback_travel
    fi
    [[ -n "$candidate" ]] || {
        echo "No previous image recorded for $service" >&2
        exit 1
    }
else
    candidate="$package@$digest"
fi

export ORCH_IMAGE_REF=$previous_orch TRAVEL_IMAGE_REF=$previous_travel
if [[ "$service" == orch ]]; then
    ORCH_IMAGE_REF=$candidate
    if [[ "$candidate" != "$previous_orch" ]]; then
        rollback_orch=$previous_orch
    fi
else
    TRAVEL_IMAGE_REF=$candidate
    if [[ "$candidate" != "$previous_travel" ]]; then
        rollback_travel=$previous_travel
    fi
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
    printf '%s\n' "$ORCH_IMAGE_REF" "$TRAVEL_IMAGE_REF" "$rollback_orch" "$rollback_travel" > current-images.tmp &&
    mv -f current-images.tmp current-images; then
    echo "Deployed $service from $candidate"
    exit 0
fi

echo "Restoring the previous release" >&2
ORCH_IMAGE_REF=$previous_orch TRAVEL_IMAGE_REF=$previous_travel
start_release || echo "Rollback health checks failed" >&2
exit 1
