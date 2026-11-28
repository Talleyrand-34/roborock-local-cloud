#!/bin/sh
# Deploy the Roborock Local Server - our own cloud for the vacuum.
#
# This is the "self-hosted version of the vendor cloud": an HTTPS + MQTT stack
# that the robot can be re-onboarded onto, so it never talks to Roborock
# again.  See docs/decloud.md for the reasoning.
#
# Usage: deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>
#
#   stack-fqdn  must start with "api-" - the robot strips that prefix before
#                the name is sent to it, and the result has to fit in 32
#                characters.  "api-vacuum.example.com" -> "vacuum.example.com:555/".
#   cert.crt    the full chain for that name, publicly trusted.  The Qrevo 2
#                Pro (roborock.vacuum.a294) accepts Let's Encrypt.
#   cert.key    the matching private key.
#
# The script is idempotent: it can be re-run to update the certificate.
#
# The source of truth is the vendored copy next to this script
# (../server) - the upstream tree at a pinned commit.  That way the
# deployment is reproducible: upstream main moves, and it moved under us
# once.  If the vendored copy is not there, the upstream clone is used as a
# fallback, pinned to the same commit.
set -eu

HOST="${1:?usage: deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>}"
FQDN="${2:?usage: deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>}"
CERT="${3:?usage: deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>}"
KEY="${4:?usage: deploy-stack.sh <host> <stack-fqdn> <cert.crt> <cert.key>}"
REPO="https://github.com/Python-roborock/local_roborock_server.git"
PIN="1d437e2740f0dd379d67a316e1a5e0aefcc199e8"
DIR=/opt/local_roborock_server
VENDORED="$(cd "$(dirname "$0")/../server" 2>/dev/null && pwd || true)"

case "$FQDN" in
    api-*) ;;
    *) echo "the stack fqdn has to start with api- (got $FQDN)" >&2; exit 1 ;;
esac

# This script installs the stack on the machine it runs on: it writes
# /etc/systemd/system and restarts the service. The host argument says which
# machine you think you are on, and it stops you if you are not.
LOCAL="$(hostname -s 2>/dev/null || hostname)"
case "$HOST" in
    "$LOCAL" | localhost | 127.0.0.1) ;;
    *)
        echo "this script installs the stack on the machine it runs on" >&2
        echo "you asked for $HOST but this is $LOCAL" >&2
        echo "run it on $HOST, or copy the tree and the certificate there first" >&2
        exit 1
        ;;
esac

echo "==> fetching the stack"
if [ -n "${VENDORED:-}" ] && [ -d "$VENDORED/src/roborock_local_server" ]; then
    echo "    the vendored tree at $VENDORED (upstream $PIN)"
    mkdir -p "$DIR"
    # data/, secrets/, .venv/ and config.toml in $DIR are left alone.
    tar -C "$VENDORED" -cf - . | tar -C "$DIR" -xf -
elif [ ! -d "$DIR" ]; then
    git clone "$REPO" "$DIR"
    git -C "$DIR" checkout "$PIN"
else
    echo "    reusing the tree already in $DIR"
fi
command -v uv >/dev/null 2>&1 || {
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
}
(cd "$DIR" && uv sync)

echo "==> installing the certificate"
mkdir -p "$DIR/data/certs"
install -m 644 "$CERT" "$DIR/data/certs/fullchain.pem"
install -m 600 "$KEY" "$DIR/data/certs/privkey.pem"

echo "==> writing config.toml"
cd "$DIR"
ADMIN_PW="$(cat /opt/roborock-cloud/admin-password.txt)"
PIN="$(cat /opt/roborock-cloud/protocol-pin.txt)"
cat > config.toml <<TOML
[network]
stack_fqdn = "${FQDN}"
bind_host = "0.0.0.0"
https_port = 555
mqtt_tls_port = 8881
region = "eu"
timezone = "Europe/Madrid"

[broker]
mode = "embedded"
host = "127.0.0.1"
port = 18830
mosquitto_binary = "/usr/sbin/mosquitto"
enable_topic_bridge = true

[storage]
data_dir = "${DIR}/data"

[logging]
max_size_mb = 10
backup_count = 3

[tls]
mode = "provided"
cert_file = "${DIR}/data/certs/fullchain.pem"
key_file = "${DIR}/data/certs/privkey.pem"

[admin]
password_hash = "\$(uv run --no-sync roborock-local-server hash-password --password "\${ADMIN_PW}" | tail -1)"
session_secret = "\$(uv run --no-sync roborock-local-server generate-secret | tail -1)"
session_ttl_seconds = 86400
protocol_auth_enabled = true
new_connections_enabled = true
protocol_login_email = "\$(cat /opt/roborock-cloud/protocol-login-email.txt)"
protocol_login_pin_hash = "\$(uv run --no-sync roborock-local-server hash-password --password "\${PIN}" | tail -1)"

[turn]
mode = "disabled"
TOML
# the hashes above are command substitutions - evaluate them
ADMIN_HASH=$(uv run --no-sync roborock-local-server hash-password --password "$ADMIN_PW" | tail -1)
PIN_HASH=$(uv run --no-sync roborock-local-server hash-password --password "$PIN" | tail -1)
SECRET=$(uv run --no-sync roborock-local-server generate-secret | tail -1)
python3 - "$ADMIN_HASH" "$PIN_HASH" "$SECRET" <<'PY'
import re, sys
admin, pin, secret = sys.argv[1:4]
p = "/opt/local_roborock_server/config.toml"
s = open(p).read()
s = re.sub(r'^password_hash = ".*"$', f'password_hash = "{admin}"', s, flags=re.M)
s = re.sub(r'^protocol_login_pin_hash = ".*"$', f'protocol_login_pin_hash = "{pin}"', s, flags=re.M)
s = re.sub(r'^session_secret = ".*"$', f'session_secret = "{secret}"', s, flags=re.M)
open(p, "w").write(s)
PY

echo "==> the systemd unit"
cat > /etc/systemd/system/roborock-local-server.service <<UNIT
[Unit]
Description=Roborock Local Server - our own cloud for the vacuum
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${DIR}
ExecStart=${DIR}/.venv/bin/roborock-local-server serve
Restart=always
RestartSec=5
Environment=PATH=/usr/sbin:/usr/bin:/sbin:/bin

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now roborock-local-server.service
sleep 8
systemctl is-active roborock-local-server.service
ss -lntp | grep -E ":555|:8881"

echo "==> split-horizon DNS (add the record on the machine that runs the DNS):"
echo "    sudo python3 /tmp/pihole-add-record.py ${FQDN} <the-lan-ip-of-this-host>"
echo
echo "==> done. The admin dashboard is at https://${FQDN}:555/admin"
echo "    the admin password is in /opt/roborock-cloud/admin-password.txt"
