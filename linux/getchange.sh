#!/usr/bin/env bash
#
# Usage: ./change_workflow.sh <CHANGE_NUMBER> [BASE_URL]
#   CHANGE_NUMBER  e.g. CHG0000001 (must match ^CHG[0-9]{7}$)
#   BASE_URL       defaults to $BASE_URL env var, else http://127.0.0.1:8000
#
set -euo pipefail

usage() {
    echo "Usage: $0 <CHANGE_NUMBER> [BASE_URL]" >&2
    echo "  CHANGE_NUMBER  Change number, e.g. CHG0000001" >&2
    exit 1
}

[[ $# -ge 1 ]] || usage

CHANGE_NUMBER="$1"
BASE_URL="${2:-${BASE_URL:-http://127.0.0.1:8000}}"

if [[ ! "$CHANGE_NUMBER" =~ ^CHG[0-9]{7}$ ]]; then
    echo "ERROR: Invalid change number '$CHANGE_NUMBER'. Expected format: CHG followed by 7 digits (e.g. CHG0000001)" >&2
    exit 1
fi

command -v curl >/dev/null 2>&1 || { echo "ERROR: curl is required" >&2; exit 1; }

CHANGE_URI="$BASE_URL/changes/$CHANGE_NUMBER"
STATUS_URI="$CHANGE_URI/status"

# Build a compact JSON body; uses jq for safe escaping when available
build_body() {
    local status="$1" comment="$2"
    if command -v jq >/dev/null 2>&1; then
        jq -nc --arg s "$status" --arg c "$comment" '{STATUS: $s, COMMENT: $c}'
    else
        printf '{"STATUS":"%s","COMMENT":"%s"}' "$status" "$comment"
    fi
}

# Pretty-print JSON responses when jq is present, otherwise print raw
print_response() {
    if command -v jq >/dev/null 2>&1; then
        jq . 2>/dev/null || cat
    else
        cat
    fi
    echo
}

# --fail-with-body: exit non-zero on HTTP 4xx/5xx (like Invoke-RestMethod) but still show the error body
get_change() {
    curl -sS --fail-with-body -X GET "$CHANGE_URI" \
        -H 'accept: */*' | print_response
}

set_change_status() {
    local status="$1" comment="$2"
    curl -sS --fail-with-body -X PATCH "$STATUS_URI" \
        -H 'accept: */*' \
        -H 'Content-Type: application/json' \
        -d "$(build_body "$status" "$comment")" | print_response
}

echo "[TASK 1] FETCH CHANGE DETAILS ($CHANGE_NUMBER)"
get_change

echo "[TASK 2] CHANGE STATUS FROM DRAFT TO SUBMITTED"
set_change_status 'SUBMITTED' 'Ready for review'

echo "[TASK 3] CHANGE STATUS FROM SUBMITTED TO APPROVED"
set_change_status 'APPROVED' 'Approved Changes'

echo "[TASK 4] CHANGE STATUS FROM APPROVED TO SCHEDULED"
set_change_status 'SCHEDULED' 'Post Approval System moved to Scheduled status'

echo "[TASK 5] CHANGE STATUS FROM SCHEDULED TO IMPLEMENT"
set_change_status 'IMPLEMENT' 'Change request available for implementation'