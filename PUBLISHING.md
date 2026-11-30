# Publishing AXIOM to PyPI

The distribution is **`loki-axiom`**; the import package and the CLI command are `axiom`.

## One-time

1. Accounts on https://pypi.org and https://test.pypi.org; create an API token for each
   (scope to the project after the first upload).
2. Export `TWINE_USERNAME=__token__` and `TWINE_PASSWORD=pypi-...` (or use `~/.pypirc`). Never commit tokens.

## Release

```bash
# 1. bump `version` in pyproject.toml, k8s/helm/axiom/Chart.yaml and values.yaml image.tag
make build-wheel          # dist/loki_axiom-X.Y.Z-py3-none-any.whl + sdist
twine check dist/loki_axiom-*
make publish-test         # TestPyPI first
pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ loki-axiom
axiom version
make publish
git tag vX.Y.Z && git push --tags
```

PyPI refuses to re-upload a version, so always bump.

## What the wheel contains

Pure-Python wheel (`py3-none-any`), license `LicenseRef-Proprietary` (SPDX, needs setuptools >= 77). Besides the
`axiom/` modules it ships, via `[tool.setuptools.package-data]`:

- `axiom/models/gnn_v1.npz` (bundled GNN weights)
- `axiom/migrations/` (`env.py`, `script.py.mako`, `versions/*.py`), so `axiom serve` / `axiom migrate` work after a bare install
- `axiom/ebpf/syscall_tracer.bpf.c` (compiled at runtime by BCC)

It does not contain tests, the dashboard, the VS Code extension or `axiom-action/`.
`tests/unit/test_wheel_contents.py` (marker `slow`) builds the wheel and asserts this; CI runs it.
`alembic.ini` is only for developers running `alembic` from a checkout.

Optional extras: `[ml]` (torch, torch-geometric, sentence-transformers), `[ebpf]` (BCC), `[dev]`.

## Container image

`docker build -t ghcr.io/prathvi9607/axiom:X.Y.Z .` then `docker push`. GHCR names must be lowercase.

## VS Code extension

Separate flow: `cd vscode-extension && npx vsce package` (and `vsce publish` with a Marketplace publisher + token).
