#!/usr/bin/env bash
# Replaces the database and the stored files of the Docker setup with a backup: scripts/restore.sh backups/20261222-101500
set -euo pipefail
cd "$(dirname "$0")/.."
source="${1:-}"
if [ ! -f "$source/database.dump" ] || [ ! -f "$source/storage.tar.gz" ]; then
    echo "usage: $0 <backup folder with database.dump and storage.tar.gz>" >&2
    exit 2
fi
if [ "${YES:-}" != 1 ]; then
    printf 'This deletes every job, record and file that is there now and puts back %s. Type yes to go on: ' "$source"
    read -r answer
    [ "$answer" = yes ] || { echo "Nothing was changed."; exit 1; }
fi
gzip -t "$source/storage.tar.gz"

docker compose stop frontend api scheduler worker
docker compose up -d --wait postgres redis
docker compose exec -T postgres dropdb --username=omniscrape --if-exists --force omniscrape
docker compose exec -T postgres createdb --username=omniscrape omniscrape
docker compose exec -T postgres pg_restore --username=omniscrape --dbname=omniscrape --no-owner --exit-on-error < "$source/database.dump"
docker compose run --rm --no-deps -T --entrypoint sh api -c 'find /data/storage -mindepth 1 -delete && tar -C /data/storage -xzf -' < "$source/storage.tar.gz"
# Messages in Redis belong to the old data. The scheduler sends new ones for everything that still has to run.
docker compose exec -T redis redis-cli flushall
docker compose up -d --wait
echo "Restored $source"
