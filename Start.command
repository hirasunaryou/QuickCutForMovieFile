#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -x App/.venv/bin/python ]; then
    exec App/.venv/bin/python -m App.launcher "$@"
fi
exec python3 -m App.launcher "$@"
