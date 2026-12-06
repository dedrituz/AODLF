#!/bin/bash

SCRIPT_DIR=$(dirname "$0")
cd "$SCRIPT_DIR" || exit 1

export PYTHONPATH="$PWD:$PYTHONPATH"

SKIP_PAUSE=0
for arg in "$@"; do
    case "$arg" in
        -d|--detach|stop|status|logs)
            SKIP_PAUSE=1
            ;;
    esac
done

echo "[INFO] Launching AODLF Server from: $PWD"
python main.py "$@"
EXIT_CODE=$?

if [ $EXIT_CODE -ne 0 ]; then
    echo ""
    echo "[ERROR] Server exited with error code $EXIT_CODE."
    if [ "$SKIP_PAUSE" -eq 0 ]; then
        read -p "Press Enter to continue..."
    fi
else
    if [ "$SKIP_PAUSE" -eq 0 ]; then
        echo ""
        echo "[SUCCESS] Server exited normally."
        read -p "Press Enter to continue..."
    fi
fi

exit $EXIT_CODE
