#!/usr/bin/env bash
set -euo pipefail

# Decrypt, verify SHA-256 checksums, and restore a PostgreSQL custom-format backup.
umask 077

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <encrypted-dump-path> [--compose-file ...] [--env-file ...] [--project-name ...] [--allow-missing-checksum] [--restart-backend]" >&2
  exit 2
fi

ENC_FILE="$1"
shift

COMPOSE_FILE="docker-compose.prod.yml"
ENV_FILE=".env.production"
PROJECT_NAME=""
ALLOW_MISSING_CHECKSUM=0
RESTART_BACKEND=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --project-name) PROJECT_NAME="$2"; shift 2 ;;
    --allow-missing-checksum) ALLOW_MISSING_CHECKSUM=1; shift ;;
    --restart-backend) RESTART_BACKEND=1; shift ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

ENC_KEY="${NEXA_BACKUP_ENCRYPTION_KEY:-}"
if [[ ${#ENC_KEY} -lt 32 ]]; then
  echo "NEXA_BACKUP_ENCRYPTION_KEY must be set (>= 32 chars)." >&2
  exit 1
fi
[[ -f "$ENC_FILE" ]] || { echo "Backup not found: $ENC_FILE" >&2; exit 1; }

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

COMPOSE_ARGS=(-f "$COMPOSE_FILE" --env-file "$ENV_FILE")
if [[ -n "$PROJECT_NAME" ]]; then
  COMPOSE_ARGS+=(-p "$PROJECT_NAME")
fi

verify_digest "$ENC_FILE" "${ENC_FILE}.sha256" "encrypted archive"

TMP_DUMP="$(mktemp /tmp/nexa_restore.XXXXXX.dump)"
cleanup() {
  shred -u "$TMP_DUMP" 2>/dev/null || rm -f "$TMP_DUMP"
}
trap cleanup EXIT

openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 \
  -pass env:NEXA_BACKUP_ENCRYPTION_KEY \
  -in "$ENC_FILE" -out "$TMP_DUMP"

verify_digest "$TMP_DUMP" "${ENC_FILE%.enc}.sha256" "decrypted archive"

docker compose "${COMPOSE_ARGS[@]}" stop backend >/dev/null 2>&1 || true
docker compose "${COMPOSE_ARGS[@]}" exec -T postgres sh -c \
  'set -eu; : "${POSTGRES_USER:?missing}"; : "${POSTGRES_DB:?missing}"; exec pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < "$TMP_DUMP"

docker compose "${COMPOSE_ARGS[@]}" --profile migrate run --rm --no-deps migrate alembic -c /app/alembic.ini current
if [[ "$RESTART_BACKEND" -eq 1 ]]; then
  docker compose "${COMPOSE_ARGS[@]}" start backend >/dev/null
fi
echo "RESTORE_OK file=${ENC_FILE}"
