#!/usr/bin/env bash
# Saves the database and the stored pages and exports of the running Docker setup to backups/<time>/, or to the folder in $1.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
target="${1:-backups/$(date +%Y%m%d-%H%M%S)}"
mkdir -p "$target"
[ "${target%%/*}" != backups ] || echo '*' > backups/.gitignore

# The database first: a file that is newer than the dump is harmless, a missing one is not.
docker compose exec -T postgres pg_dump --username=omniscrape --format=custom omniscrape > "$target/database.dump.part"
mv "$target/database.dump.part" "$target/database.dump"
docker compose exec -T api tar -C /data/storage -czf - . > "$target/storage.tar.gz.part"
mv "$target/storage.tar.gz.part" "$target/storage.tar.gz"

du -h "$target"/*
echo "Keep a copy of .env somewhere else. Saved credentials can only be read with its OMNI_SECRET_KEY."
