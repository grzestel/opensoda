#!/usr/bin/env bash
set -e

CONFIG_PATH=/data/options.json
LANGUAGE="pl-PL"
DOMAIN=$(jq --raw-output '.domain // "CAPTION"' "$CONFIG_PATH" 2>/dev/null || echo "CAPTION")
BASE_DIR="/share/soda_models/${LANGUAGE}"

mkdir -p "$BASE_DIR"

find_latest_pl_pack() {
  local base="$1"
  [ -d "$base" ] || return 1

  local candidate
  while IFS= read -r candidate; do
    if [ -d "$candidate/SODAModels/configs" ] || [ -f "$candidate/SODAModels/SODAModels.config" ]; then
      printf '%s\n' "$candidate/SODAModels"
      return 0
    fi
    if [ -d "$candidate/configs" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done < <(
    find "$base" -mindepth 1 -maxdepth 1 -type d ! -name '.*' \
      | awk -F/ '{print $NF "\t" $0}' \
      | sort -t. -k1,1n -k2,2n -k3,3n -k4,4n \
      | cut -f2- \
      | tac
  )
  return 1
}

PACK_PATH="$(find_latest_pl_pack "$BASE_DIR" || true)"
if [ -z "$PACK_PATH" ]; then
  echo "Brak pakietu pl-PL w ${BASE_DIR}. Uruchamiam panel Ingress do importu..."
  PACK_PATH="$BASE_DIR"
fi

echo "Starting OpenSODA Wyoming STT (lang=${LANGUAGE}, pack=${PACK_PATH}, domain=${DOMAIN})..."

exec /opt/venv/bin/python3 /usr/local/bin/wyoming_opensoda.py \
  --uri "tcp://0.0.0.0:10300" \
  --language "${LANGUAGE}" \
  --pack "${PACK_PATH}" \
  --domain "${DOMAIN}" \
  --binary "/opt/opensoda/build/soda_transcribe" \
  --web-port 8099
