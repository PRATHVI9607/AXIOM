// python.ts — picks the Python that starts the real backend for the e2e run.
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join, resolve } from "node:path";

/** `AXIOM_E2E_PYTHON` alone when set; else the checkout's venv, the interpreter behind `axiom` on PATH, then PATH. */
export function candidates(repo: string, env: NodeJS.ProcessEnv = process.env): string[] {
  if (env.AXIOM_E2E_PYTHON) return [env.AXIOM_E2E_PYTHON];
  const venvs = [join(repo, ".venv/bin/python")];
  try {
    // a git worktree has no venv of its own: the main checkout's serves
    const common = execFileSync("git", ["-C", repo, "rev-parse", "--git-common-dir"], { stdio: "pipe" }).toString().trim();
    venvs.push(join(resolve(repo, common), "..", ".venv/bin/python"));
  } catch {
    /* not a git checkout */
  }
  const script = (env.PATH ?? "").split(delimiter).map((d) => join(d, "axiom")).find((p) => existsSync(p));
  const shebang = script ? /^#!(\S*python[\d.]*)\s*$/.exec(readFileSync(script, "utf8").split("\n")[0])?.[1] : undefined;
  return [...venvs.filter((p) => existsSync(p)), ...(shebang ? [shebang] : []), "python3", "python"];
}

/** The `sys.executable` of the first candidate that can run this checkout's backend and fixtures. */
export function findPython(repo: string, tried = candidates(repo)): string {
  for (const python of tried) {
    try {
      return execFileSync(python, ["-c", "import sys, axiom.cli, uvicorn, pytest_cov; print(sys.executable)"], {
        cwd: tmpdir(),
        env: { ...process.env, PYTHONPATH: repo },
        stdio: "pipe",
      })
        .toString()
        .trim();
    } catch {
      /* try the next one */
    }
  }
  throw new Error(`No Python can run the AXIOM backend (tried ${tried.join(", ")}). Create ${repo}/.venv and \`pip install -e ".[dev]"\`, or set AXIOM_E2E_PYTHON.`);
}
