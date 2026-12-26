export PYTHONPATH := backend:.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
.PHONY: bootstrap test contract dev demo
bootstrap:
	uv sync --frozen
	cd web && npm ci --ignore-scripts --no-fund --no-audit && npm run build
contract:
	python scripts/validate.py --content-only
	cd web && npm test && npm run build
test: contract
	python -m pytest -q
dev:
	python -m closure serve
demo:
	python -m closure demo

.PHONY: local acceptance
local:
	python scripts/local.py
acceptance:
	python scripts/acceptance.py
