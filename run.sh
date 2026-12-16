#!/usr/bin/env bash
# Start Media Downloader on the LAN. Usage: ./run.sh [port]
set -e
cd "$(dirname "$0")"
PORT="${1:-8000}"
for t in ffmpeg node; do command -v "$t" >/dev/null || echo "warning: $t not found on PATH"; done
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
IP=$( (ipconfig getifaddr en0 || hostname -I | awk '{print $1}') 2>/dev/null || echo "<this-machine-ip>")
echo "Open on your phone: http://$IP:$PORT"
exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
