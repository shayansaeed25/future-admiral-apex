#!/usr/bin/env bash
# Secure remote access: creates an access key (once), starts the terminal and a Cloudflare quick tunnel.
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src"
command -v cloudflared >/dev/null || { echo "Install cloudflared first: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"; exit 1; }
KEY="$(python3 -m unified token --save)"
echo; echo "  ACCESS KEY (enter it on your phone): $KEY"; echo
python3 -m unified serve &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT
sleep 4
cloudflared tunnel --url http://127.0.0.1:43123
