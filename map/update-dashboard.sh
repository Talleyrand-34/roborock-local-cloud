#!/bin/sh
# Point the Lovelace "Robot" dashboard at our own map entities.
#
# It runs inside the HAOS guest of VM 108 and is called after the image
# platform has been installed and Home Assistant has been restarted, so the
# entities exist and their ids can be read from the entity registry.
#
# The entity ids depend on the floor names ("Floor 1", "Floor 2"), so they are
# looked up instead of guessed. The map flag is taken from the entity's
# unique id, which the platform builds as <duid>_map_<flag>.
set -eu

GUEST=/mnt/data/supervisor/homeassistant
REGISTRY="$GUEST/.storage/core.entity_registry"
DASH="$GUEST/.storage/lovelace.robot"

# Wait for the entities to show up (Home Assistant needs a moment to restart).
i=0
while [ "$i" -lt 40 ]; do
    COUNT=$(jq '[.data.entities[] | select(.platform == "roborock_local")
               | select(.entity_id | startswith("image."))] | length' "$REGISTRY" 2>/dev/null || echo 0)
    [ "$COUNT" -ge 1 ] && break
    i=$((i + 1))
    sleep 10
done

echo "    found $(jq -r '[.data.entities[] | select(.platform == "roborock_local")
    | select(.entity_id | startswith("image."))] | length' "$REGISTRY" 2>/dev/null || echo 0) map entities"

# map flag -> entity id, taken from the unique id (<duid>_map_<flag>).
FLAGS=$(jq -r '
    .data.entities[]
    | select(.platform == "roborock_local")
    | select(.entity_id | startswith("image."))
    | .unique_id as $uid
    | ($uid | split("_map_") | .[1]) as $flag
    | "\($flag) \(.entity_id)"
' "$REGISTRY")

echo "$FLAGS" | while read -r FLAG ENTITY; do
    [ -z "$FLAG" ] && continue
    echo "      map $FLAG -> $ENTITY"
    jq --arg flag "$FLAG" --arg entity "$ENTITY" '
        .data.config |= walk(
            if type == "string"
            then (
                split("image.qrevo_2_pro_series_map_" + $flag)
                | join($entity)
                | split("image.qrevo_2_pro_local_map_" + $flag)
                | join($entity)
            )
            else . end
        )
    ' "$DASH" > /tmp/lovelace.robot.new
    mv /tmp/lovelace.robot.new "$DASH"
done

echo "    dashboard now points at:"
jq -r '[.. | strings | select(startswith("image."))] | unique[]' "$DASH"
