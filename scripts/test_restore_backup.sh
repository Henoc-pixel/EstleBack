#!/bin/sh
# Test mensuel de déchiffrement et restauration sur base temporaire PostgreSQL.
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
LATEST="$(ls -1t "${BACKUP_DIR}"/etsle_*.sql.gz.enc 2>/dev/null | head -n 1 || true)"

if [ -z "${LATEST}" ]; then
  echo "[ERREUR] Aucune sauvegarde chiffrée trouvée dans ${BACKUP_DIR}." >&2
  exit 1
fi

TEST_DB="etsle_restore_verify_$(date -u +%Y%m%d)"
echo "[ETSLE-RESTORE-TEST] Vérification de ${LATEST} dans ${TEST_DB}..."

psql -d postgres -c "DROP DATABASE IF EXISTS ${TEST_DB};"
psql -d postgres -c "CREATE DATABASE ${TEST_DB};"

openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 -pass env:BACKUP_ENCRYPTION_KEY -in "${LATEST}" \
  | gunzip \
  | psql -v ON_ERROR_STOP=1 -d "${TEST_DB}" >/dev/null

TABLES_COUNT="$(psql -t -A -d "${TEST_DB}" -c "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")"
psql -d postgres -c "DROP DATABASE IF EXISTS ${TEST_DB};"

echo "[ETSLE-RESTORE-TEST] Restauration vérifiée avec succès (${TABLES_COUNT} tables restaurées)."
