#!/usr/bin/env bash
set -euo pipefail

BASE="${BASE:-http://localhost:8080}"
TOKEN="${TOKEN:-tok-zhangsan}"
MANAGER_TOKEN="${MANAGER_TOKEN:-tok-wanghai}"
KEY="smoke-$(date +%s)"

echo "== health =="
curl -fsS "$BASE/api/health"

echo
echo "== me =="
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/api/me"

echo
echo "== preview =="
curl -fsS -X POST "$BASE/api/leave-requests/preview" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"type":"ANNUAL","startDate":"2026-10-09","startHalf":"PM","endDate":"2026-10-12","endHalf":"AM"}'

echo
echo "== submit =="
SUBMIT=$(curl -fsS -X POST "$BASE/api/leave-requests" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -H "Idempotency-Key: $KEY" \
  -d '{"type":"ANNUAL","startDate":"2026-11-02","startHalf":"AM","endDate":"2026-11-02","endHalf":"PM","reason":"冒烟测试"}')
echo "$SUBMIT"
ID=$(printf '%s' "$SUBMIT" | sed -n 's/.*"id":\([0-9]*\).*/\1/p')

echo
echo "== approve =="
if [ -n "$ID" ]; then
  curl -fsS -X POST "$BASE/api/leave-requests/$ID/approve" \
    -H "Authorization: Bearer $MANAGER_TOKEN" -H "Content-Type: application/json" \
    -d '{"comment":"冒烟通过"}'
else
  echo "skip approve: request id not parsed"
fi

echo
echo "== stats =="
curl -fsS -H "Authorization: Bearer $MANAGER_TOKEN" \
  "$BASE/api/leave-stats?month=2026-11&groupBy=department"
echo
echo "SMOKE OK"
