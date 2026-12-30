#!/bin/sh
ROOT="$(cd "$(dirname "$0")" && pwd)"
python3 "$ROOT/m3u-server.py" > /tmp/m3u-http.log 2>&1 &
