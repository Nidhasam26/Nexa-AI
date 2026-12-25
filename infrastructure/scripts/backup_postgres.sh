#!/usr/bin/env bash
set -euo pipefail

# Encrypted custom-format PostgreSQL backup for NEXA-AI production Compose stacks.
umask 077

COMPOSE_FILE="docker-compose.prod.yml"
ENV_FILE=".env.production"
PROJECT_NAME=""
BACKUP_DIR="/var/backups/nexa-ai"
RETENTION_DAYS=14

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --project-name) PROJECT_NAME="$2"; shift 2 ;;
    --backup-dir) BACKUP_DIR="$2"; shift 2 ;;
    --retention-days) RETENTION_DAYS="$2"; shift 2 ;;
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

COMPOSE_ARGS=(-f "$COMPOSE_FILE" --env-file "$ENV_FILE")
if [[ -n "$PROJECT_NAME" ]]; then
  COMPOSE_ARGS+=(-p "$PROJECT_NAME")
fi

TS="$(date -u +%Y%m%dT%H%M%SZ)"
BASE_NAME="nexa_ai_${TS}.dump"
DUMP_FILE="${BACKUP_DIR}/${BASE_NAME}"
ENC_FILE="${DUMP_FILE}.enc"

cleanup() {
  if [[ -f "$DUMP_FILE" ]]; then
    shred -u "$DUMP_FILE" 2>/dev/null || rm -f "$DUMP_FILE"
  fi
}
trap cleanup EXIT

docker compose "${COMPOSE_ARGS[@]}" exec -T postgres sh -c \
  'set -eu; : "${POSTGRES_USER:?missing}"; : "${POSTGRES_DB:?missing}"; exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  > "$DUMP_FILE"

[[ -s "$DUMP_FILE" ]] || { echo "pg_dump produced empty archive" >&2; exit 1; }

docker compose "${COMPOSE_ARGS[@]}" exec -T postgres pg_restore --list < "$DUMP_FILE" >/dev/null

PLAIN_HASH="$(sha256sum "$DUMP_FILE" | awk '{print $1}')"
printf '%s  %s\n' "$PLAIN_HASH" "$BASE_NAME" > "${DUMP_FILE}.sha256"
chmod 600 "$DUMP_FILE" "${DUMP_FILE}.sha256"

openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt \
  -pass env:NEXA_BACKUP_ENCRYPTION_KEY \
  -in "$DUMP_FILE" -out "$ENC_FILE"
chmod 600 "$ENC_FILE"

ENC_HASH="$(sha256sum "$ENC_FILE" | awk '{print $1}')"
printf '%s  %s\n' "$ENC_HASH" "${BASE_NAME}.enc" > "${ENC_FILE}.sha256"
chmod 600 "${ENC_FILE}.sha256"

find "$BACKUP_DIR" -maxdepth 1 \
  \( -name 'nexa_ai_*.dump.enc*' -o -name 'nexa_ai_*.dump.sha256' \) \
  -mtime +"${RETENTION_DAYS}" -delete

echo "BACKUP_OK file=${ENC_FILE}"
