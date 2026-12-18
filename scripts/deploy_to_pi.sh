#!/usr/bin/env bash
set -e

PI_USER="${PI_USER:-pi}"
PI_HOST="${PI_HOST:-trading212-pi.local}"
REMOTE_DIR="${PI_REMOTE_DIR:-/home/${PI_USER}/leveraged-etp-engine}"

# Auto-discover reachable Raspberry Pi host if none provided
if [ -n "$1" ]; then
    PI_DEST="$1"
else
    echo "🔍 Probing for active Raspberry Pi host on local network..."
    if [ -n "${PI_HOSTS:-}" ]; then
        read -r -a CANDIDATES <<< "$PI_HOSTS"
    else
        CANDIDATES=("${PI_USER}@${PI_HOST}" "trading212-pi.local" "trading212-pi")
    fi
    FOUND=""
    for cand in "${CANDIDATES[@]}"; do
        if ssh -o ConnectTimeout=2 -o StrictHostKeyChecking=no "$cand" "true" 2>/dev/null; then
            FOUND="$cand"
            echo "✅ Reachable host detected: $FOUND"
            break
        fi
    done
    if [ -z "$FOUND" ]; then
        echo "❌ Error: Could not connect to any Raspberry Pi host (${CANDIDATES[*]})."
        echo "Please specify host manually: ./scripts/deploy_to_pi.sh user@<HOST_OR_IP>"
        echo "Or export PI_HOSTS=\"user@host1 user@host2\""
        exit 1
    fi
    PI_DEST="$FOUND"
fi

echo "========================================================"
echo "🚀 Deploying to Raspberry Pi ($PI_DEST)..."
echo "========================================================"

# 1. Create remote directory if missing
ssh "$PI_DEST" "mkdir -p '$REMOTE_DIR'"

# 2. Sync .env credentials and risk settings to Pi
echo "Syncing .env configuration to Pi..."
scp .env "$PI_DEST:$REMOTE_DIR/.env"

# 3. Sync active_trades.json only if remote does not exist
if ssh "$PI_DEST" "[ ! -f '$REMOTE_DIR/active_trades.json' ]"; then
  echo "Seeding initial active_trades.json to Pi..."
  scp active_trades.json "$PI_DEST:$REMOTE_DIR/active_trades.json"
else
  echo "Preserving live active_trades.json on Pi (not overwriting runtime positions)..."
fi

# 4. Sync application code (excluding runtime state, logs, and git)
echo "Syncing code files..."
rsync -avz --delete \
  --exclude '.git' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '.DS_Store' \
  --exclude 'active_trades.json' \
  --exclude 'active_trades.json*' \
  --exclude 'trades.jsonl' \
  --exclude 'notifications.jsonl' \
  --exclude '*.log' \
  --exclude '.env' \
  --exclude 'venv' \
  --exclude '.t212_rate_limit.json' \
  --exclude 'data/' \
  --exclude '*.halted' \
  --exclude 'config_overrides.json' \
  --exclude 'dynamic_parameters.json' \
  --exclude 'config_epochs.jsonl' \
  --exclude 'audit_history.jsonl' \
  --exclude 'funnel_state.json' \
  --exclude '.dashboard_token' \
  ./ "$PI_DEST:$REMOTE_DIR/"

# 5. Make scripts executable on Pi
ssh "$PI_DEST" "chmod +x '$REMOTE_DIR'/scripts/*.sh"

# 6. Run setup or restart service
ssh "$PI_DEST" "bash -s" -- "$REMOTE_DIR" "$PI_USER" << 'EOF'
  set -e
  REMOTE_DIR="$1"
  SERVICE_USER="${2:-$(id -un)}"
  cd "$REMOTE_DIR"
  if [ ! -d "venv" ] || [ ! -f "/etc/systemd/system/trading-bot.service" ]; then
      PI_USER="$SERVICE_USER" APP_DIR="$REMOTE_DIR" ./scripts/setup_pi.sh
  else
      echo "Updating Python dependencies..."
      ./venv/bin/pip install -r trading_system/requirements.txt
      echo "Updating systemd service configuration..."
      sed \
        -e "s|^User=.*|User=${SERVICE_USER}|" \
        -e "s|/home/pi/leveraged-etp-engine|${REMOTE_DIR}|g" \
        scripts/trading-bot.service | sudo tee /etc/systemd/system/trading-bot.service >/dev/null
      sudo systemctl daemon-reload
      echo "Restarting trading-bot service..."
      sudo systemctl restart trading-bot
      sleep 4
      sudo systemctl status trading-bot --no-pager
      echo "Verifying dashboard HTTP server on port 8080..."
      curl -s -I http://localhost:8080/ | head -n 1 || echo "Dashboard warming up..."
  fi
EOF

echo "========================================================"
echo "🎉 Deployment Successful!"
DASH_HOST=$(echo "$PI_DEST" | sed 's/.*@//')
echo "Direct Host URL:             http://${DASH_HOST}:8080"
echo "mDNS Local URL:              http://${PI_HOST}:8080"
echo "========================================================"
