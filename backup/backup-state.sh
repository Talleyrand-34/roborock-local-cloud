#!/bin/sh
# Back up the state of the Roborock stack.
#
# WHAT IS IN HERE
#   The state is small but it is the difference between "the robot comes
#   back" and "the robot has to be re-onboarded by hand":
#
#     data/state/device_key_state.json   the recovered RSA public key of the
#                                         robot. Without it the stack cannot
#                                         answer the bootstrap, and the robot
#                                         has to be paired again -- with the
#                                         dock buttons held down.
#     data/runtime/web_api_inventory.json the device model, the rooms and the
#                                         schedules
#     data/runtime/runtime_credentials.json  the per-device MQTT credentials
#     config.toml                         the admin hash, the session secret and
#                                         the protocol PIN hash
#     /opt/roborock-cloud/*.txt           the dashboard password and the PIN
#
# WHAT IS NOT IN HERE
#   The logs and the traces. They are big, they grow on their own and they
#   are not worth restoring.
#
# Usage: backup-state.sh [destination]      (default /opt/roborock-cloud/backups)
set -eu

DEST="${1:-/opt/roborock-cloud/backups}"
STACK=/opt/local_roborock_server
KEEP=14
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$DEST/stack-state-$STAMP.tar.gz"

mkdir -p "$DEST"
chmod 700 "$DEST"

FILES=""
for f in \
    "$STACK/data/state" \
    "$STACK/data/runtime/web_api_inventory.json" \
    "$STACK/data/runtime/runtime_credentials.json" \
    "$STACK/config.toml" \
    /opt/roborock-cloud/admin-password.txt \
    /opt/roborock-cloud/protocol-pin.txt \
    /opt/roborock-cloud/protocol-login-email.txt \
    /opt/roborock-cloud/map-config.json
do
    [ -e "$f" ] && FILES="$FILES $f"
done

if [ -z "$FILES" ]; then
    echo "nothing to back up" >&2
    exit 1
fi

# shellcheck disable=SC2086
tar -czf "$OUT" $FILES
chmod 600 "$OUT"

# Keep the last N.
ls -1t "$DEST"/stack-state-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    echo "removing the old backup $old"
    rm -f "$old"
done

echo "wrote $OUT ($(du -h "$OUT" | cut -f1))"
echo "restore with: tar -xzf $OUT -C /"
