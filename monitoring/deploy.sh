#!/bin/sh
# Deploy the roborock exporter on the monitoring host.
#
# The exporter is stdlib-only, so it needs nothing but python3: it copies
# itself, installs the unit and starts it. The metrics are served on :9995
# and scraped from there by Alloy (or Prometheus).
#
# Usage: deploy.sh <host> [ssh-key]
set -eu

HOST="${1:?usage: deploy.sh <host> [ssh-key]}"
KEY="${2:-$HOME/.ssh/localinfra}"
HERE="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
PORT=9995

echo "==> copying the exporter and its unit"
scp -i "$KEY" "$HERE/collector.py" "root@$HOST:/usr/local/bin/roborock-collector.py"
scp -i "$KEY" "$HERE/roborock-exporter.service" "root@$HOST:/etc/systemd/system/roborock-exporter.service"

echo "==> starting it"
ssh -i "$KEY" "root@$HOST" "chmod 755 /usr/local/bin/roborock-collector.py
systemctl daemon-reload
systemctl enable roborock-exporter.service
# restart, not 'enable --now': the service is already running, and
# 'enable --now' would not pick up the new collector.
systemctl restart roborock-exporter.service
sleep 5
systemctl is-active roborock-exporter.service"

echo "==> the first collection"
# Ask the running service, not the script: the unit may carry the names
# of your stack and your map server in its environment.
ssh -i "$KEY" "root@$HOST" "curl -s --max-time 30 http://127.0.0.1:$PORT/metrics | grep -v '^#' | head -12"

echo "==> done. The metrics are on http://$HOST:$PORT/metrics"
echo "    add the scrape to the alloy config:"
echo "      prometheus.scrape \"roborock\" { targets = [\"$HOST:$PORT\"] }"
