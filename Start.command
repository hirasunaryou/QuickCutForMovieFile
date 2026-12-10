#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
.venv/bin/python -c 'import sys, tkinter; sys.exit("QuickCut requires Python 3.10 or later") if sys.version_info < (3, 10) else None'
if [ ! -f .venv/quickcut-1.4.ready ]; then
    .venv/bin/python -m pip install -r requirements.txt
    touch .venv/quickcut-1.4.ready
fi
exec .venv/bin/python quickcut.py "$@"
