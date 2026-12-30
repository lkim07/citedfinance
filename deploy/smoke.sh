#!/usr/bin/env bash
# Check that the app is up: /health returns 200 with the expected state. Shared by CI (11-5a) and server deploys (11-5c).
#
# Usage: deploy/smoke.sh <base url> [expected llm]
#   deploy/smoke.sh http://localhost:8000 error   CI: with a fake OpenAI key, llm must be error
#   deploy/smoke.sh https://citedfinance.com ok   after deploy: with the real key, it must be ok
#
# At startup the app loads the embedding model and Milvus, taking 30-60 seconds: retry every 5 seconds for up to WAIT seconds.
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
