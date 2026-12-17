.PHONY: dev build test checkout-acceptance checkout-deps factory-acceptance factory-tests server runner helpers journal migrator provider macos macos-amd64 macos-arm64 plugin

CARGO_TARGET_DIR ?= target
GO_TEST_FLAGS ?=
FACTORY_OUTPUT ?= $(CURDIR)/.local/factory-runs/$(shell date -u +%Y%m%dT%H%M%SZ)
TEST_HELPERS = BUGSNITCH_TEST_SERVER="$(CURDIR)/bin/bugsnitch-server" BUGSNITCH_JOURNAL_HELPER="$(CURDIR)/bin/bugsnitch-runner-journal" BUGSNITCH_MIGRATOR="$(CURDIR)/bin/bugsnitch-server-migrate" BUGSNITCH_PROVIDER="$(CURDIR)/bin/bugsnitch-provider"

dev:
	./scripts/dev

build: runner server
	npm --prefix web ci
	npm --prefix web run build
	go build -o bin/bugsnitch-mcp ./cmd/bugsnitch-mcp

runner: journal
	go build -o bin/bugsnitch ./cmd/bugsnitch

server: migrator provider
	go build -o bin/bugsnitch-domain ./cmd/bugsnitch-domain
	install -m 0755 "$(CARGO_TARGET_DIR)/release/bugsnitch-server" bin/bugsnitch-server

helpers: journal migrator provider

journal:
	cargo build --locked --release --target-dir "$(CARGO_TARGET_DIR)" --manifest-path rust/runner-journal/Cargo.toml
	mkdir -p bin
	install -m 0755 "$(CARGO_TARGET_DIR)/release/bugsnitch-runner-journal" bin/bugsnitch-runner-journal

migrator:
	cargo build --locked --release --target-dir "$(CARGO_TARGET_DIR)" --manifest-path rust/server-migrate/Cargo.toml
	mkdir -p bin
	install -m 0755 "$(CARGO_TARGET_DIR)/release/bugsnitch-server-migrate" bin/bugsnitch-server-migrate

provider:
	cargo build --locked --release --target-dir "$(CARGO_TARGET_DIR)" --manifest-path rust/provider/Cargo.toml
	mkdir -p bin
	install -m 0755 "$(CARGO_TARGET_DIR)/release/bugsnitch-provider" bin/bugsnitch-provider

test: journal server
	cargo test --locked --workspace --target-dir "$(CARGO_TARGET_DIR)"
	$(TEST_HELPERS) go test $(GO_TEST_FLAGS) ./...

checkout-deps:
	sh scripts/checkout-acceptance check-browser
	$(MAKE) journal server
	npm --prefix web ci
	npm --prefix examples/checkout ci
	npm --prefix examples/checkout run build:sdk

checkout-acceptance: checkout-deps
	$(TEST_HELPERS) sh scripts/checkout-acceptance

ifndef BUGSNITCH_INCIDENT_BINARY
factory-tests: runner
endif
factory-tests:
	python3 -B scripts/test_factory_progression.py
	python3 -B scripts/test_progression_transitions.py
	python3 -B scripts/test_factory_pilot.py
	python3 -B scripts/test_factory_stage.py
	python3 -B scripts/test_factory_study.py
	python3 -B scripts/test_historical_pilot.py
	python3 -B scripts/test_pilot_corpus.py
	python3 -B scripts/test_incident_batch.py
	python3 -B scripts/test_production_health.py
	python3 -B scripts/test_incident_driver.py
	python3 -B deploy/test_portal_rollout.py
	node --test web/tests/checkout-oracle.test.mjs web/tests/portal-route.test.mjs

factory-acceptance: checkout-deps
	$(TEST_HELPERS) sh scripts/checkout-acceptance factory "$(FACTORY_OUTPUT)"

macos: macos-arm64 macos-amd64

macos-arm64 macos-amd64:
	CARGO_TARGET_DIR="$(CARGO_TARGET_DIR)" python3 scripts/package-runner.py $(patsubst macos-%,%,$@)

plugin:
	python3 scripts/package-plugin.py
