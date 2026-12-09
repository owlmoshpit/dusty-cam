# dusty-cam: top-level test and check targets. Each part also has its own
# README with the full commands; these are the ones CI and `make test` run.

PYTHON  ?= python3
UV      ?= uv
PYTEST  := $(UV) run --no-project --with pytest python -m pytest -p no:cacheprovider -q

.PHONY: help test test-firmware test-contracts test-hub test-cli test-phone \
        privacy site-check contracts sync-mesh

help:
	@echo "make test            firmware + contracts + hub + cli (no board, no SDK needed)"
	@echo "make test-firmware   firmware pytest and the ESP-IDF host unittests"
	@echo "make test-contracts  contract tests and generated-file freshness"
	@echo "make test-hub        experimental hub (creates hub/.venv with uv sync)"
	@echo "make test-cli        dusty cam plugin tests and entry-point check"
	@echo "make test-phone      phone host tests (needs JDK 17)"
	@echo "make privacy         privacy scan (required before every push)"
	@echo "make site-check      validate site/ pages and the pinned firmware"
	@echo "make contracts       regenerate contracts/gen and its consumer copies"
	@echo "make sync-mesh       vendor mesh/lines.toml from the dusty core checkout"

test: test-firmware test-contracts test-hub test-cli

test-firmware:
	cd firmware && $(UV) run --no-project --with pytest --with cryptography \
		python -m pytest -p no:cacheprovider -q runtime/tests cameras/ contracts/tests
	cd firmware && $(PYTHON) -m unittest discover -s runtime/espidf/tests -q

test-contracts:
	cd contracts && $(PYTEST) tests
	$(PYTHON) contracts/tools/contractgen --check

test-hub:
	$(MAKE) -C hub venv test

test-cli:
	$(PYTEST) cli/tests
	$(UV) run --no-project --with ./cli python -c "from importlib.metadata import entry_points as e; \
		p = [x for x in e(group='dusty.plugins') if x.name == 'cam']; \
		assert p and p[0].value == 'dusty_cam.plugin', p; print('dusty.plugins: cam ->', p[0].value)"
	$(UV) run --no-project --with ./cli dusty-cam --help >/dev/null && echo "dusty-cam --help: ok"

test-phone:
	$(MAKE) -C phone test

privacy:
	$(PYTHON) tools/privacy_check.py .

site-check:
	$(MAKE) -C site check

contracts:
	$(PYTHON) contracts/tools/contractgen

sync-mesh:
	tools/sync-mesh-contract.sh
