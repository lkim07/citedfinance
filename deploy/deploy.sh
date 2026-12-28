#!/usr/bin/env bash
# 새 이미지로 바꾸고, 확인하고, 실패하면 되돌린다 (11-5c). 서버에서 root로 실행된다.
# CI가 SSM Run Command로 부른다 (사람이 SSH로 들어갈 필요가 없다). 손으로도 같은 명령을 쓴다:
#   sudo bash /opt/citedfinance/deploy.sh <tag>      예: sudo bash deploy.sh 2da541d
#
# 1. 지금 돌고 있는 이미지에 'previous' 이름표를 붙인다 (latest로 돌고 있었어도 이미지 id로 찾는다)
# 2. 새 태그를 받아 앱 컨테이너만 바꾼다 (Caddy는 그대로: 인증서와 연결이 끊기지 않는다)
# 3. smoke.sh로 실제 주소(Cloudflare 경유)의 /health를 확인한다: status ok, llm ok
# 4. 실패하면 'previous'로 되돌리고 실패로 끝난다 (CI 작업이 빨간색이 된다)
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
  # latest도 지금 것을 가리키게: 누가 TAG 없이 'compose up'을 해도 옛 이미지로 돌아가지 않는다
  docker tag "$IMAGE:$NEW" "$IMAGE:latest"
  echo "$NEW" > current-tag
  # 디스크(30 GB) 관리: 지금 것과 previous, latest만 남기고 옛 커밋 태그는 지운다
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
