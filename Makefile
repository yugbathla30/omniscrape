.DEFAULT_GOAL := help
SHELL := /bin/bash

# The Python environment that `make install` creates. Use another one with: make test BIN=/path/to/venv/bin
export BIN ?= $(CURDIR)/.venv/bin
PYTHON ?= $(shell command -v python3.12 || command -v python3.13 || command -v python3.14 || echo python3)
CARGO := $(shell command -v cargo)
RUFF = $(BIN)/ruff

.PHONY: help
help: ## Show this list
	@awk 'BEGIN {FS = ":.*## "} /^##@/ {printf "\n%s\n", substr($$0, 5)} /^[a-z-]+:.*## / {printf "  make %-10s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

##@ Run with Docker

.PHONY: env up check down logs migrate backup restore
env: ## Write .env with random secrets. Never changes values that are there
	@scripts/init_env.sh

up: env ## Build and start everything on http://localhost:8080
	docker compose up -d --build --wait

check: ## Read every open source for real, once, and show what came back. More: make check ARGS="--identity 'Acme data@acme.com'"
	docker compose exec api omniscrape check-sources $(ARGS)

down: ## Stop everything. Data is kept
	docker compose down

logs: ## Follow the logs. One service: make logs S=worker
	docker compose logs --follow --tail 100 $(S)

migrate: ## Bring the database schema up to date. `make up` does this too
	docker compose run --rm migrate

backup: ## Save the database and stored files to backups/
	@scripts/backup.sh

restore: ## Put a backup back: make restore FROM=backups/20261222-101500
	@scripts/restore.sh "$(FROM)"

##@ Develop

.PHONY: install dev test lint format lock
install: ## Set up .venv, the Rust extension, Chromium and the frontend packages
	$(PYTHON) -m venv .venv
	$(BIN)/pip install --quiet --upgrade pip
	$(BIN)/pip install --quiet --editable "backend[dev]"
	@if [ -n "$(CARGO)" ]; then $(BIN)/pip install --quiet ./rust/omniscrape_core; \
	else echo "Rust is not installed. The Python version of the same code is used instead."; fi
	$(BIN)/python -m playwright install --only-shell chromium
	cd frontend && npm ci --no-audit --no-fund

dev: env ## Run API, worker, scheduler and frontend here, with reload
	@scripts/dev.sh run

test: ## Run all tests. Backend only, with options: scripts/dev.sh test -k robots
	scripts/dev.sh test
	@if [ -n "$(CARGO)" ]; then cd rust/omniscrape_core && $(CARGO) test --quiet; fi
	cd frontend && npm test

lint: ## Check style, types and configuration
	cd backend && $(RUFF) check . && $(RUFF) format --check .
	$(RUFF) check --config backend/pyproject.toml scripts && $(RUFF) format --check --config backend/pyproject.toml scripts
	OMNI_SECRET_KEY=$${OMNI_SECRET_KEY:-lint-only-not-a-secret-00000000000} $(BIN)/python scripts/check_env_example.py
	@if [ -n "$(CARGO)" ]; then cd rust/omniscrape_core && $(CARGO) fmt --check && $(CARGO) clippy --quiet --all-targets -- -D warnings; fi
	cd frontend && npm run lint && npm run typecheck
	OMNI_SECRET_KEY=x POSTGRES_PASSWORD=x docker compose config --quiet

format: ## Format the Python and Rust code
	cd backend && $(RUFF) check --fix . && $(RUFF) format .
	$(RUFF) format --config backend/pyproject.toml scripts
	@if [ -n "$(CARGO)" ]; then cd rust/omniscrape_core && $(CARGO) fmt; fi

lock: ## Pin every Python package in backend/requirements.lock, which image builds then use
	$(BIN)/pip install --quiet "uv>=0.8,<1"
	$(BIN)/uv pip compile backend/pyproject.toml --universal --python-version 3.12 --generate-hashes --quiet --output-file backend/requirements.lock
