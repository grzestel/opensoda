#!/usr/bin/with-contenv bash
set -e

CONFIG_PATH=/data/options.json
DOMAIN=$(jq --raw-output '.domain' "$CONFIG_PATH")
PACK_ROOT=/share/soda_models/pl-PL

echo "Starting OpenSODA Wyoming STT (lang=pl-PL, pack root=${PACK_ROOT}, domain=${DOMAIN})..."

exec /opt/venv/bin/python3 /usr/local/bin/wyoming_opensoda.py \
    --uri "tcp://0.0.0.0:10300" \
    --pack-root "${PACK_ROOT}" \
    --domain "${DOMAIN}" \
    --binary "/opt/opensoda/build/soda_transcribe"
