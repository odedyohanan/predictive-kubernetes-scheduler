SHELL := /bin/bash
include infrastructure/versions.env
export

UV ?= uv

.DEFAULT_GOAL := help

.PHONY: help setup lint fmt test test-integration doctor \
        cluster-up cluster-down cluster-status trace infra-up infra-down experiment smoke clean

help: ## Show available targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

setup: ## Create the virtualenv from the lock file
	$(UV) sync --frozen

lint: ## Static checks (ruff)
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-format
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

test: ## Unit tests (no cluster needed)
	$(UV) run pytest

test-integration: ## Integration tests (needs `make cluster-up`)
	$(UV) run pytest -m integration

doctor: ## Check local tooling against pinned versions
	$(UV) run pks doctor

# ---- KWOK cluster --------------------------------------------------------------------------------
TOPOLOGY ?= scenarios/topologies/small.yaml

cluster-up: ## Create the KWOK cluster, e.g. make cluster-up TOPOLOGY=scenarios/topologies/small.yaml
	$(UV) run pks cluster-up --topology $(TOPOLOGY)

cluster-down: ## Delete the KWOK cluster
	$(UV) run pks cluster-down

cluster-status: ## Show nodes and KWOK configs
	$(UV) run pks cluster-status

# ---- Workload traces -----------------------------------------------------------------------------
SCENARIO ?= scenarios/stable.yaml
SEED ?= 42

trace: ## Generate a seeded trace, e.g. make trace SCENARIO=scenarios/bursty.yaml SEED=7
	$(UV) run pks trace --scenario $(SCENARIO) --seed $(SEED)

# ---- Implemented in later Phase A steps -------------------------------------------------------
infra-up: ## Start Prometheus, Grafana, kube-state-metrics (Step 4)
	@echo "not implemented yet (Phase A step 4)"; exit 1

infra-down: ## Stop the observability stack (Step 4)
	@echo "not implemented yet (Phase A step 4)"; exit 1

experiment: ## Run an experiment, e.g. make experiment SCENARIO=scenarios/stable.yaml SEED=42 (Step 6)
	@echo "not implemented yet (Phase A step 6)"; exit 1

smoke: ## End-to-end smoke test (Step 8)
	@echo "not implemented yet (Phase A step 8)"; exit 1

clean: ## Remove caches (keeps results/)
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
