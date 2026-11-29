#!/usr/bin/env bash
#
# Creates a hygiene server reboot change request.
# Usage: ./createchange.sh [BASE_URL]
#   BASE_URL defaults to $BASE_URL env var, else http://127.0.0.1:8000
#
set -uo pipefail

BASE_URL="${1:-${BASE_URL:-http://127.0.0.1:8000}}"
URI="$BASE_URL/changes"

command -v curl >/dev/null 2>&1 || { echo "ERROR: curl is required" >&2; exit 1; }

read -r -d '' BODY <<'EOF'
{
  "CHANGETYPE1": "NORMAL",
  "CHANGETYPE2": "BAU",
  "CHANGETYPE3": "MAINTENENACE",
  "CHANGE_CATEGORY": "INFRASTRUCTURE",
  "CHANGEIMPACT": "LOW",
  "CHANGESUMMARY": "Automated hygiene server reboots change",
  "CHANGEDESCRIPTION": "Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days",
  "SCHEDULESTARTDATETIME": "2026-12-03 08:30:00",
  "SCHEDULEENDDATETIME": "2026-12-03 20:30:00",
  "UATSIGNOFF": "NO",
  "REGRESSIONSIGNOFF": "NO",
  "PERFORMANCESIGNOFF": "NO",
  "ROLLBACKSIGNOFF": "NO",
  "UATNAJUSTIFICATION": "Restart Servers/Services",
  "REGRESSIONNAJUSTIFICATION": "Restart Servers/Services",
  "PERFORMANCENAJUSTIFICATION": "Restart Servers/Services",
  "ROLLBACKNAJUSTIFICATION": "Restart Servers/Services",
  "IMPLEMENTATIONPLAN": "Automated hygiene server reboots change to reboot servers which are not restart for more than 120 days",
  "POSTIMPLEMENTATIONVALIDATIONPLAN": "Once reboot is completed check servers are reachable and check uptime -s and ensure netprobes are up",
  "ROLLBACKPLAN": "NA",
  "POSTROLLBACKVALIDATIONPLAN": "NA",
  "SERVERLIST": "ukserver01,ukserver02",
  "IMPACTED_COUNTRY": ["UNITED KINGDOM"],
  "ENVIRONMENT": "PRODUCTION",
  "STATUS": "DRAFT"
}
EOF

# Pretty-print JSON when jq is available, otherwise print raw
print_json() {
    if command -v jq >/dev/null 2>&1; then
        jq . 2>/dev/null || cat
    else
        cat
    fi
    echo
}

RESPONSE_FILE="$(mktemp)"
trap 'rm -f "$RESPONSE_FILE"' EXIT

# Equivalent of try { Invoke-RestMethod } catch { ... }
HTTP_CODE="$(curl -sS -o "$RESPONSE_FILE" -w '%{http_code}' \
    -X POST "$URI" \
    -H 'accept: */*' \
    -H 'Content-Type: application/json' \
    --data "$BODY")"
CURL_RC=$?

if [[ $CURL_RC -ne 0 ]]; then
    echo "ERROR: Request failed: curl exit code $CURL_RC (could not reach $URI)" >&2
    exit 1
fi

if [[ "$HTTP_CODE" -lt 200 || "$HTTP_CODE" -ge 300 ]]; then
    echo "ERROR: Request failed: HTTP $HTTP_CODE" >&2
    [[ -s "$RESPONSE_FILE" ]] && print_json < "$RESPONSE_FILE" >&2
    exit 1
fi

print_json < "$RESPONSE_FILE"