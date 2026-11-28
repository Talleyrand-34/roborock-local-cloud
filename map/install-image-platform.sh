#!/bin/sh
# Guest-side installer for the Roborock Local map image platform.
# It runs inside the HAOS guest (no SSH, and no python on the host - the
# interpreter only exists inside the `homeassistant` container, so the
# JSON is edited with jq).
#
# Usage: install-image-platform.sh <map-server-url>
set -eu

GUEST=/mnt/data/supervisor/homeassistant
COMP="$GUEST/custom_components/roborock_local"
MAP_SERVER="${1:?usage: install-image-platform.sh <map-server-url>}"

echo "    installing image.py"
cp /tmp/roborock-local/image.py "$COMP/image.py"
chmod 644 "$COMP/image.py"

echo "    registering the image platform"
if grep -q '"image"' "$COMP/__init__.py"; then
    echo "      already registered"
else
    sed -i 's/^PLATFORMS = \[/PLATFORMS = ["image", /' "$COMP/__init__.py"
    echo "      registered"
fi

echo "    setting the map_server option"
ENTRIES="$GUEST/.storage/core.config_entries"
jq --arg server "$MAP_SERVER" '
    (.data.entries[] | select(.domain == "roborock_local")) |= (.options = ((.options // {}) + {"map_server": $server}))
' "$ENTRIES" > /tmp/core.config_entries.new
mv /tmp/core.config_entries.new "$ENTRIES"

echo "    restarting Home Assistant"
ha core restart
