# One Dockerfile, two images. Build from the repository root:
#
#   docker build -f backend/Dockerfile --target api    -t omniscrape-api .      API, scheduler, migrations
#   docker build -f backend/Dockerfile --target worker -t omniscrape-worker .   the same plus Chromium
#
# Works on amd64 and arm64.

ARG PYTHON_IMAGE=python:3.12-slim-trixie
ARG RUST_IMAGE=rust:1-slim-trixie

FROM ${RUST_IMAGE} AS rust


# --- Rust extension ---------------------------------------------------------------------------------------------------
# Built on the Python image, so that the wheel matches the interpreter and C library it will run with.
FROM ${PYTHON_IMAGE} AS native
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=rust /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH=/usr/local/cargo/bin:/opt/maturin/bin:$PATH
RUN python -m venv /opt/maturin && pip --python /opt/maturin install --no-cache-dir "maturin>=1.9,<2"
WORKDIR /src
COPY rust/omniscrape_core .
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/target \
    maturin build --release --locked --out /wheels


# --- Python packages --------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS packages
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never VIRTUAL_ENV=/opt/venv
RUN python -m venv /opt/uv && pip --python /opt/uv install --no-cache-dir "uv>=0.8,<1" && /opt/uv/bin/uv venv /opt/venv
WORKDIR /app
# requirements.lock is optional. `make lock` writes it, and builds are repeatable once it exists.
COPY backend/pyproject.toml backend/requirements.loc[k] ./
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ -f requirements.lock ]; then /opt/uv/bin/uv pip install -r requirements.lock; \
    else /opt/uv/bin/uv pip install -r pyproject.toml; fi
# Registers the `omniscrape` command and points it at /app, where the source is copied later.
RUN --mount=type=cache,target=/root/.cache/uv \
    mkdir omniscrape && touch omniscrape/__init__.py \
    && /opt/uv/bin/uv pip install --no-deps --editable .
COPY --from=native /wheels /wheels
RUN /opt/uv/bin/uv pip install --no-deps /wheels/*.whl


# --- Source, compiled once so that every bot process starts quickly ---------------------------------------------------
FROM ${PYTHON_IMAGE} AS source
WORKDIR /app
COPY backend/pyproject.toml backend/alembic.ini ./
COPY backend/migrations migrations
COPY backend/omniscrape omniscrape
COPY scripts/healthcheck.py healthcheck.py
# Files keep the permissions they have on your disk. The containers don't run as root, so everybody has to be able to read them.
RUN python -m compileall -q omniscrape migrations healthcheck.py && chmod -R a+rX /app


# --- Runtime ----------------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 omni \
    && useradd --uid 10001 --gid omni --no-create-home --home-dir /tmp --shell /usr/sbin/nologin omni \
    && install -d -o omni -g omni /data /data/storage
COPY --from=packages /opt/venv /opt/venv
# The root filesystem can be read-only: everything that is not in /data/storage goes to /tmp.
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    OMNI_STORAGE_DIR=/data/storage
WORKDIR /app
# tini reaps the processes that bots and Chromium leave behind and passes signals on.
ENTRYPOINT ["tini", "--", "omniscrape"]


# The browser comes before the source, so that a code change does not download it again. Bots run headless, so the
# headless build is enough and saves about 350 MB. libatomic1 is for the Node.js that Playwright brings along.
FROM runtime AS runtime-browser
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* /tmp/* \
    && chmod -R a+rX /opt/browsers


FROM runtime-browser AS worker
COPY --from=source /app /app
USER omni
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=4 CMD ["python", "/app/healthcheck.py", "worker"]
CMD ["worker"]


FROM runtime AS api
COPY --from=source /app /app
USER omni
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=4 CMD ["python", "/app/healthcheck.py", "api"]
CMD ["api", "--host", "0.0.0.0", "--port", "8000"]
