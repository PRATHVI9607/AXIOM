"""Fetch the held-out CVE files named in manifest.json (bare fetch + cat-file, never executed).

Usage: python -I eval/cve_detect/heldout/fetch.py DATA_DIR   (a new, empty directory)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

FLASK = "49943b5a94413a530761350f04e896f76e8d620e"  # the third clean repo, beside the corpus two


def git(repo: Path, *args: str) -> bytes:
    """Run git on a bare repo, https only, no prompts."""
    safe = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]
    return subprocess.run(
        ["git", "--git-dir", str(repo), *safe, *args],
        capture_output=True,
        check=True,
        timeout=180,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    ).stdout


def fetch(data: Path, row: dict[str, Any]) -> str | None:
    """Write the pre-fix version of one fix commit's files; returns an error message."""
    bare, out = data / "git" / str(row["i"]), data / "cve" / str(row["i"])
    try:
        bare.mkdir(parents=True)
        git(bare, "init", "--bare", "-q")
        git(bare, "remote", "add", "origin", f"https://github.com/{row['repo']}.git")
        flags = ["-q", "--depth", "2", "--no-tags", "--filter=blob:limit=1500001"]
        git(bare, "fetch", *flags, "origin", row["commit"])
        for path in row["hunks"]:
            target = (out / path).resolve()
            if not target.is_relative_to(out.resolve()):
                return f"{row['repo']}: path escapes: {path}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git(bare, "cat-file", "blob", f"{row['commit']}^:{path}"))
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{row['repo']}@{row['commit'][:10]}: {exc}"
    finally:
        shutil.rmtree(bare, ignore_errors=True)
    return None


def main() -> int:
    """Fetch every manifest row and the pinned flask checkout."""
    data = Path(sys.argv[1]).resolve()
    rows = json.loads(Path(__file__).with_name("manifest.json").read_text())
    with ThreadPoolExecutor(8) as pool:
        errors = [e for e in pool.map(lambda r: fetch(data, r), rows) if e]
    flask = data / "flask"
    subprocess.run(
        ["git", "clone", "-q", "https://github.com/pallets/flask", str(flask)], check=True
    )
    subprocess.run(["git", "-C", str(flask), "checkout", "-q", FLASK], check=True)
    print(*errors, f"{len(rows) - len(errors)}/{len(rows)} fetched", sep="\n")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
