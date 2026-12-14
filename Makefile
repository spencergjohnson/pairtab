SHELL = /usr/bin/env bash -o pipefail

default: help

PYTHON_PATHS = orchestrator/src mcp/pairtab tests browser-image/flows.py
ORCHESTRATOR_IMAGE = pairtab/orchestrator:latest
TEST_IMAGE = pairtab/test:local
# Tooling runs in the test image.
IN_TEST_IMAGE = docker run --rm -v "$(CURDIR)":/w -w /w \
	-e PYTHONPATH=/w/orchestrator/src:/w/mcp $(TEST_IMAGE)

.PHONY: default help check test logs \
	python/image python/check python/types python/format python/test python/test/e2e \
	web/deps web/check web/test web/build
.SILENT: help

help:
	@sed -n '/^\([a-z][^:]*\):.*/s//    make \1/p' $(MAKEFILE_LIST) \
		| grep -v -e 'make default' -e node_modules

check: python/check python/types web/check

test: python/test web/test

logs:
	docker compose logs -f --tail 100 orchestrator

python/image:
	docker image inspect $(ORCHESTRATOR_IMAGE) >/dev/null 2>&1 \
		|| docker build -q -t $(ORCHESTRATOR_IMAGE) orchestrator
	docker build -q -f tests/Dockerfile -t $(TEST_IMAGE) . >/dev/null

python/check: python/image
	$(IN_TEST_IMAGE) ruff check $(PYTHON_PATHS)
	$(IN_TEST_IMAGE) ruff format --check $(PYTHON_PATHS)

python/types: python/image
	$(IN_TEST_IMAGE) ty check

python/format: python/image
	$(IN_TEST_IMAGE) ruff check --fix $(PYTHON_PATHS)
	$(IN_TEST_IMAGE) ruff format $(PYTHON_PATHS)

python/test: python/image
	$(IN_TEST_IMAGE) python -m pytest -q tests --durations=5 --durations-min=0.2

# Rents browsers on the running stack.
python/test/e2e: python/image
	docker run --rm --network host -v "$(CURDIR)":/w -w /w \
		-e PYTHONPATH=/w/orchestrator/src:/w/mcp -e PAIRTAB_API_TOKEN \
		-e PAIRTAB_E2E=1 -e PAIRTAB_URL=http://127.0.0.1:9100 \
		$(TEST_IMAGE) python -m pytest -q tests/test_e2e.py

frontend/node_modules: frontend/package-lock.json
	cd frontend && npm ci
	touch frontend/node_modules

web/deps: frontend/node_modules

web/check: web/deps
	cd frontend && npm run typecheck

web/test: web/deps
	cd frontend && npm test

web/build: web/deps
	cd frontend && npm run build
