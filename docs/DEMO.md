# AXIOM demo guide (v2.1.3)

A 10-minute live demo, plus the numbers, honest limits and likely questions.

## One-line pitch
AXIOM finds the risky code in a codebase before it ships. It shows why the code is risky, what
breaks if it changes, and a fix that has been checked to compile. It runs on your machine, and
your source never leaves it.

## Before the demo (30 minutes before)
On the demo laptop, `axiom-up` / `axiom-down` (in `~/.local/bin`) start and stop the backend and the
dashboard together. They use port **8100**, because a local k3s app already holds 8000. VS Code's
`axiom.serverUrl` is set to match.

```bash
cd ~/Desktop/AXIOM
.venv/bin/axiom version                        # AXIOM 2.1.3
ls /tmp/claude-1000/corpus                     # demo repos; if missing:
.venv/bin/python scripts/eval_corpus.py --cache /tmp/claude-1000/corpus   # re-clones them (~2 min)
axiom-up                                       # API on 127.0.0.1:8100 + dashboard on http://localhost:5173
axiom-down                                     # stop both after the demo
```
- Close heavy apps and switch the laptop to performance mode (see Speed below).
- Open the dashboard at exactly http://localhost:5173 (not 127.0.0.1), add the demo project with
  the **Add project** form, and let it finish analysing before you start.
- Open these tabs in advance: the GitHub Release page
  (github.com/PRATHVI9607/AXIOM/releases) and the Marketplace page
  (marketplace.visualstudio.com/items?itemName=LokiPrathvi.axiom-intelligence).
- Do a full dry run once.

## Runtime tracing (optional, Linux)

```bash
.venv/bin/axiom trace          # asks for sudo; leave it running (Ctrl-C to stop)
.venv/bin/axiom trace --stop   # or stop it from another terminal
```

Needs the distro's BCC Python bindings and `sudo`; without them AXIOM stays static-only. Run your
code, then analyze the project. Settings shows the tracer status and the function panel shows a
Runtime section. Every start issues a new token; the API picks it up by itself.

**Trust assumption:** root runs your Python environment and the AXIOM code in it. Anything that can
write to them (any process of your user, for a venv in your home) gets root at the next
`axiom trace`. Use it only where your user is already trusted with sudo, or install AXIOM in a
root-owned environment.

Data is matched to functions by process name equal to the file stem, so a script
`pay.py` must run as process `pay` to show up (experimental). Run `axiom serve` as the same user.

## The 10-minute flow

| Time | Show | Say |
|---|---|---|
| 0:00 | Title / repo | "Code review misses things, and security scanners bury you in noise. AXIOM answers three questions: is this code risky, why, and what breaks if I touch it?" |
| 1:00 | `axiom check /tmp/claude-1000/corpus/dvna` | "dvna is a deliberately vulnerable Node app. AXIOM finds SQL injection, command injection, eval, insecure deserialisation, XXE and a hardcoded session secret. It fails the check with exit code 1, so it can block a PR." |
| 2:30 | `axiom check /tmp/claude-1000/corpus/requests` | "The same tool on a clean, popular library: nothing at the gate. Low noise is the point." |
| 3:30 | Dashboard → Overview → Security page | The health score, top risks, and for each finding: the signal, a plain-English why, and the risk breakdown. |
| 5:00 | Graph Explorer → pick a risky function → blast radius | "Here is everything upstream that breaks if this function changes, with the actual call paths." |
| 6:30 | Security → a finding with a verified patch → diff | "The fix is a minimal AST edit. It only counts as *verified* if it compiles, removes the pattern and leaves everything else identical." |
| 7:30 | Insights → Dead code, Call cycles (with "cut here"), Hotspots, Duplicates | "Beyond security: what's safe to delete, which cycles to break and where, and which functions are risky because everything depends on them." |
| 8:30 | VS Code with the extension installed | Inline risk markers, the sidebar risk view and blast radius on the current function. |
| 9:15 | `axiom check . --base origin/main` / the GitHub Action | "In CI it scans only what the PR changed and fails only on high or critical findings." |
| 9:45 | Close | "Measured, not claimed: every documented vulnerability found across five vulnerable apps, and zero false alarms on clean popular repos." |

If the dashboard breaks mid-demo, switch to the CLI. `axiom check`, `axiom insights` and
`axiom deadcode` tell the whole story without a server.

## Numbers (measured 2026-12-10)

**Accuracy** (`scripts/eval_corpus.py`): ground truth comes from each app's docs and code, not
from AXIOM's output.

| Repo | Type | Found | Precision | Recall |
|---|---|---|---|---|
| DSVW | vulnerable (Python) | 1 finding covering 15 vulns | 1.00 | 1.00 |
| dvna | vulnerable (Node) | 8 | 1.00 | 1.00 |
| Vulnerable-Flask-App | vulnerable (Flask) | 8 | 1.00 | 1.00 |
| PyGoat | vulnerable (Django/Flask labs) | 17 | 0.94 | 1.00 |
| NodeGoat | vulnerable (Express) | 13 | 0.92 | 1.00 |
| **All 5 vulnerable apps** | | 47 | **0.96** | **1.00** |
| click, requests, express | clean, popular | 0 at the gate | | 0 false alarms |

- **Recall 1.00:** AXIOM finds every vulnerability the apps' own docs list.
- **Precision 0.96:** two reported findings are not labelled (a PyGoat lock file and a NodeGoat Grunt task).
  Measured 2026-12-31; details and the much lower real-CVE recall are in `eval/PRECISION.md`.
- **Before this release cycle:** recall was 0.40 and precision 0.33 on the first three apps.

**Speed** (measured 2026-12-10, laptop in *performance* power mode): Django has 2,943 Python
files, of which about 940 are scanned by default (tests skipped).

| Run | Time |
|---|---|
| 1 CPU core | 3.4 s |
| 1 core, `--include-tests` | 11.5 s |
| 8 cores (`--jobs 8`), first run | 1.8 s |
| 8 cores, re-run (content cache) | 1.6 s |
| requests / click, 1 core | 0.23 s / 0.36 s |

In *quiet* power mode the CPU is held at 0.9 GHz and every time is about 4× slower. Switch modes
before the demo: `echo performance | sudo tee /sys/firmware/acpi/platform_profile`.

**Quality:**
- 573 backend tests, 91% coverage, lint and mypy clean.
- 25 browser end-to-end tests on the dashboard, plus 2 against a real running server.
- 14 extension tests.
- CI runs on Python 3.11, 3.12 and 3.13 plus Postgres.

## What makes it different (talking points)
- **Taint-aware, not grep:** a dangerous call is flagged only when request data actually reaches
  it. That's why clean repos stay quiet.
- **Blast radius:** few scanners tell you who breaks upstream.
- **Verified patches:** each fix is compiled and checked to change nothing else.
- **Local-first:** it binds to 127.0.0.1 by default, source code is never sent to remote APIs,
  and auth plus RS256 keys are required before it will listen on a network.
- **Everywhere:** CLI, GitHub Action (SARIF), dashboard, VS Code extension and Docker/Helm.

## Honest limits (say these before someone asks)
- **Analysis depth:** taint tracking follows a function plus chains of helpers in the same
  Python file (up to 4 calls deep), and across files through explicit imports with
  `AXIOM_CROSS_FILE_TAINT=true`. It is not whole-program dataflow: values stored in objects or
  databases are not followed. JS taint knows Express/Fastify `req` and Koa `ctx`.
- **"Verified" patch:** it compiles, the pattern is gone, and untouched code is byte-identical. It
  does not prove behaviour is unchanged: `eval` becomes `literal_eval`, `md5` becomes `sha256`
  (stored digests change), and `yaml.load` becomes `safe_load`. Verified patches are Python only.
- **Known misses:** injection stored in a database and used later, DOM XSS where the URL value
  is read in a different function from the one writing the HTML,
  and `.h` files are parsed as C++.
- **Graph-based features** (blast radius, dead code) use name-based call resolution without type
  inference. Treat them as strong estimates, not proofs.
- **"Risk" is a calibrated score from weighted signals,** not a trained model's probability.

## Likely questions
- **"How is this different from Semgrep or CodeQL?"** AXIOM adds blast radius, verified patches
  and code-health insights in one local tool, with a measured false-alarm rate of zero on clean
  repos. It is not a replacement for CodeQL's deep cross-file dataflow.
- **"Does my code leave my machine?"** No. Remote embedders only get a source-free descriptor.
- **"How do you know the accuracy numbers are real?"** Run `scripts/eval_corpus.py`. Every repo is
  pinned to a commit, and the ground truth is in `eval/corpus.yaml`.
- **"What languages?"** Python, JavaScript/TypeScript (incl. JSX/TSX), Go, Java, C, C++ and Rust for
  parsing and the graph. Security rules are deepest for Python and JS/TS.
- **"Can I install it?"** Yes: the GitHub Release has the wheel and the `.vsix`, the Docker image
  is `ghcr.io/prathvi9607/axiom:2.1.3`, and the extension is on the Marketplace as
  `LokiPrathvi.axiom-intelligence`.

## JS/TS call graph: boosted tier

`AXIOM_TYPESCRIPT=/path/to/node_modules/typescript` (needs `node`) lets the TypeScript compiler
resolve calls on top of the built-in analysis. `AXIOM_TYPESCRIPT=project` loads the analysed
project's own copy, which runs that project's code: use it only for repositories you trust.
