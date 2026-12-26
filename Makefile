export PYTHONPATH := backend:.
export PATH := $(CURDIR)/.venv/bin:$(PATH)
.PHONY: bootstrap test contract dev demo
bootstrap:
	uv sync --frozen
	cd web && npm ci --ignore-scripts --no-fund --no-audit && npm run build
contract:
	.venv/bin/python scripts/validate.py --content-only
	cd web && npm test && npm run build
test: contract
	.venv/bin/python -m pytest -q
dev:
	.venv/bin/python -m closure serve
demo:
	.venv/bin/python -m closure demo

.PHONY: local acceptance
local:
	.venv/bin/python scripts/local.py
acceptance:
	.venv/bin/python scripts/acceptance.py
