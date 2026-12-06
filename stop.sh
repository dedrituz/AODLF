#!/bin/bash
SCRIPT_DIR=$(dirname "$0")
cd "$SCRIPT_DIR" || exit 1
export PYTHONPATH="$PWD:$PYTHONPATH"
python main.py stop "$@"
