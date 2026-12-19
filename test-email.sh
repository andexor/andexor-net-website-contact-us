#!/bin/bash

# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Andexor Network, Inc.
# Author: Ed Jenkins

# Sends one test message straight through Cloudflare Email Sending, with the sender, recipient and
# subject prefix that the Worker uses in that environment. It is a real email. To see the email the
# Worker itself makes, submit the contact form on the preview.
#
# Usage:
#   ./test-email.sh production   EMAIL_FROM and EMAIL_TO from vars in wrangler.jsonc
#   ./test-email.sh preview      the same from previews.vars, with its EMAIL_SUBJECT_PREFIX
#
# Requires: curl, jq, and EMAIL_TEST_ACCOUNT_ID and EMAIL_TEST_API_TOKEN in .env (see .env.example).
# The names are not CLOUDFLARE_*: wrangler reads those from .env and would deploy with this token.
set -Eeuo pipefail
trap 'echo "FAILED: $0 stopped at line ${LINENO}" >&2' ERR
cd "$(dirname "$0")"

case "${1:-}" in
    production) VARS='.vars' ;;
    preview) VARS='.previews.vars' ;;
    *)
        echo "usage: $0 production|preview" >&2
        exit 2
        ;;
esac

if [[ -f .env ]]; then
    set -a
    . ./.env
    set +a
fi
: "${EMAIL_TEST_ACCOUNT_ID:?set it in .env}"
: "${EMAIL_TEST_API_TOKEN:?set it in .env}"

# "Name <address>" or a bare address, as the REST API's {address, name}.
PARTY='if test("<[^>]+>$") then capture("^\\s*(?<name>.*?)\\s*<(?<address>[^>]+)>$") | if .name == "" then {address} else . end else {address: .} end'
if ! FROM=$(jq -ec "${VARS}.EMAIL_FROM | select(. != null and . != \"\") | ${PARTY}" wrangler.jsonc); then
    echo "FAILED: EMAIL_FROM is not set in ${VARS} in wrangler.jsonc"
    exit 1
fi
if ! TO=$(jq -ec "${VARS}.EMAIL_TO | select(. != null and . != \"\") | ${PARTY}" wrangler.jsonc); then
    echo "FAILED: EMAIL_TO is not set in ${VARS} in wrangler.jsonc"
    exit 1
fi
PREFIX=$(jq -r "${VARS}.EMAIL_SUBJECT_PREFIX // \"\"" wrangler.jsonc)
SUBJECT="TEST from test-email.sh ($1)"
[[ -n "${PREFIX}" ]] && SUBJECT="${PREFIX}: ${SUBJECT}"

MESSAGE=$(jq -n --argjson to "${TO}" --argjson from "${FROM}" --arg subject "${SUBJECT}" \
    '{to: $to, from: $from, subject: $subject, text: "TEST: sent by test-email.sh, not by the contact form."}')
BODY=$(mktemp)
trap 'rm -f "${BODY}"' EXIT
if ! status=$(curl -sS -o "${BODY}" --write-out '%{http_code}' \
    "https://api.cloudflare.com/client/v4/accounts/${EMAIL_TEST_ACCOUNT_ID}/email/sending/send" \
    --header "Authorization: Bearer ${EMAIL_TEST_API_TOKEN}" \
    --header "Content-Type: application/json" \
    --data "${MESSAGE}"); then
    echo "FAILED: Cloudflare could not be reached"
    exit 1
fi
if [[ "${status}" -ge 400 ]]; then
    echo "FAILED: the send returned ${status}: $(cat "${BODY}")"
    exit 1
fi
echo "Sent: ${SUBJECT}"
cat "${BODY}"
echo
