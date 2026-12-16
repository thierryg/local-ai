VENV ?= .venv
PY   := $(VENV)/bin/python

.PHONY: help dev lint test coverage integration clients iac iac-static docs-pdf docs-check clean

help:            ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

dev:             ## Create the virtualenv (uv) with dev dependencies
	uv venv -p 3.12 $(VENV)
	uv pip install -p $(VENV) -e . --group dev

lint:            ## ruff + mypy --strict
	$(VENV)/bin/ruff check src tests
	$(VENV)/bin/ruff format --check src tests
	$(VENV)/bin/mypy

test:            ## Unit tests with coverage
	$(PY) -m pytest --cov --cov-report=term-missing

integration:     ## Integration tests (containers; never the host)
	$(PY) -m pytest -m integration

clients:         ## Client smoke tests (only for installed clients)
	$(PY) -m pytest -m client

iac:             ## Ansible IaC: lint, contract, unit, Molecule (containers)
	tests/iac/run.sh

iac-static:      ## Ansible IaC static checks (no container)
	tests/iac/run.sh static

docs-pdf:        ## Documentation PDF, AI knowledge book, admin/user manuals (needs the docs extra)
	$(PY) scripts/docs_to_pdf.py all

docs-check:      ## Check documentation links and anchors (no rendering)
	$(PY) scripts/docs_to_pdf.py all --check

clean:           ## Remove caches
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov
