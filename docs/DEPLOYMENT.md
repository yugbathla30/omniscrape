# Deployment

Everything runs from `docker-compose.yml` on one machine. You need Docker with Compose 2.24 or newer (Docker Desktop, OrbStack or
Docker Engine), 4 GB of free memory, and an amd64 or arm64 processor.

```sh
make env     # writes .env with random secrets
make up      # builds the images and starts everything
```

The dashboard is on http://localhost:8080. The first account you create there becomes the administrator; after that, registration
is closed. More accounts, without opening registration:

```sh
docker compose exec api omniscrape create-user colleague@example.com
```

Forgotten password: `docker compose exec api omniscrape reset-password you@example.com`. It asks for a new one and signs the account out
everywhere.

`make check` reads every open source of the catalog once, for real, and prints what came back.

Settings go in `.env`. [.env.example](../.env.example) explains each one. Run `make up` after a change.

## Production checklist

- [ ] `OMNI_ENVIRONMENT=production`. The application then refuses to start with an SSRF exception in place.
- [ ] HTTPS in front (see below) and `OMNI_COOKIE_SECURE=true`.
- [ ] `OMNI_USER_AGENT` names you and a page or mailbox where site owners can reach you.
- [ ] `OMNI_ALLOW_REGISTRATION` is not set.
- [ ] `OMNI_ROBOTS_OVERRIDE_DOMAINS` is empty, or lists only sites that you own or have written permission for.
- [ ] A copy of `.env` is kept somewhere safe, apart from the backups.
- [ ] `make backup` runs every day, the result leaves the machine, and you have restored one once.
- [ ] `OMNI_LOG_JSON=true` if a log collector reads the output.
- [ ] `backend/requirements.lock` is up to date. It pins every Python package; `make lock` writes it again after a change.
- [ ] Memory limits fit the machine (see [Scaling](#scaling)).
- [ ] You know how long you may keep what you collect. Nothing is deleted automatically. Deleting a job deletes its pages, records,
      logs and exports.

## HTTPS

The dashboard listens on 127.0.0.1 only. Put a reverse proxy with a certificate on the same machine. With Caddy this is the whole
configuration:

```caddyfile
scrape.example.com {
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy 127.0.0.1:8080
}
```

Any other proxy works too if it passes on the `Host` header and WebSocket upgrades, and sets `X-Forwarded-For` and `X-Forwarded-Proto`.
Then set in `.env`:

```sh
OMNI_ENVIRONMENT=production
OMNI_COOKIE_SECURE=true
```

`OMNI_CORS_ORIGINS` is only needed when a page on another address calls the API.

The visitor's address (for sign-in limits and the audit log) is taken from `X-Forwarded-For` when the request comes from this machine or
from Docker's usual address range, 172.16.0.0/12. If your Docker uses another range, add it to `set_real_ip_from` in
`frontend/nginx.conf`. Otherwise everybody shares one sign-in limit.

## What the containers may do

| | |
|---|---|
| Users | None runs as root |
| Capabilities | All dropped, and `no-new-privileges` stops programs from gaining any |
| Filesystem | Read-only, except `/tmp` (in memory) and the data volumes |
| Network | PostgreSQL and Redis are on an internal network without a route out. Their ports are not published |
| Ports | Only the dashboard, on 127.0.0.1 |
| Memory | Every container has a limit, and inside a worker every bot has one too |

Redis has no password, because only the containers of this project can reach it. Add one if you move it elsewhere.

### Chromium's sandbox

The browser bot opens pages that nobody has checked. Chromium isolates each page in a sandbox made of Linux user namespaces, which
Docker's default system call filter forbids. There are two ways out:

1. **Allow the four calls it needs (the default here).** `scripts/docker/chromium-seccomp.json` is Docker's own filter plus `clone`, `unshare`,
   `setns` and `chroot`, for the worker only. A page that breaks out of the renderer still sits in an empty namespace without files or
   network. The cost is that a program in the worker can create user namespaces, which has been a source of kernel bugs. Keep the
   host's kernel up to date.
2. **Turn the sandbox off** with `OMNI_BROWSER_SANDBOX=false`. A page that breaks out of the renderer then runs as the worker's user and can
   read its environment, which includes the database password and the secret key. Only do this where option 1 is impossible.

Some hosts forbid user namespaces altogether, for example Ubuntu 23.10 and newer (through AppArmor) in combination with an older Docker.
Browser bots then fail with "Chromium sandboxing failed". Check with:

```sh
docker compose exec worker unshare --user --map-root-user true && echo "the sandbox can work"
```

If that fails, either allow it on the host (`sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`, and the same line in
`/etc/sysctl.d/`) or use option 2.

## Scaling

Set these in `.env`:

| Setting | Effect |
|---|---|
| `OMNI_WORKERS` | Worker containers. More of them also means that one can fail without stopping work |
| `OMNI_WORKER_SLOTS` | Bots that one worker runs at the same time |
| `OMNI_WORKER_MEMORY` | Memory limit of one worker |
| `OMNI_POSTGRES_CONNECTIONS` | 12 for every bot slot, plus 50 |

A bot without a browser needs roughly 150 to 250 MB, one with Chromium 500 MB to 1.5 GB depending on the pages. Eight slots in 4 GB is
fine when one or two of them are browser bots. Crawling waits for websites most of the time, so memory runs out before processors do.

More workers do not make a single site faster than its limits allow. Delay and concurrency per domain are counted across all workers.

For workers on several machines, all of them need the same PostgreSQL, Redis and `/data/storage` folder (NFS works) over a private network.
The Compose file does not set that up. The images do not care where they run: start `omniscrape-worker` with `OMNI_DATABASE_URL`,
`OMNI_REDIS_URL`, `OMNI_STORAGE_DIR` and the same `OMNI_SECRET_KEY`.

A second scheduler is safe and stands by until the first one stops.

## Watching it

- `docker compose ps` shows the health of every container. A worker is healthy when it reported to the database in the last 30 seconds.
- `GET /health` answers 200 when PostgreSQL and Redis are reachable, and 503 otherwise. It needs no sign-in.
- Settings in the dashboard lists workers with their load, and the length of every queue.
- `make logs` or `make logs S=worker` follows the output. Logs are rotated at 5 files of 10 MB per container.

## Backup and restore

```sh
make backup                                  # backups/<time>/database.dump and storage.tar.gz
make restore FROM=backups/20261222-101500    # replaces everything that is there now
```

A backup can be taken while jobs run. It does not contain `.env`. Without the `OMNI_SECRET_KEY` from the time of the backup everything
works except saved credentials, which have to be entered again.

As a daily job in cron: `15 3 * * * cd /path/to/omniscrape && make backup`. Delete old ones yourself.

## Upgrading

```sh
make backup
git pull
make up
```

`make up` builds, runs the database migrations and replaces the containers. Workers get 60 seconds: bots finish the page they are on, give the
rest back, and carry on in the new container. No job is lost.

For a moment the old processes run against the new schema. When the release notes say that this matters, run
`docker compose stop api scheduler worker` before `make up`.

To go back, check out the old version and restore the backup. Migrations only go forward.

PostgreSQL's data files belong to one major version. Before you change `postgres:17-alpine` to a newer one: `make backup`, `make down`,
`docker volume rm omniscrape_postgres-data`, change the version, `docker compose up -d --wait postgres`, `make restore FROM=...`.

## Changing secrets

- **Database password.** Change it in the database, then in `.env`, then run `make up`:
  `docker compose exec postgres psql -U omniscrape -c "alter user omniscrape password 'new-password'"`
- **Secret key.** Put a new value in `.env` and run `make up`. Everyone is signed out, and saved credentials have to be deleted and
  entered again.

## When something does not start

| What you see | Reason |
|---|---|
| `required variable OMNI_SECRET_KEY is missing a value` | There is no `.env` yet. Run `make env` |
| `migrate` ends with `password authentication failed` | The database was created with another `POSTGRES_PASSWORD`. Put the old one back |
| `OMNI_SSRF_ALLOW_HOSTS is for tests` | It is set while `OMNI_ENVIRONMENT=production`. Remove it |
| `port is already allocated` | Set `OMNI_HTTP_PORT` in `.env` |
| `Chromium sandboxing failed` | See [Chromium's sandbox](#chromiums-sandbox) |
| A worker restarts with exit code 137 | It reached its memory limit. Raise `OMNI_WORKER_MEMORY` or lower `OMNI_WORKER_SLOTS` |
