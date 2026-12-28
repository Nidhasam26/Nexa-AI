#!/usr/bin/env bash
set -euo pipefail

# Decrypt, verify SHA-256 digests, and restore an encrypted Qdrant collection snapshot.
umask 077

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <encrypted-snapshot-path> <collection-name> [--env-file ...] [--network ...] [--qdrant-url ...] [--backend-image ...] [--allow-missing-checksum]" >&2
  exit 2
fi

ENC_FILE="$1"
COLLECTION="$2"
shift 2

if ! [[ "$COLLECTION" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "Invalid Qdrant collection name: $COLLECTION" >&2
  exit 2
fi

ENV_FILE=".env.production"
COMPOSE_NETWORK=""
QDRANT_URL="http://qdrant:6333"
BACKEND_IMAGE="nexa-ai-backend:prod"
ALLOW_MISSING_CHECKSUM=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --network) COMPOSE_NETWORK="$2"; shift 2 ;;
    --qdrant-url) QDRANT_URL="$2"; shift 2 ;;
    --backend-image) BACKEND_IMAGE="$2"; shift 2 ;;
    --allow-missing-checksum) ALLOW_MISSING_CHECKSUM=1; shift ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

ENC_KEY="${NEXA_BACKUP_ENCRYPTION_KEY:-}"
if [[ ${#ENC_KEY} -lt 32 ]]; then
  echo "NEXA_BACKUP_ENCRYPTION_KEY must be set (>= 32 chars)." >&2
  exit 1
fi
[[ -f "$ENC_FILE" ]] || { echo "Encrypted snapshot not found: $ENC_FILE" >&2; exit 1; }

verify_digest() {
  local target_file="$1"
  local sha_file="$2"
  local label="$3"
  if [[ ! -f "$sha_file" ]]; then
    if [[ "$ALLOW_MISSING_CHECKSUM" -eq 1 ]]; then
      return 0
    fi
    echo "Missing required ${label} checksum file: ${sha_file}" >&2
    exit 1
  fi
  local expected actual
  expected="$(awk '{print $1}' "$sha_file" | tr '[:upper:]' '[:lower:]')"
  actual="$(sha256sum "$target_file" | awk '{print $1}' | tr '[:upper:]' '[:lower:]')"
  if [[ -z "$expected" || "$expected" != "$actual" ]]; then
    echo "${label} SHA-256 verification failed!" >&2
    exit 1
  fi
}

verify_digest "$ENC_FILE" "${ENC_FILE}.sha256" "encrypted snapshot"

QDRANT_KEY="${NEXA_QDRANT_API_KEY:-}"
if [[ -z "$QDRANT_KEY" && -f "$ENV_FILE" ]]; then
  QDRANT_KEY="$(awk -F= '/^NEXA_QDRANT_API_KEY=/{sub(/^[^=]*=/,""); print; exit}' "$ENV_FILE" | tr -d '\r')"
fi
export NEXA_QDRANT_API_KEY="$QDRANT_KEY"

NET_ARG=()
if [[ -n "$COMPOSE_NETWORK" ]]; then
  NET_ARG=(--network "$COMPOSE_NETWORK")
fi

TMP_SNAP="$(mktemp /tmp/nexa_qdrant_restore.XXXXXX.snapshot)"
cleanup() {
  shred -u "$TMP_SNAP" 2>/dev/null || rm -f "$TMP_SNAP"
}
trap cleanup EXIT

openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 \
  -pass env:NEXA_BACKUP_ENCRYPTION_KEY \
  -in "$ENC_FILE" -out "$TMP_SNAP"

verify_digest "$TMP_SNAP" "${ENC_FILE%.enc}.sha256" "decrypted snapshot"

docker run --rm -i "${NET_ARG[@]}" \
  -e "NEXA_QDRANT_URL=${QDRANT_URL}" \
  -e NEXA_QDRANT_API_KEY \
  -e "NEXA_QDRANT_COL=${COLLECTION}" \
  "$BACKEND_IMAGE" python -c '
import os, sys, httpx
url = os.environ["NEXA_QDRANT_URL"].rstrip("/")
col = os.environ["NEXA_QDRANT_COL"]
key = os.environ.get("NEXA_QDRANT_API_KEY", "").strip()
headers = {"api-key": key} if key else {}
data = sys.stdin.buffer.read()
with httpx.Client(base_url=url, headers=headers, timeout=120.0) as c:
    up = c.post(
        f"/collections/{col}/snapshots/upload?wait=true",
        files={"snapshot": ("restore.snapshot", data, "application/octet-stream")},
    )
    up.raise_for_status()
    info = c.get(f"/collections/{col}").json().get("result", {})
    print(f"QDRANT_RESTORE_OK collection={col} points={info.get(\"points_count\")}")
' < "$TMP_SNAP"
