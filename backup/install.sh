#!/bin/sh
# Install the state backup on the stack host.
#
# Usage: install.sh <host> [ssh-key]
set -eu

HOST="${1:?usage: install.sh <host> [ssh-key]}"
KEY="${2:-$HOME/.ssh/localinfra}"
HERE="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"

echo "==> copying the backup script"
scp -i "$KEY" "$HERE/backup-state.sh" "root@$HOST:/usr/local/bin/roborock-backup-state.sh"
scp -i "$KEY" "$HERE/roborock-backup-state.service" "root@$HOST:/etc/systemd/system/roborock-backup-state.service"
scp -i "$KEY" "$HERE/roborock-backup-state.timer" "root@$HOST:/etc/systemd/system/roborock-backup-state.timer"

echo "==> enabling the timer"
ssh -i "$KEY" "root@$HOST" "chmod 755 /usr/local/bin/roborock-backup-state.sh
mkdir -p /opt/roborock-cloud/backups && chmod 700 /opt/roborock-cloud/backups
systemctl daemon-reload
systemctl enable --now roborock-backup-state.timer
systemctl start roborock-backup-state.service
systemctl is-active roborock-backup-state.timer
ls -la /opt/roborock-cloud/backups/"

echo "==> done. The timer runs at 04:30 and keeps 14 archives."
