# AXIOM — Setup & Usage

## 1. Install

Python 3.11+ (tested 3.11-3.13). Node 22 only for the dashboard and extension.

```bash
pip install loki-axiom                      # users
python -m venv .venv && .venv/bin/pip install -e ".[dev]"   # contributors (Windows: .venv\Scripts\)
```

Optional extras: `loki-axiom[ml]` (torch-geometric model), `loki-axiom[ebpf]` (BCC, Linux).

## 2. Run the backend

```bash
axiom serve                 # 127.0.0.1:8000; validates config, runs migrations, then serves
axiom migrate               # migrations only
```

Configuration is via environment / `.env` (see `.env.example`). Everything is read in `axiom/core/config.py`.
`axiom serve --host 0.0.0.0` needs `AXIOM_AUTH_REQUIRED=true` plus RS256 keys; otherwise it exits with
code 2 and says why. Use Postgres by setting `DATABASE_URL=postgresql+asyncpg://...`.

Embeddings: default provider is Ollama; set `AXIOM_EMBED_PROVIDER=local` for the built-in hash embedder
(no network), or `AXIOM_AIR_GAPPED=true`.

## 3. Analyze a project

- **Offline CLI** (no server): `axiom analyze .` prints health and the top-risk functions
  (`--top 25 --json report.json`). `axiom check . --base origin/main` is the CI gate.
- **Against a server**: create a project, then `POST /api/v1/analyze/workspace?project_id=...`; poll
  `GET /api/v1/analyze/jobs/{job_id}` or listen on `/ws/{project_id}`. `scripts/analyze.py PATH` and
  `scripts/demo.py` do this and print a ready dashboard link.

## 4. Dashboard

```bash
cd dashboard && npm ci && npm run dev       # http://localhost:3000, proxies to :8000
```

## 5. VS Code extension

```bash
cd vscode-extension && npm ci && npm run compile    # F5 launches an Extension Development Host
```

Click the AXIOM icon in the activity bar, then "Scan workspace". The extension starts `axiom serve`
if no backend is running (`axiom.autoStartBackend`, `axiom.backendCommand`). For a shared server set
`axiom.serverUrl` and run `AXIOM: Set API Token`.

## 6. eBPF runtime tracing (optional, Linux/WSL2)

```bash
bash scripts/setup_ebpf_wsl.sh                                  # installs BCC (once)
sudo python3 -m axiom.workers.ebpf_worker --port 8770           # privileged, separate process
```

The API reads counts from `127.0.0.1:8770`. If the tracer is down AXIOM runs static-only.

## 7. Reading results

| Output | Meaning |
|---|---|
| Health 0-1 | codebase-wide score (1 = low risk) |
| Function risk 0-1 | >=0.6 review, 0.3-0.6 watch, <0.3 fine (heuristic) |
| Blast radius | callers (upstream) that can fail if this function fails, with the real call path |
| Patch `verified` | patched file compiles and the pattern no longer matches. Review the diff anyway. |

## 8. Tests

```bash
pytest -m "not slow"                       # unit + integration
pytest tests/e2e -m e2e                    # server subprocess
pytest tests/unit/test_wheel_contents.py -m slow
```

## 9. Troubleshooting

- `axiom serve` exits 2: read the message; usually a non-loopback bind without auth/keys.
- Migration failed: check `DATABASE_URL` and DB reachability, then `axiom migrate`.
- Graph 404: no analysis yet; run a workspace analysis.
- Slow analysis: no Ollama; use `AXIOM_EMBED_PROVIDER=local`.
