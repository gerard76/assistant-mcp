#!/usr/bin/env bash
# Installs Gerard's assistant MCP server on an Ubuntu/Debian server.
# Run as root:  curl -fsSL https://raw.githubusercontent.com/gerard76/assistant-mcp/main/install.sh | bash
# Safe to run again (updates code, keeps config).
set -euo pipefail

REPO="${REPO:-https://github.com/gerard76/assistant-mcp.git}"
APP_DIR=/opt/assistant-mcp
ENV_FILE=/etc/assistant-mcp.env
SVC_USER=assistant
PORT=8000

[ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }

echo "==> Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git curl jq python3 python3-venv python3-pip ruby-full build-essential >/dev/null

echo "==> User '$SVC_USER' (full sudo, as agreed)"
id "$SVC_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$SVC_USER"
echo "$SVC_USER ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-assistant
chmod 440 /etc/sudoers.d/90-assistant

echo "==> Code in $APP_DIR"
if [ -d "$APP_DIR/.git" ]; then git -C "$APP_DIR" pull -q; else git clone -q "$REPO" "$APP_DIR"; fi
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

echo "==> Tailscale"
command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
if ! tailscale status >/dev/null 2>&1; then
  if [ -n "${TS_AUTHKEY:-}" ]; then
    tailscale up --authkey "$TS_AUTHKEY" --hostname assistant
  else
    echo "    Log this server into your tailnet (open the link that follows):"
    tailscale up --hostname assistant
  fi
fi
TS_NAME="$(tailscale status --json | jq -r .Self.DNSName | sed 's/\.$//')"
BASE_URL="https://$TS_NAME"

echo "==> Config $ENV_FILE"
if [ ! -f "$ENV_FILE" ]; then
  cat > "$ENV_FILE" <<EOF
# --- fill these in, then: systemctl restart assistant-mcp
GITHUB_CLIENT_ID=
GITHUB_CLIENT_SECRET=
HA_TOKEN=

# --- set by install.sh
ALLOWED_GITHUB_LOGIN=gerard76
BASE_URL=$BASE_URL
HA_URL=http://odroid:8123
JWT_SIGNING_KEY=$(openssl rand -hex 32)
WORKDIR=/home/$SVC_USER
PORT=$PORT
EOF
  chmod 600 "$ENV_FILE"
fi

echo "==> systemd service"
cat > /etc/systemd/system/assistant-mcp.service <<EOF
[Unit]
Description=Gerard's assistant MCP server
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=$SVC_USER
WorkingDirectory=/home/$SVC_USER
EnvironmentFile=$ENV_FILE
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable -q assistant-mcp

echo "==> Funnel (public HTTPS -> 127.0.0.1:$PORT)"
tailscale funnel --bg "$PORT" || echo "    !! Funnel failed: allow Funnel for this node in the Tailscale admin (Access controls > nodeAttrs 'funnel')."

if grep -q '^GITHUB_CLIENT_ID=$' "$ENV_FILE"; then
  cat <<EOF

==================================================================
Almost done. Two things to fill in:

1. Create a GitHub OAuth App: https://github.com/settings/applications/new
     Application name:            Assistant
     Homepage URL:                $BASE_URL
     Authorization callback URL:  $BASE_URL/auth/callback
   Then 'Generate a new client secret'.

2. Edit $ENV_FILE  (nano $ENV_FILE) and fill in:
     GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, HA_TOKEN

Then:  systemctl restart assistant-mcp
MCP URL for Claude:  $BASE_URL/mcp
==================================================================
EOF
else
  systemctl restart assistant-mcp
  echo "Updated and restarted. MCP URL: $BASE_URL/mcp"
fi
