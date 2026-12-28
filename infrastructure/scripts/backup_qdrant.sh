#!/usr/bin/env bash
set -euo pipefail

# Encrypted Qdrant per-collection snapshot backup over the private Docker network.
# Streams snapshot bytes to the host via stdout so container UID 10001 never needs
# write permissions on the host's 0700 backup directory.
umask 077

ENV_FILE=".env.production"
COMPOSE_NETWORK=""
QDRANT_URL="http://qdrant:6333"
BACKUP_DIR="/var/backups/nexa-ai/qdrant"
RETENTION_DAYS=14
BACKEND_IMAGE="nexa-ai-backend:prod"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --network) COMPOSE_NETWORK="$2"; shift 2 ;;
    --qdrant-url) QDRANT_URL="$2"; shift 2 ;;
    --backup-dir) BACKUP_DIR="$2"; shift 2 ;;
    --retention-days) RETENTION_DAYS="$2"; shift 2 ;;
    --backend-image) BACKEND_IMAGE="$2"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

if ! [[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || [[ "$RETENTION_DAYS" -lt 1 ]]; then
  echo "RETENTION_DAYS must be an integer >= 1." >&2
  exit 2
fi

ENC_KEY="${NEXA_BACKUP_ENCRYPTION_KEY:-}"
if [[ ${#ENC_KEY} -lt 32 ]]; then
  echo "NEXA_BACKUP_ENCRYPTION_KEY must be set (>= 32 chars)." >&2
  exit 1
fi

mkdir -p -m 700 "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

QDRANT_KEY="${NEXA_QDRANT_API_KEY:-}"
if [[ -z "$QDRANT_KEY" && -f "$ENV_FILE" ]]; then
  QDRANT_KEY="$(awk -F= '/^NEXA_QDRANT_API_KEY=/{sub(/^[^=]*=/,""); print; exit}' "$ENV_FILE" | tr -d '\r')"
fi
export NEXA_QDRANT_API_KEY="$QDRANT_KEY"

NET_ARG=()
if [[ -n "$COMPOSE_NETWORK" ]]; then
  NET_ARG=(--network "$COMPOSE_NETWORK")
fi

CURRENT_RAW=""
cleanup() {
  if [[ -n "$CURRENT_RAW" && -f "$CURRENT_RAW" ]]; then
    shred -u "$CURRENT_RAW" 2>/dev/null || rm -f "$CURRENT_RAW"
  fi
}
trap cleanup EXIT

mapfile -t COLLECTIONS < <(
  docker run --rm "${NET_ARG[@]}" \
    -e "NEXA_QDRANT_URL=${QDRANT_URL}" \
    -e NEXA_QDRANT_API_KEY \
    "$BACKEND_IMAGE" python -c '
import os, httpx
url = os.environ["NEXA_QDRANT_URL"].rstrip("/")
key = os.environ.get("NEXA_QDRANT_API_KEY", "").strip()
headers = {"api-key": key} if key else {}
with httpx.Client(base_url=url, headers=headers, timeout=30.0) as c:
    r = c.get("/collections"); r.raise_for_status()
    for col in r.json().get("result", {}).get("collections", []):
        print(col["name"])
'
)

COUNT=0
for COL in "${COLLECTIONS[@]}"; do
  [[ -n "$COL" ]] || continue
  SNAP_NAME="$(
    docker run --rm "${NET_ARG[@]}" \
      -e "NEXA_QDRANT_URL=${QDRANT_URL}" \
      -e NEXA_QDRANT_API_KEY \
      -e "NEXA_QDRANT_COL=${COL}" \
      "$BACKEND_IMAGE" python -c '
import os, httpx
url = os.environ["NEXA_QDRANT_URL"].rstrip("/")
col = os.environ["NEXA_QDRANT_COL"]
key = os.environ.get("NEXA_QDRANT_API_KEY", "").strip()
headers = {"api-key": key} if key else {}
with httpx.Client(base_url=url, headers=headers, timeout=60.0) as c:
    r = c.post(f"/collections/{col}/snapshots"); r.raise_for_status()
    print(r.json()["result"]["name"])
'
  )"

  BASE_NAME="${COL}__${SNAP_NAME}"
  CURRENT_RAW="${BACKUP_DIR}/${BASE_NAME}"
  ENC_FILE="${CURRENT_RAW}.enc"

  docker run --rm "${NET_ARG[@]}" \
    -e "NEXA_QDRANT_URL=${QDRANT_URL}" \
    -e NEXA_QDRANT_API_KEY \
    -e "NEXA_QDRANT_COL=${COL}" \
    -e "NEXA_QDRANT_SNAP=${SNAP_NAME}" \
    "$BACKEND_IMAGE" python -c '
import os, sys, httpx
url = os.environ["NEXA_QDRANT_URL"].rstrip("/")
col = os.environ["NEXA_QDRANT_COL"]
snap = os.environ["NEXA_QDRANT_SNAP"]
key = os.environ.get("NEXA_QDRANT_API_KEY", "").strip()
headers = {"api-key": key} if key else {}
with httpx.Client(base_url=url, headers=headers, timeout=120.0) as c:
    try:
        with c.stream("GET", f"/collections/{col}/snapshots/{snap}") as r:
            r.raise_for_status()
            for chunk in r.iter_bytes(chunk_size=65536):
                if chunk:
                    sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    finally:
        c.delete(f"/collections/{col}/snapshots/{snap}")
' > "$CURRENT_RAW"

  [[ -s "$CURRENT_RAW" ]] || { echo "Empty snapshot downloaded for $COL" >&2; exit 1; }

  PLAIN_HASH="$(sha256sum "$CURRENT_RAW" | awk '{print $1}')"
  printf '%s  %s\n' "$PLAIN_HASH" "$BASE_NAME" > "${CURRENT_RAW}.sha256"
  chmod 600 "$CURRENT_RAW" "${CURRENT_RAW}.sha256"

  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt \
    -pass env:NEXA_BACKUP_ENCRYPTION_KEY \
    -in "$CURRENT_RAW" -out "$ENC_FILE"
  chmod 600 "$ENC_FILE"
  shred -u "$CURRENT_RAW" 2>/dev/null || rm -f "$CURRENT_RAW"
  CURRENT_RAW=""

  ENC_HASH="$(sha256sum "$ENC_FILE" | awk '{print $1}')"
  printf '%s  %s\n' "$ENC_HASH" "${BASE_NAME}.enc" > "${ENC_FILE}.sha256"
  chmod 600 "${ENC_FILE}.sha256"
  COUNT=$((COUNT + 1))
done

find "$BACKUP_DIR" -maxdepth 1 \
  \( -name '*.snapshot.enc*' -o -name '*.snapshot.sha256' \) \
  -mtime +"${RETENTION_DAYS}" -delete

echo "QDRANT_BACKUP_OK collections=${COUNT}"
