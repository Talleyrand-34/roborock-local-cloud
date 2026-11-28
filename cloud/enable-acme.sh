#!/bin/sh
# Switch the stack to a certificate it renews itself.
#
# WHY
#   A certificate that is copied in by hand is a deadline: when it expires,
#   the robot rejects the chain (`tlsv1 alert unknown ca`), the vacuum goes
#   deaf, and the only way back is a re-onboarding with the dock buttons
#   held down. The stack can do the renewal itself with Cloudflare DNS-01.
#
# WHAT IT DOES
#   1. installs acme.sh at /opt/acme.sh (the server shells out to it)
#   2. puts the Cloudflare token where the server expects it, root only
#   3. rewrites the [tls] section of the stack's config.toml
#   4. restarts the stack and checks that the certificate was issued
#
# THE ISSUER MATTERS
#   `acme_server` picks the CA. Several firmwares reject some chains, and
#   the upstream default is ZeroSSL. Pick the one the model is *proven* with
#   -- the upstream compatibility reports say which:
#   server/docs/compatibility_reports.md
#
# Usage: enable-acme.sh <host> <base-domain> <email> <cloudflare-token-file>
#                          [acme-server] [stack-dir]
set -eu

HOST="${1:?usage: enable-acme.sh <host> <base-domain> <email> <token-file> [acme-server] [stack-dir]}"
BASE_DOMAIN="${2:?usage: enable-acme.sh <host> <base-domain> <email> <token-file> [acme-server] [stack-dir]}"
EMAIL="${3:?usage: enable-acme.sh <host> <base-domain> <email> <token-file> [acme-server] [stack-dir]}"
TOKEN_FILE="${4:?usage: enable-acme.sh <host> <base-domain> <email> <token-file> [acme-server] [stack-dir]}"
ACME_SERVER="${5:-letsencrypt}"
STACK_DIR="${6:-/opt/local_roborock_server}"
KEY="${KEY:-$HOME/.ssh/localinfra}"
TOKEN_DEST=/etc/roborock-cloud/cloudflare-token

echo "==> the token"
ssh -i "$KEY" "root@$HOST" "install -d -m 700 /etc/roborock-cloud"
scp -i "$KEY" "$TOKEN_FILE" "root@$HOST:$TOKEN_DEST"
ssh -i "$KEY" "root@$HOST" "chmod 600 $TOKEN_DEST"

echo "==> acme.sh"
ssh -i "$KEY" "root@$HOST" "test -x /opt/acme.sh/acme.sh || {
    curl -LsSf https://get.acme.sh | sh -s -- --home /opt/acme.sh --nocron
}
ls -la /opt/acme.sh/acme.sh"

echo "==> the config"
ssh -i "$KEY" "root@$HOST" "STACK_DIR='$STACK_DIR' BASE_DOMAIN='$BASE_DOMAIN' EMAIL='$EMAIL' ACME_SERVER='$ACME_SERVER' TOKEN_DEST='$TOKEN_DEST' python3 -" <<'PY'
import os
import re
import sys
from pathlib import Path

stack = Path(os.environ["STACK_DIR"])
path = stack / "config.toml"
text = path.read_text(encoding="utf-8")

section = f"""[tls]
mode = "cloudflare_acme"
base_domain = "{os.environ['BASE_DOMAIN']}"
email = "{os.environ['EMAIL']}"
cloudflare_token_file = "{os.environ['TOKEN_DEST']}"
acme_server = "{os.environ['ACME_SERVER']}"
renew_days_before = 30
renew_check_seconds = 43200

"""

new, count = re.subn(r"^\[tls\][^\[]*", section, text, count=1, flags=re.M)
if not count:
    new = text.rstrip() + "\n\n" + section
path.write_text(new, encoding="utf-8")
print("the [tls] section is now:")
for line in section.splitlines():
    print("   ", line)
PY

echo "==> restarting the stack"
ssh -i "$KEY" "root@$HOST" "systemctl restart roborock-local-server.service
sleep 20
systemctl is-active roborock-local-server.service
echo '--- the certificate ---'
openssl x509 -in $STACK_DIR/data/certs/fullchain.pem -noout -subject -issuer -dates"

echo "==> done. The stack renews the certificate itself now."
echo "    the renewal runs in the server's own loop; check it with:"
echo "      journalctl -u roborock-local-server.service | grep ACME"
