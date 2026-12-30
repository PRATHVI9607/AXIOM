# Makefile — common AXIOM developer commands. Run `make help` to list them.
.DEFAULT_GOAL := help
.PHONY: help install run run-dev test migrate lint build-ext build-dash setup-ebpf trace serve build-binary build-wheel publish publish-test keys check

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
	  awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install:  ## Install all Python dependencies (base + dev)
	pip install -e ".[dev]"

keys:  ## Generate RS256 JWT keys + eBPF tracer token into ./secrets (used by docker compose)
	mkdir -p secrets && openssl genrsa -out secrets/jwt_private.pem 2048 && \
	  openssl rsa -in secrets/jwt_private.pem -pubout -out secrets/jwt_public.pem && chmod 600 secrets/jwt_private.pem && \
	  openssl rand -hex 32 > secrets/ebpf_token && chmod 600 secrets/ebpf_token

run:  ## Start full stack with Docker Compose (run `make keys` once first)
	docker compose up --build

check:  ## Offline AXIOM risk gate on this repo
	axiom check . --threshold 0.7

run-dev:  ## Start backend in hot-reload mode (127.0.0.1)
	axiom serve --reload

serve:  ## Start backend via the axiom CLI (validates config, migrates, serves)
	axiom serve

build-binary:  ## Build a standalone backend binary with PyInstaller (dist/axiom)
	pip install pyinstaller
	pyinstaller packaging/axiom.spec --distpath dist --workpath build/pyi --noconfirm

build-wheel:  ## Build sdist + wheel into dist/ (as loki-axiom)
	pip install --upgrade build
	rm -rf dist/*.whl dist/*.tar.gz
	python -m build

publish-test:  ## Upload to TestPyPI (verify before the real thing)
	pip install --upgrade twine
	twine upload --repository testpypi dist/loki_axiom-*

publish:  ## Upload to PyPI (needs a token; see PUBLISHING.md)
	pip install --upgrade twine
	twine upload dist/loki_axiom-*

test:  ## Run all tests with coverage
	pytest --cov=axiom --cov-fail-under=80 -m "not slow"

migrate:  ## Run Alembic migrations to latest
	axiom migrate

lint:  ## Run ruff + black + isort + mypy
	ruff check axiom tests scripts
	black axiom tests scripts
	isort axiom tests scripts
	mypy axiom

build-ext:  ## Build VS Code extension
	cd vscode-extension && npm ci && npm run compile

build-dash:  ## Build React dashboard
	cd dashboard && npm ci && npm run build

setup-ebpf:  ## Install BCC in WSL for the real eBPF tracer (run once)
	wsl.exe -e bash -lc "cd \$$(wslpath '$(CURDIR)') && bash scripts/setup_ebpf_wsl.sh"

trace: export WSLENV := AXIOM_EBPF_TOKEN/u
trace:  ## Start the eBPF tracer inside WSL (set AXIOM_EBPF_TOKEN so a Windows API shares it)
	wsl.exe -e bash -lc "cd \$$(wslpath '$(CURDIR)') && python3 -m axiom.cli trace"
