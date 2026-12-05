#!/bin/bash

SCRIPT_DIR=$(dirname "$0")
cd "$SCRIPT_DIR"

export PYTHONPATH="$PWD:$PYTHONPATH"

echo "[INFO] Launching AODLF Server from: $PWD"
echo "[INFO] Open http://127.0.0.1:22489 in your browser once started."
python main.py "$@"
EXIT_CODE=$?

if [ $EXIT_CODE -ne 0 ]; then
    echo ""
    echo "[ERROR] Server crashed or failed to start!"
else
    echo ""
    echo "[SUCCESS] Server exited normally."
fi

read -p "Press Enter to continue..."
