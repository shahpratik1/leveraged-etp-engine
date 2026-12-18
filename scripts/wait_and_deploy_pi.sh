#!/usr/bin/env bash
set -e

PI_USER="${PI_USER:-pi}"
PI_HOST="${PI_HOST:-trading212-pi.local}"

echo "⏳ Watching for Raspberry Pi to boot up on the network..."
if [ -n "$1" ]; then
    CANDIDATES=("$1")
elif [ -n "${PI_HOSTS:-}" ]; then
    read -r -a CANDIDATES <<< "$PI_HOSTS"
else
    CANDIDATES=("${PI_USER}@${PI_HOST}" "trading212-pi.local" "trading212-pi")
fi

while true; do
    for cand in "${CANDIDATES[@]}"; do
        if ssh -o ConnectTimeout=2 -o StrictHostKeyChecking=no "$cand" "true" 2>/dev/null; then
            echo "🎉 Reachable host detected: $cand. Starting deployment..."
            ./scripts/deploy_to_pi.sh "$cand"
            exit 0
        fi
    done
    sleep 5
done
