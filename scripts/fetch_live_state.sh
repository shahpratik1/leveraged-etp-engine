#!/usr/bin/env bash
set -e

PI_USER="${PI_USER:-pi}"
PI_HOST="${PI_HOST:-trading212-pi.local}"
PI_DEST="${1:-${PI_USER}@${PI_HOST}}"
REMOTE_DIR="${PI_REMOTE_DIR:-/home/${PI_USER}/leveraged-etp-engine}"

echo "📥 Fetching live trading state and dashboard from $PI_DEST..."

scp "$PI_DEST:$REMOTE_DIR/active_trades.json" ./active_trades.json
scp "$PI_DEST:$REMOTE_DIR/signals_dashboard.html" ./signals_dashboard.html
scp "$PI_DEST:$REMOTE_DIR/notifications.jsonl" ./notifications.jsonl 2>/dev/null || true
scp "$PI_DEST:$REMOTE_DIR/trading_bot.log" ./pi_trading_bot.log 2>/dev/null || true

echo "✅ Live state synchronized to local workspace."
