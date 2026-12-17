#!/usr/bin/env bash
set -euo pipefail

BASE="${BASE:-http://localhost:8080}"
TOKEN="${TOKEN:-tok-zhangsan}"
MANAGER_TOKEN="${MANAGER_TOKEN:-tok-wanghai}"
KEY="smoke-$(date +%s)"
MONTH="${MONTH:-2026-12}"

# 选一个当月未被占用且为工作日的日期，保证脚本可重复运行（不会因重叠校验返回 409）
BUSY=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/api/leave-requests" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print(' '.join(i['startDate'] for i in d.get('items',[])))")
SMOKE_DATE=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/api/dev/calendar?month=$MONTH" \
  | python3 -c "
import sys, json
busy = set('''$BUSY'''.split())
for day in json.load(sys.stdin):
    if day['workday'] and day['date'] not in busy:
        print(day['date']); break
")
if [ -z "$SMOKE_DATE" ]; then
  echo "当月无空闲工作日，请用 MONTH=YYYY-MM 指定其他月份" >&2
  exit 1
fi
echo "== 本次冒烟日期：$SMOKE_DATE =="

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
  -d "{\"type\":\"ANNUAL\",\"startDate\":\"$SMOKE_DATE\",\"startHalf\":\"AM\",\"endDate\":\"$SMOKE_DATE\",\"endHalf\":\"PM\",\"reason\":\"冒烟测试\"}")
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
  "$BASE/api/leave-stats?month=$MONTH&groupBy=department"
echo
echo "SMOKE OK"
