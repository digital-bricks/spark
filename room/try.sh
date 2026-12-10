#!/bin/sh
# Try the lesson room with a phone, in one command. Options: room/try.sh --help
cd "$(dirname "$0")/.." && exec python3 -u room/try.py "$@"
