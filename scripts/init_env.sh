#!/bin/sh
# Writes .env from .env.example and fills in random secrets. Values that are already set are never changed.
set -eu
cd "$(dirname "$0")/.."
umask 077

random_hex() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }

if [ ! -f .env ]; then
    # A new password does not open a database that was created with an old one.
    if docker volume inspect omniscrape_postgres-data >/dev/null 2>&1; then
        echo "There is no .env, but there is a database from an earlier setup. It only opens with the POSTGRES_PASSWORD it was" >&2
        echo "created with. Put your old .env back, or delete the old data with: docker volume rm omniscrape_postgres-data" >&2
        exit 1
    fi
    cp .env.example .env
    echo "Wrote .env"
fi

fill() { # name, value
    if grep -q "^$1=." .env; then return; fi
    awk -v name="$1" -v value="$2" '
        index($0, name "=") == 1 && !done { print name "=" value; done = 1; next }
        { print }
        END { if (!done) print name "=" value }' .env > .env.new
    mv .env.new .env
    echo "Added a random $1 to .env"
}

fill OMNI_SECRET_KEY "$(random_hex 32)"
fill POSTGRES_PASSWORD "$(random_hex 24)"
