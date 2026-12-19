#!/bin/bash

# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Andexor Network, Inc.
# Author: Ed Jenkins <ed@andexor.net>

# Applies the D1 migrations in migrations/ that the database has not had yet. Wrangler records
# each applied migration in the database's d1_migrations table, so this is safe to run again.
#
#   production  the DB binding in d1_databases
#   preview     the DB binding in the previews block (the shared preview database)
#
# CI runs this before every deploy. Needs CLOUDFLARE_API_TOKEN with D1 Edit, or a Wrangler login.
#
# Usage: ./migrate.sh production|preview

set -euo pipefail

cd "$(dirname "$0")"

WRANGLER_FILE=wrangler.jsonc

case "${1:-}" in
    production)
        uv run pywrangler d1 migrations apply DB --remote
        ;;
    preview)
        # Wrangler migrates only databases in top-level d1_databases, so the preview binding goes
        # into a config of its own, next to this one so that migrations/ resolves the same way.
        CONFIG=.wrangler-preview-migrations.json
        trap 'rm -f "${CONFIG}"' EXIT
        jq '{name: .name, d1_databases: [.previews.d1_databases[] | select(.binding == "DB")]}' \
            "${WRANGLER_FILE}" > "${CONFIG}"
        jq -e '.d1_databases | length == 1' "${CONFIG}" > /dev/null || {
            echo "error: no DB binding in the previews block of ${WRANGLER_FILE}" >&2
            exit 1
        }
        uv run pywrangler d1 migrations apply DB --remote --config "${CONFIG}"
        ;;
    *)
        echo "usage: $0 production|preview" >&2
        exit 1
        ;;
esac
