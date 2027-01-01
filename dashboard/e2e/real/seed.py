"""Builds the e2e fixtures: two local users and a small git repository with recorded coverage."""

import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from axiom.core.security import hash_password

REPO = Path(__file__).resolve().parents[3]
TMP = Path(os.environ["AXIOM_E2E_TMP"])
ROOT, OTHER = TMP / "projects" / "shop", TMP / "projects" / "other"

FILES = {
    "pkg/__init__.py": "",
    "pkg/prices.py": (
        "def net(x):\n    return x * 2\n\n\ndef gross(x):\n    return net(x) + 1\n\n\n"
        "def invoice(x):\n    return gross(x) * 3\n\n\ndef unrelated():\n    return 0\n"
    ),
    "tests/__init__.py": "",
    "tests/test_net.py": (
        "from pkg.prices import invoice\n\n\ndef test_invoice():\n    assert invoice(1) == 9\n"
    ),
    "tests/test_other.py": (
        "from pkg.prices import unrelated\n\n\ndef test_unrelated():\n    assert unrelated() == 0\n"
    ),
    "pkg/db.py": (
        "import sqlite3\n\n\ndef find(path, name):\n"
        "    cur = sqlite3.connect(path).cursor()\n"
        "    cur.execute(\"SELECT * FROM users WHERE name = '%s'\" % name)\n"
        "    return cur.fetchall()\n"
    ),
    ".gitignore": ".coverage*\n__pycache__/\n.pytest_cache/\n.axiom/\n",
    # enough files for a second page of findings
    **{f"extra/mod{i:02}.py": f"def job_{i:02}(x):\n    return x + {i}\n" for i in range(20)},
}


def run(*cmd: str) -> None:
    """Run in the fixture repository, failing loudly."""
    subprocess.run(cmd, cwd=ROOT, check=True)


def main() -> None:
    """Create users `owner` and `stranger`, the repository and the stranger's folder."""
    password = hash_password(os.environ["AXIOM_E2E_PASSWORD"])
    with closing(sqlite3.connect(TMP / "axiom.db")) as db, db:
        db.executemany(
            "INSERT INTO users (id, username, email, password_hash, role) VALUES (?, ?, ?, ?, ?)",
            [
                (f"e2e-{n}", n, f"{n}@example.com", password, "developer")
                for n in ("owner", "stranger")
            ],
        )
    for name in ("insights", "equiv"):
        shutil.copytree(REPO / "tests" / "fixtures" / name, ROOT / name)
    for name, body in FILES.items():
        (ROOT / name).parent.mkdir(parents=True, exist_ok=True)
        (ROOT / name).write_text(body)
    OTHER.mkdir()
    (OTHER / "secret.py").write_text("def hidden():\n    return 1\n")
    git = ("git", "-c", "user.name=e2e", "-c", "user.email=e2e@example.com")
    run(*git, "init", "-q")
    run(*git, "add", "-A")
    run(*git, "commit", "-qm", "fixture")
    pytest = (sys.executable, "-m", "pytest", "-q", "--cov=.", "--cov-context=test", "tests")
    run(sys.executable, "-m", "axiom.cli", "impact", "--record-coverage", "--", *pytest)
    # the change under review (HEAD~1..HEAD); coverage above is tied to its base
    prices = ROOT / "pkg" / "prices.py"
    prices.write_text(prices.read_text().replace("x * 2", "x + x"))
    run(*git, "commit", "-qam", "change net")


main()
