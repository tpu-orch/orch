#!/usr/bin/env bash
set -euo pipefail
umask 077
cd /srv/travel
exec 9>/run/lock/travel-release.lock
flock -w 120 9

# The restricted SSH account can only select an image from this package.
read -r digest
read -r actor
read -r manifest
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$actor" =~ ^[a-zA-Z0-9_.-]+(\[bot\])?$ ]]
[[ "$manifest" == "$(sha256sum compose.server.yml | cut -d' ' -f1)" ]] || {
    echo "Install the reviewed compose.server.yml on the host first" >&2
    exit 1
}
export IMAGE_REF="ghcr.io/tpu-orch/orch@$digest"
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -f "$DOCKER_CONFIG/config.json"; rmdir "$DOCKER_CONFIG" || true' EXIT
docker login ghcr.io -u "$actor" --password-stdin
docker pull "$IMAGE_REF"
docker logout ghcr.io

start_release() {
    docker compose -f compose.server.yml up -d --wait --wait-timeout 180 || return 1
    curl -fsS --max-time 10 http://127.0.0.1:18082/api/tickets/cities >/dev/null || return 1
    curl -fsS --max-time 10 http://127.0.0.1:18082/api/hotels/cities >/dev/null || return 1
    curl -fsS --max-time 10 http://127.0.0.1:18082/openapi.json >/dev/null
}

if ! start_release; then
    if [[ -s current-image ]]; then
        echo "Restoring the previous release" >&2
        IMAGE_REF=$(cat current-image)
        start_release
    fi
    exit 1
fi
printf '%s\n' "$IMAGE_REF" > current-image.tmp
mv current-image.tmp current-image
echo "Deployed $IMAGE_REF"
