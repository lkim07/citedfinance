#!/usr/bin/env bash
# Switch to a new image, check it, and roll back on failure (11-5c). Runs as root on the server.
# CI calls it through SSM Run Command (nobody needs to SSH in). The same command works by hand:
#   sudo bash /opt/citedfinance/deploy.sh <tag>      e.g. sudo bash deploy.sh 2da541d
#
# 1. Tag the currently running image 'previous' (found by image id, even if it was running as latest)
# 2. Pull the new tag and replace only the app container (Caddy stays: certificates and connections are not dropped)
# 3. Check /health at the real address (through Cloudflare) with smoke.sh: status ok, llm ok
# 4. On failure, go back to 'previous' and exit as failed (the CI job turns red)
set -euo pipefail

NEW="${1:?usage: deploy.sh <image tag>}"
IMAGE="ghcr.io/lkim07/citedfinance"
URL="${DEPLOY_URL:-https://citedfinance.com}"
cd "$(dirname "$0")"
compose() { docker compose -f compose.prod.yaml "$@"; }

old_id="$(compose images -q app 2>/dev/null | head -n1 || true)"
if [[ -n "$old_id" ]]; then
  docker tag "$old_id" "$IMAGE:previous"
  echo "deploy: running image ${old_id:0:19} saved as :previous"
fi

docker pull -q "$IMAGE:$NEW"
TAG="$NEW" compose up -d app
echo "deploy: started $NEW, checking $URL/health"

if WAIT=240 bash ./smoke.sh "$URL" ok; then
  # Point latest at the current one too, so a 'compose up' without TAG does not go back to an old image
  docker tag "$IMAGE:$NEW" "$IMAGE:latest"
  echo "$NEW" > current-tag
  # Disk (30 GB) housekeeping: keep only current, previous and latest, and delete old commit tags
  docker images "$IMAGE" --format '{{.Tag}}' | grep -vxE "latest|previous|$NEW" \
    | xargs -r -I{} docker rmi "$IMAGE:{}" >/dev/null 2>&1 || true
  docker image prune -f >/dev/null
  echo "deploy: $NEW is live"
  exit 0
fi

echo "deploy: $NEW failed the health check, rolling back" >&2
compose logs app --tail 60 >&2 || true
if [[ -n "$old_id" ]]; then
  TAG=previous compose up -d app
  docker tag "$IMAGE:previous" "$IMAGE:latest"
  if WAIT=240 bash ./smoke.sh "$URL" ok; then
    echo "deploy: rolled back to the previous image" >&2
  else
    echo "deploy: the previous image is unhealthy too: check the server" >&2
  fi
fi
exit 1
