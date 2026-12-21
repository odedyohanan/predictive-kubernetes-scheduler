SHELL := /bin/bash
include infrastructure/versions.env
export

UV ?= uv

.DEFAULT_GOAL := help

.PHONY: help setup lint fmt test test-integration doctor \
        cluster-up cluster-down cluster-status trace infra-up infra-down infra-status experiment smoke clean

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

# ---- Observability (Docker Compose, outside the cluster) ----------------------------------------
KSM ?= 0

infra-up: ## Start Prometheus + Grafana and link them to the cluster (KSM=1 adds kube-state-metrics)
	$(UV) run pks infra-up $(if $(filter 1,$(KSM)),--with-ksm,)

infra-down: ## Stop the observability stack (keeps metric history)
	$(UV) run pks infra-down

infra-status: ## Show observability containers and Prometheus target health
	$(UV) run pks infra-status

# ---- Implemented in later Phase A steps -------------------------------------------------------

experiment: ## Run an experiment, e.g. make experiment SCENARIO=scenarios/stable.yaml SEED=42 (Step 6)
	@echo "not implemented yet (Phase A step 6)"; exit 1

smoke: ## End-to-end smoke test (Step 8)
	@echo "not implemented yet (Phase A step 8)"; exit 1

smoke-kuberep: ## Smoke trace replayed through KubeREP (needs kuberep[datasets] in the venv; own cluster)
	$(UV) run pytest -m integration tests/smoke/test_kuberep_smoke.py

clean: ## Remove caches (keeps results/)
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
