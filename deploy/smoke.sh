#!/usr/bin/env bash
# 앱이 켜졌는지 확인한다: /health가 200이고 기대한 상태인지. CI(11-5a)와 서버 배포(11-5c)가 같이 쓴다.
#
# Usage: deploy/smoke.sh <base url> [expected llm]
#   deploy/smoke.sh http://localhost:8000 error   CI: 가짜 OpenAI 키라 llm은 error여야 한다
#   deploy/smoke.sh https://citedfinance.com ok   배포 후: 진짜 키라 ok여야 한다
#
# 앱은 켜질 때 임베딩 모델과 Milvus를 불러와서 30~60초 걸린다: 최대 WAIT초까지 5초마다 다시 본다.
set -euo pipefail

BASE="${1:?base url}"
EXPECT_LLM="${2:-ok}"
WAIT="${WAIT:-180}"

deadline=$((SECONDS + WAIT))
until body=$(curl -fsS --max-time 5 "$BASE/health" 2>/dev/null); do
  if (( SECONDS >= deadline )); then
    echo "smoke: $BASE/health did not answer 200 within ${WAIT}s" >&2
    exit 1
  fi
  sleep 5
done

echo "smoke: $body"
python3 - "$body" "$EXPECT_LLM" <<'PY'
import json, sys
health, expect = json.loads(sys.argv[1]), sys.argv[2]
problems = []
if health.get("status") != "ok":
    problems.append(f"status is {health.get('status')!r}")
if health.get("llm") != expect:
    problems.append(f"llm is {health.get('llm')!r}, expected {expect!r}")
if problems:
    sys.exit("smoke: " + "; ".join(problems))
print("smoke: ok")
PY
