#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $# == 2 ]] || { printf 'OWNED_NATIVE_ARCHIVE_REFUSED arguments\n' >&2; exit 1; }
# All fixed native commands, ownership, phase limits and cleanup live in the
# source-bound host coordinator. The crypto client has no Docker socket/API.
exec python3 -I -B "$1/ci/backup-native-custom-archive/check-result.py" --host "$1" "$2"
