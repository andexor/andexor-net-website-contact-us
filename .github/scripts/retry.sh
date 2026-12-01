#!/bin/bash

# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Andexor Network, Inc.
# Author: Ed Jenkins <ed@andexor.net>

# Runs a command up to ATTEMPTS times, so a short Cloudflare API outage (HTTP 500, code 10500)
# does not fail a deploy. Only use it for commands that are safe to run again (a deploy is).
# A real error in the code fails every attempt, so it still fails the job, a little later.
#
# Usage: retry.sh ATTEMPTS DELAY_SECONDS COMMAND [ARGS...]

set -uo pipefail

ATTEMPTS="${1:?usage: retry.sh ATTEMPTS DELAY_SECONDS COMMAND [ARGS...]}"
DELAY="${2:?usage: retry.sh ATTEMPTS DELAY_SECONDS COMMAND [ARGS...]}"
shift 2
(($# > 0)) || { echo "::error::retry.sh: no command given"; exit 2; }

for ((i = 1; i <= ATTEMPTS; i++)); do
    "$@" && exit 0
    CODE=$?
    echo "::warning::attempt ${i}/${ATTEMPTS} of '$*' failed with exit code ${CODE}"
    if ((i < ATTEMPTS)); then
        sleep "${DELAY}"
    fi
done

echo "::error::'$*' failed after ${ATTEMPTS} attempts"
exit 1
