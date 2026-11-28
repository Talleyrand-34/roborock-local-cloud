#!/bin/sh
# Deploy the map image platform into the Roborock Local custom component.
#
# The custom component lives only in the Home Assistant configuration
# directory of the HAOS VM. HAOS has no SSH, so everything goes through the
# QEMU guest agent with `qm guest exec` on the Proxmox host.
#
# The platform file itself is kept in this repository next to the map server
# it belongs to, because the custom component is not tracked here.
#
# Usage: deploy-ha-image-platform.sh <ssh-key> <pve-host> <map-server-url> [vm-id]

set -eu

KEY="${1:?usage: deploy-ha-image-platform.sh <ssh-key> <pve-host> <map-server-url> [vm-id]}"
HOST="${2:?usage: deploy-ha-image-platform.sh <ssh-key> <pve-host> <map-server-url> [vm-id]}"
MAP_SERVER="${3:?usage: deploy-ha-image-platform.sh <ssh-key> <pve-host> <map-server-url> [vm-id]}"
VMID="${4:-108}"
HERE="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"

PAYLOAD="$(mktemp -d)"
trap 'rm -rf "$PAYLOAD"' EXIT
mkdir -p "$PAYLOAD/roborock-local"
cp "$HERE/ha-image-platform.py" "$PAYLOAD/roborock-local/image.py"
cp "$HERE/install-image-platform.sh" "$PAYLOAD/roborock-local/install.sh"
cp "$HERE/update-dashboard.sh" "$PAYLOAD/roborock-local/update-dashboard.sh"
tar -czf "$PAYLOAD/payload.tar.gz" -C "$PAYLOAD" roborock-local
B64="$(base64 -w0 < "$PAYLOAD/payload.tar.gz")"

echo "==> copying the platform to $HOST and installing it in the HAOS guest"
ssh -i "$KEY" "root@$HOST" \
    "qm guest exec $VMID --timeout 300 -- /bin/sh -c 'printf %s $B64 | base64 -d | tar xzf - -C /tmp && sh /tmp/roborock-local/install.sh $MAP_SERVER'"

echo "==> pointing the dashboard at our own map entities"
ssh -i "$KEY" "root@$HOST" \
    "qm guest exec $VMID --timeout 600 -- /bin/sh -c 'sh /tmp/roborock-local/update-dashboard.sh'"
