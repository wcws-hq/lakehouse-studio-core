# Lakehouse Studio: common tasks. `make help` lists them. Details: docs/deploy.md.
.DEFAULT_GOAL := help
SHELL := /bin/bash

API_URL    ?= $(or $(NEXT_PUBLIC_API_URL),http://localhost:8000)
RUN_DIR    ?= .run
SMOKE_ARGS ?= --api http://localhost:8000 --web http://localhost:3000
PY         := backend/.venv/bin/python

.PHONY: help install dev dev-api dev-web build start start-fg stop test check-core lint headers headers-check licenses licenses-full doctor clean

help: ## Show this list
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  %-15s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Install backend and frontend dependencies, build the web app, install the CLI (./install.sh --yes)
	./install.sh --yes

dev: ## Run API (:8000) and web (:3000) with reload for development
	$(MAKE) -j2 dev-api dev-web

dev-api:
	cd backend && ./run.sh --reload

dev-web:
	cd frontend && pnpm dev

build: ## Build the web app for API_URL (default http://localhost:8000; set NEXT_PUBLIC_API_URL for a server)
	cd frontend && NEXT_PUBLIC_API_URL="$(API_URL)" pnpm build

start: ## Production start in the background (scripts/start-prod.sh); logs in .run/start.log
	@mkdir -p $(RUN_DIR)
	@if [ -f $(RUN_DIR)/lakehouse.pid ] && kill -0 "$$(cat $(RUN_DIR)/lakehouse.pid)" 2>/dev/null; then echo "Already running (pid $$(cat $(RUN_DIR)/lakehouse.pid)). make stop ends it."; exit 1; fi
	@nohup scripts/start-prod.sh >> $(RUN_DIR)/start.log 2>&1 &
	@sleep 2; if [ -f $(RUN_DIR)/lakehouse.pid ] && kill -0 "$$(cat $(RUN_DIR)/lakehouse.pid)" 2>/dev/null; then echo "Started (pid $$(cat $(RUN_DIR)/lakehouse.pid)). Logs: $(RUN_DIR)/start.log"; else echo "Did not start:"; tail -n 20 $(RUN_DIR)/start.log; exit 1; fi

start-fg: ## Production start in the foreground (Ctrl-C stops)
	scripts/start-prod.sh

stop: ## Stop what make start or scripts/start-prod.sh started
	@if [ -f $(RUN_DIR)/lakehouse.pid ] && kill -0 "$$(cat $(RUN_DIR)/lakehouse.pid)" 2>/dev/null; then kill "$$(cat $(RUN_DIR)/lakehouse.pid)" && echo "Stopping (pid $$(cat $(RUN_DIR)/lakehouse.pid))"; else echo "Not running (no live pid in $(RUN_DIR)/lakehouse.pid)"; rm -f $(RUN_DIR)/lakehouse.pid; fi

test: ## Offline checks, then the smoke test against a running API and web (SMOKE_ARGS=...)
	cd backend && .venv/bin/python scripts/check_licensing.py
	cd backend && .venv/bin/python scripts/security_headers_check.py
	cd backend && .venv/bin/python scripts/smoke.py $(SMOKE_ARGS)

check-core: ## Test the production web build with a disposable local API and require samples for every page
	cd backend && .venv/bin/python scripts/check_public_core.py $(CORE_ARGS)

lint: ## Type-check and lint the frontend, byte-compile the backend, check the public copy for dashes
	cd frontend && pnpm exec tsc --noEmit && pnpm lint
	cd backend && .venv/bin/python -m compileall -q app scripts
	python3 scripts/check_no_em_dash.py

headers: ## Add or update the copyright header in every first-party source file
	python3 scripts/add_headers.py

headers-check: ## Fail when a source file lacks the current copyright header
	python3 scripts/add_headers.py --check

licenses: ## Regenerate THIRD_PARTY_LICENSES.md and NOTICE from installed dependencies
	python3 scripts/gen_third_party.py

licenses-full: ## Also write every dependency license text to dist/third-party-license-texts.md (for a distribution)
	python3 scripts/gen_third_party.py --texts-out dist/third-party-license-texts.md

doctor: ## Check prerequisites and the state of this install
	./install.sh --doctor

clean: ## Remove build output and caches (never data, node_modules or .venv)
	rm -rf frontend/.next frontend/tsconfig.tsbuildinfo $(RUN_DIR) dist
	find backend/app backend/scripts sdk scripts -name __pycache__ -type d -prune -exec rm -rf {} +
