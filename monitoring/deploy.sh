#!/bin/sh
# Deploy the roborock exporter on the monitoring host.
#
# The exporter is stdlib-only, so it needs nothing but python3: it copies
# itself, writes a unit and starts it. The metrics are served on :9996 and
# scraped from there by Alloy.
#
# Usage: deploy.sh <host> [ssh-key]
set -eu

HOST="${1:?usage: deploy.sh <host> [ssh-key]}"
KEY="${2:-$HOME/.ssh/localinfra}"
HERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PORT=9995

echo "==> copying the collector"
scp -i "$KEY" "$HERE/collector.py" "root@$HOST:/usr/local/bin/roborock-collector.py"
ssh -i "$KEY" "root@$HOST" "chmod 755 /usr/local/bin/roborock-collector.py"

echo "==> the unit"
ssh -i "$KEY" "root@$HOST" "cat > /etc/systemd/system/roborock-exporter.service <<UNIT
[Unit]
Description=Roborock exporter - the vacuum's own cloud as Prometheus metrics
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/roborock-collector.py --listen 0.0.0.0:$PORT
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
# Nothing is written: the exporter only serves /metrics. Do not add a
# ReadWritePaths entry for a directory under /run - it is a tmpfs, it is
# empty after every reboot, and a ReadWritePaths path that does not
# exist makes the unit fail with 226/NAMESPACE.

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable roborock-exporter.service
# restart, not "enable --now": the service is already running, and
# "enable --now" would not pick up the new collector.
systemctl restart roborock-exporter.service
sleep 5
systemctl is-active roborock-exporter.service"

echo "==> the first collection"
ssh -i "$KEY" "root@$HOST" "/usr/bin/python3 /usr/local/bin/roborock-collector.py --once | head -20"

echo "==> done. The metrics are on http://$HOST:$PORT/metrics"
echo "    add the scrape to the alloy config:"
echo "      prometheus.scrape \"roborock\" { targets = [\"$HOST:$PORT\"] }"
