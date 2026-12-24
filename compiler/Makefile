# Single entry point for every quality gate. `make check` runs them all.
UV ?= uv
RUN := $(UV) run --frozen

.PHONY: setup lint format format-check typecheck architecture test test-unit test-integration \
        test-e2e test-property coverage build audit graph check clean

setup:            ## Create the virtualenv with dev dependencies and install git hooks
	$(UV) sync --all-extras --group tools
	$(RUN) pre-commit install

lint:             ## Ruff lint + format check
	$(RUN) ruff check .
	$(RUN) ruff format --check .

format:           ## Apply Ruff fixes and formatting
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

typecheck:        ## mypy --strict on sources and tests
	$(RUN) mypy

architecture:     ## Enforce module layering and forbidden imports
	$(RUN) lint-imports

test:             ## All tests
	$(RUN) pytest -q

test-unit:
	$(RUN) pytest -q tests/unit tests/property

test-integration:
	$(RUN) pytest -q tests/integration

test-e2e:
	$(RUN) pytest -q tests/e2e

coverage:         ## Tests with branch coverage (fails under the threshold in pyproject)
	$(RUN) coverage run -m pytest -q
	$(RUN) coverage report

build:            ## Build sdist and wheel
	$(UV) build

audit:            ## Known-vulnerability audit of the locked dependencies
	$(UV) export --frozen --all-extras --no-hashes --no-emit-project -o .audit-requirements.txt
	$(RUN) pip-audit --strict --no-deps --disable-pip -r .audit-requirements.txt
	rm -f .audit-requirements.txt

graph:            ## Rebuild the Graphify code graph locally (AST only, no LLM, no network)
	$(UV) run --frozen --group tools graphify update . --no-cluster --force
	$(UV) run --frozen --group tools graphify god-nodes --top 15

check: lint typecheck architecture coverage   ## Everything CI runs

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage dist build graphify-out
