#!/bin/sh
set -eu
if [ -n "${PUBLIC_ORIGIN:-}" ]; then
  set -- --origin "$PUBLIC_ORIGIN" --proxy "${AUTOSIGN_TRUSTED_PROXY:-}"
else
  set -- --private-port 18080 --proxy "${AUTOSIGN_TRUSTED_PROXY:-}"
fi
exec python -B -m autosign --directory /work/db --database autosign019.sqlite \
  --host 0.0.0.0 --port 8000 "$@" --novnc-dir "${NOVNC_DIR:-/opt/novnc}"
