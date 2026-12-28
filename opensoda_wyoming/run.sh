#!/usr/bin/env bash
set -e

CONFIG_PATH=/data/options.json
LANGUAGE=$(jq --raw-output '.language' "$CONFIG_PATH")
PACK_PATH=$(jq --raw-output '.pack_path' "$CONFIG_PATH")
DOMAIN=$(jq --raw-output '.domain' "$CONFIG_PATH")

echo "Starting OpenSODA Wyoming STT (lang=${LANGUAGE}, pack=${PACK_PATH}, domain=${DOMAIN})..."

exec /opt/venv/bin/python3 /usr/local/bin/wyoming_opensoda.py \
    --uri "tcp://0.0.0.0:10300" \
    --language "${LANGUAGE}" \
    --pack "${PACK_PATH}" \
    --domain "${DOMAIN}" \
    --binary "/opt/opensoda/build/soda_transcribe"
