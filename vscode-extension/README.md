# AXIOM Code Intelligence — VS Code Extension

Inline failure-risk scoring and blast-radius prediction for your code, powered by a local AXIOM backend.

## Requirements
- Python 3.11+ and the AXIOM backend: `pip install loki-axiom`

## Quick start
1. Install the backend: `pip install loki-axiom`.
2. Open a folder in VS Code.
3. Open the **AXIOM** sidebar and click **Scan workspace**.

The extension starts `axiom serve` on 127.0.0.1 for you (`axiom.autoStartBackend`) and creates the project itself. Nothing else to set up. Its database lives in the extension's private storage, not in your project.

## Features
- Risk dots per function (green / amber / red) and hover cards
- Sidebar with workspace health and the highest-risk functions
- Blast radius: which callers break if a function fails
- Quick fixes for Python: preview an AXIOM patch as a diff, apply it if verified (see below)
- Dead-code hints and tests affected by your changes
- On save, shows the file's updated risk and what each edited function can break (needs a running backend; never starts one)

## Commands
| Command | What it does |
|---|---|
| AXIOM: Scan Workspace | Scan and show results in the sidebar |
| AXIOM: Analyze Current File | Re-analyze the active file |
| AXIOM: Analyze Workspace | Re-analyze all files |
| AXIOM: Show Blast Radius | Callers that break if the function at the cursor fails |
| AXIOM: Break This Function | Makes the function fail in a copy of the project, runs your tests there and lists what really fails (Python 3.12+, needs `axiom.testCommand`) |
| AXIOM: Fix this function | Preview and apply fixes for the function at the cursor (Python) |
| AXIOM: Tests For Changes | Tests affected by your git diff |
| AXIOM: Open Dashboard / Show Insights | Open the web dashboard (see below) |
| AXIOM: Set API Token | Store a token for an authenticated server |
| AXIOM: Set Project Id | Pin the project id for this workspace |

## Quick fixes (Python)
On a line with an AXIOM risk warning (a function's first line), open the light bulb in a saved file and pick **Find fixes for this line**, or press Ctrl+. to list them directly. Nothing is sent to the backend until you do. For other lines, run **AXIOM: Fix this function**.

- **Apply verified fix** shows the diff, then asks to Apply or Reject. Apply edits the buffer (not saved; undo works).
- **Show fix diff** is for unverified suggestions. It never changes the file.

A fix is refused if the file changed after it was made; save and re-run. The backend must see the same files as the editor.

## Settings
`axiom.serverUrl` (default `http://localhost:8000`), `axiom.autoStartBackend`, `axiom.useWorkspaceVenv` (off: a workspace `.venv` is never run unless enabled), `axiom.backendCommand`, `axiom.pythonPath`, `axiom.testCommand` (empty: nothing runs your tests), `axiom.embedProvider`, `axiom.projectId`, `axiom.riskThreshold.warning`, `axiom.riskThreshold.error`, `axiom.autoAnalyzeOnSave`, `axiom.dashboardUrl` (default `http://localhost:5173`).

## Dashboard (optional)
The dashboard is a separate web app. From the AXIOM repo run `cd dashboard && npm run dev`, then open http://localhost:5173. If it is not running, the dashboard commands tell you how to start it.

Repo: https://github.com/PRATHVI9607/AXIOM
