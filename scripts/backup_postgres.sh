#!/bin/sh
# Sauvegarde PostgreSQL quotidienne chiffrée AES-256-CBC (PBKDF2) avec rétention 30 jours.
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/etsle_${TIMESTAMP}.sql.gz.enc"

mkdir -p "${BACKUP_DIR}"

if [ -z "${BACKUP_ENCRYPTION_KEY:-}" ]; then
  echo "[ERREUR] BACKUP_ENCRYPTION_KEY non défini." >&2
  exit 1
fi

echo "[ETSLE-BACKUP] Démarrage sauvegarde chiffrée : ${OUT_FILE}"
pg_dump --no-owner --no-privileges \
  | gzip -9 \
  | openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt -pass env:BACKUP_ENCRYPTION_KEY -out "${OUT_FILE}"

# Rétention 30 jours
find "${BACKUP_DIR}" -name "etsle_*.sql.gz.enc" -type f -mtime +30 -delete

echo "[ETSLE-BACKUP] Terminé avec succès ($(du -h "${OUT_FILE}" | cut -f1))."
