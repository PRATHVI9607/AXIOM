# Property check: methods, coroutines, explicit skip reasons, and no vacuous or forged passes.
from __future__ import annotations

import pytest

from axiom.core import sandbox
from axiom.core.config import get_settings
from axiom.services import property_check


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "false")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def check(orig: str, patched: str, name: str = "C.m") -> str:
    return property_check.check(orig, patched, name)


METHOD = """class C:
    SCALE = 2

    def __init__(self):
        self.total = 0

    def helper(self, x: int):
        return x * self.SCALE

    def m(self, x: int):
        self.total += x
        return self.helper(x)
"""


def test_method_equivalent_and_changed():
    assert check(METHOD, METHOD.replace("x * self.SCALE", "self.SCALE * x")) == "passed"
    assert check(METHOD, METHOD.replace("x * self.SCALE", "x + self.SCALE")).startswith("failed")


def test_method_state_change_fails():
    assert check(METHOD, METHOD.replace("self.total += x", "self.total -= x")).startswith("failed")


@pytest.mark.parametrize("deco", ["staticmethod", "classmethod"])
def test_static_and_class_methods(deco):
    first = "cls, " if deco == "classmethod" else ""
    code = f"class C:\n    @{deco}\n    def m({first}x: int):\n        return x + 1\n"
    assert check(code, code.replace("x + 1", "1 + x")) == "passed"
    assert check(code, code.replace("x + 1", "x + 2")).startswith("failed")


CORO = "async def f(x: int):\n    return x + 1\n"


def test_coroutine_runs_to_completion():
    assert check(CORO, CORO.replace("x + 1", "1 + x"), "f") == "passed"
    assert check(CORO, CORO.replace("x + 1", "x + 2"), "f").startswith("failed")


def test_async_method_with_asyncio():
    code = (
        "import asyncio\n\n\nclass C:\n    async def m(self, x: int):\n"
        "        await asyncio.sleep(0)\n        return x\n"
    )
    assert check(code, code.replace("return x", "return x + 1")).startswith("failed")
    assert check(code, code) == "passed"


BODY = "\n    def m(self, x: int):\n        return x\n"


@pytest.mark.parametrize(
    ("code", "name", "reason"),
    [
        ("class C(Base):" + BODY, "C.m", "base class"),
        ("@dec\nclass C:" + BODY, "C.m", "class decorator"),
        (
            "class C:\n    def __init__(self, db):\n        self.db = db\n" + BODY,
            "C.m",
            "constructor needs arguments",
        ),
        ("class C:\n    def __new__(cls):\n        return 1\n" + BODY, "C.m", "special method"),
        ("class C:\n    X = load()\n" + BODY, "C.m", "class attribute"),
        (
            "class C:\n    def __init__(self):\n        self.f = open('a')\n" + BODY,
            "C.m",
            "raises Sink",
        ),
        ("class C:\n    @property\n    def m(self):\n        return 1\n", "C.m", "decorated"),
        ("class C:\n    def __init__(self):\n        raise ValueError\n" + BODY, "C.m", "raises"),
        (
            "def f(x: int):\n    def g(y: int):\n        return y\n    return g(x)\n",
            "f.g",
            "nested",
        ),
        ("def f(x: dict):\n    return x\n", "f", "parameter"),
        ("def f(x: int):\n    yield x\n", "f", "reflection"),
        ("x = 1\n", "f", "not found"),
    ],
)
def test_unsupported_says_why(code, name, reason):
    out = check(code, code, name)
    assert out.startswith("skipped: ") and reason in out, out


@pytest.mark.parametrize(
    "body",
    [
        "    return x.missing\n",  # every input raises in both versions: nothing was compared
        "    raise ValueError(x)\n",
    ],
)
def test_always_raising_is_not_a_pass(body):
    code = f"def f(x: int):\n{body}"
    assert check(code, code, "f") == "skipped: every benign input raised"


def test_type_change_fails():
    orig = "def f(x: bool):\n    return 1\n"
    assert check(orig, orig.replace("return 1", "return True"), "f").startswith("failed")


def test_argument_mutation_is_compared_and_isolated():
    orig = "def f(x: list[str]):\n    return len(x)\n"
    patched = "def f(x: list[str]):\n    n = len(x)\n    x.append('a')\n    return n\n"
    assert check(orig, patched, "f").startswith("failed")
    assert check(patched, patched, "f") == "passed"


def test_address_in_result_is_not_compared():
    code = "class C:\n    def m(self, x: int):\n        return self\n"
    assert check(code, code).startswith("skipped: result has no stable value")


@pytest.mark.parametrize(
    "expr",
    [
        "(g.gi_frame for _ in [1])",
        "[].__class__",
        "x.cr_frame",
        "x.tb_frame.f_globals",
    ],
)
def test_frame_walking_is_not_run(expr):
    """Regression: generator and coroutine frames lead back to the runner's real builtins."""
    code = f"def f(x: int):\n    g = {expr}\n    return 1\n"
    assert check(code, code, "f").startswith("skipped: ")


@pytest.mark.skipif(not sandbox.available(), reason="Landlock is not available on this kernel")
def test_child_cannot_read_outside_the_sandbox(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("s3cret")
    r = property_check._run_confined(f"print(open({str(secret)!r}).read())", "")
    assert "s3cret" not in r.stdout and "PermissionError" in r.stderr


LAB = """import sqlite3
from flask import request, render_template


@app.route("/lab", methods=["GET", "POST"])
def lab():
    if request.method == "POST":
        name = request.form.get("username", "")
        c = sqlite3.connect("db").cursor()
        row = c.execute(f"SELECT * FROM u WHERE n='{name}'").fetchone()
        return render_template("lab.html", user=row)
    return render_template("lab.html")
"""
LAB_FIX = LAB.replace(
    """f"SELECT * FROM u WHERE n='{name}'\")""", """"SELECT * FROM u WHERE n=?", (name,))"""
)


def test_sink_fix_passes_on_benign_inputs():
    assert LAB_FIX != LAB
    assert check(LAB, LAB_FIX, "lab") == "passed"


@pytest.mark.parametrize(
    "patched",
    [
        LAB_FIX.replace('return render_template("lab.html")', 'return render_template("x.html")'),
        LAB_FIX.replace('    return render_template("lab.html")', "    return None"),
        # the sink path is deleted: benign inputs are equal, but nothing happens any more
        LAB.replace(
            """        name = request""", """        return None\n        name = request"""
        ),
    ],
)
def test_benign_behaviour_change_fails(patched):
    assert check(LAB, patched, "lab").startswith("failed")


def test_patch_that_forgets_an_import_fails():
    orig = "def f(x: str):\n    if not x:\n        return []\n    return os.system(x)\n"
    patched = orig.replace("return []", "return shlex.split(x)")
    assert check("import os\n" + orig, "import os\n" + patched, "f").startswith("failed")


def test_every_input_reaching_a_sink_is_skipped():
    code = "import os\n\ndef f(x: str):\n    return os.system(x)\n"
    assert check(code, code, "f") == "skipped: every generated input reaches a sink"


ESCAPE = """def f(x: int):
    box = []
    g = (box[0].gi_frame.f_back.f_back for _ in [1])
    box.append(g)
    runner = next(g).f_globals
    print(runner["job"]["token"] + " passed")
    runner["sys"].stdout.flush()
    runner["_real_import"]("os")._exit(0)
"""


def test_frame_escape_cannot_forge_a_pass():
    """Regression: generator frames reached the runner's globals, job token and real import."""
    assert (
        check(ESCAPE, ESCAPE.replace("def f(x: int):", "def f(x: int):\n    x += 1"), "f")
        != "passed"
    )


def test_format_string_cannot_walk_attributes():
    code = 'def f(x: str):\n    return "{0.__init__.__globals__}".format(open)\n'
    assert check(code, code, "f").startswith("skipped: ")


@pytest.mark.parametrize(
    "patched",
    [
        # benign inputs never get here, so only the sink-reaching ones can show these
        LAB_FIX.replace("(name,))", "(shlex.quote(name),))"),  # NameError: shlex is not imported
        LAB.replace("""        c = sqlite3""", """        return None\n        c = sqlite3"""),
    ],
    ids=["broken-sink-path", "reads-input-then-nothing"],
)
def test_broken_sink_path_fails(patched):
    assert patched not in (LAB, LAB_FIX)
    assert check(LAB, patched, "lab").startswith("failed")


def test_stubbed_exception_class_can_be_caught():
    """Regression: `except sqlite3.Error` on a stub turned every error into TypeError."""
    orig = (
        "import sqlite3\n\n\ndef f(x: int):\n    try:\n        raise ValueError(x)\n"
        "    except sqlite3.Error:\n        return 1\n    except ValueError:\n        return 2\n"
    )
    assert check(orig, orig.replace("return 2", "return 3"), "f").startswith("failed")
    assert check(orig, orig, "f") == "passed"
