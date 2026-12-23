#!/usr/bin/env bash
# dev.sh run             API, worker, scheduler and frontend on this machine, with reload. Ctrl+C stops them.
# dev.sh test [args]     the backend tests
#
# PostgreSQL and Redis run in Docker. To use your own instead, set OMNI_DATABASE_URL and OMNI_REDIS_URL (for tests
# OMNI_TEST_DATABASE_URL and OMNI_TEST_REDIS_URL) in the environment.
set -euo pipefail
cd "$(dirname "$0")/.."
bin="${BIN:-$PWD/.venv/bin}"
if [ ! -x "$bin/python" ]; then
    echo "There is no Python environment yet. Run: make install" >&2
    exit 1
fi

start_services() {
    docker compose -f scripts/docker/dev-services.yml up -d --wait
}
postgres="postgresql+psycopg://omniscrape:omniscrape@localhost:${OMNI_DEV_POSTGRES_PORT:-54320}"
redis="redis://localhost:${OMNI_DEV_REDIS_PORT:-63790}"

case "${1:-run}" in
test)
    shift
    if [ -z "${OMNI_TEST_DATABASE_URL:-}" ] || [ -z "${OMNI_TEST_REDIS_URL:-}" ]; then
        start_services
        export OMNI_TEST_DATABASE_URL="${OMNI_TEST_DATABASE_URL:-$postgres/omni_test}"
        export OMNI_TEST_REDIS_URL="${OMNI_TEST_REDIS_URL:-$redis/15}"
    fi
    cd backend
    exec "$bin/python" -m pytest "$@"
    ;;
run)
    if [ -z "${OMNI_DATABASE_URL:-}" ] || [ -z "${OMNI_REDIS_URL:-}" ]; then
        start_services
        export OMNI_DATABASE_URL="${OMNI_DATABASE_URL:-$postgres/omniscrape}"
        export OMNI_REDIS_URL="${OMNI_REDIS_URL:-$redis/0}"
    fi
    export OMNI_ENVIRONMENT=development
    export OMNI_STORAGE_DIR="${OMNI_STORAGE_DIR:-$PWD/storage}"
    (cd backend && "$bin/omniscrape" migrate)
    trap 'trap - EXIT; kill $(jobs -p) 2>/dev/null; wait' EXIT
    trap 'exit 130' INT TERM
    (cd backend && exec "$bin/omniscrape" dev) &
    (cd frontend && exec npm run dev -- --clearScreen false) &
    echo "Dashboard: http://localhost:5173"
    # Stop everything as soon as one of the two ends. `wait -n` needs bash 4, and macOS has 3.2.
    while [ "$(jobs -rp | wc -l)" -eq 2 ]; do sleep 1; done
    ;;
*)
    echo "usage: $0 run | test [pytest arguments]" >&2
    exit 2
    ;;
esac
