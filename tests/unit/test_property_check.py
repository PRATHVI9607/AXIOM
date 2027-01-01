# Property check: methods, coroutines, explicit skip reasons, and no vacuous or forged passes.
from __future__ import annotations

import json
import socket
import sys
import tempfile

import pytest

from axiom.core import sandbox
from axiom.core.config import environment_settings
from axiom.services import property_check

pytestmark = pytest.mark.skipif(
    sandbox.abi() < 6, reason="property checks run only under Landlock ABI 6+"
)


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "false")
    environment_settings.cache_clear()
    yield
    monkeypatch.undo()
    environment_settings.cache_clear()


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


@pytest.mark.parametrize(
    "body",
    [
        # review: the event loop's self-pipe type opens real sockets (D-Bus, local TCP)
        "    loop = asyncio.gather().get_loop()\n    return type(loop._ssock)(1, 1).fileno()\n",
        "    return x._private\n",
        # submodule imports bound the real package under a name the checks did not know
        "    import asyncio.events\n    return asyncio.events.os.getpid()\n",
        "    j = 0\n    import json as j\n    return j.codecs.sys.modules\n",
        "    from json import codecs\n    return codecs.open\n",
        # class patterns read attributes without an Attribute node
        "    match asyncio.sleep:\n        case object(__globals__=g):\n            return len(g)\n",
    ],
    ids=[
        "loop-socket",
        "private",
        "submodule",
        "local-alias",
        "local-from",
        "match",
    ],
)
def test_escape_routes_are_not_run(body):
    code = f"import asyncio\n\n\nasync def f(x: int):\n{body}"
    out = check(code, code, "f")
    assert out.startswith("skipped: function uses reflection"), out


@pytest.mark.parametrize(
    "line", ["from asyncio.subprocess import os", "from json.decoder import re"]
)
def test_submodule_member_is_a_stub(line):
    name = line.split()[-1]
    orig = f"def f(x: int):\n    {line}\n    return 0\n"
    assert check(
        orig, orig.replace("return 0", f"return int('<stub' in repr({name}))"), "f"
    ).startswith("failed")


def test_submodule_import_gets_a_stub():
    """Regression: `import json.decoder` at module level bound the real json package."""
    orig = "import json.decoder\n\n\ndef f(x: int):\n    return 0\n"
    patched = orig.replace("return 0", "return int('<stub' in repr(json))")
    assert check(orig, patched, "f").startswith("failed")


def test_not_run_without_landlock(monkeypatch):
    """Regression: resource limits alone do not stop sockets."""
    monkeypatch.setattr(sandbox, "abi", lambda: 0)
    assert check(CORO, CORO, "f") == "skipped: no Landlock"


def test_runner_refuses_sockets_and_signals_without_landlock():
    """Older Landlock ABIs leave UNIX sockets and UDP open, so the runner blocks them itself."""
    code = property_check._GUARD + (
        "import socket, os\n"
        "for f in (lambda: socket.socket(socket.AF_UNIX).connect('/nonexistent'),\n"
        "          lambda: os.kill(os.getpid(), 0)):\n"
        "    try:\n        f()\n        print('allowed')\n"
        "    except PermissionError:\n        print('blocked')\n"
    )
    with tempfile.TemporaryDirectory() as d:
        r = property_check._spawn([sys.executable, "-I", "-S", "-B", "-c", code], "", d)
    assert r.stdout.split() == ["blocked", "blocked"], r.stderr


QUERY = 'def f(cur, x: str):\n    return cur.execute(f"SELECT * FROM t WHERE id={x}")\n'


def test_dropping_the_filter_and_its_input_fails():
    """Regression: a patch that ran a constant query instead was verified."""
    gone = 'def f(cur, x: str):\n    return cur.execute("SELECT * FROM t")\n'
    assert check(QUERY, gone, "f").startswith("failed")
    bound = 'def f(cur, x: str):\n    return cur.execute("SELECT * FROM t WHERE id=?", (x,))\n'
    assert check(QUERY, bound, "f") == "skipped: every generated input reaches a sink"


def test_route_input_must_still_reach_the_sink():
    gone = LAB_FIX.replace("(name,))", "())")
    assert gone != LAB_FIX
    assert check(LAB, gone, "lab").startswith("failed")
    assert check(LAB, LAB_FIX, "lab") == "passed"


def test_replacing_the_sink_cannot_be_verified():
    orig = (
        "import os\n\n\ndef f(x: str):\n    if not x:\n        return 0\n    return os.system(x)\n"
    )
    patched = orig.replace("os.system(x)", "subprocess.run([x])")
    patched = "import subprocess\n" + patched
    assert check(orig, patched, "f").startswith("skipped: the patch no longer calls the sink")


def test_never_reaching_the_sink_is_not_a_pass():
    """Regression: a route whose branch no input took "passed" with its sink never compared."""
    code = "import os\n\n\ndef f(x: int):\n    if x * 2 == 7:\n        os.system(x)\n    return 1\n"
    assert check(code, code, "f") == "skipped: no generated input reaches the sink"


@pytest.mark.parametrize("abi", [1, 5])
def test_not_run_under_an_old_landlock(monkeypatch, abi):
    """Regression: ABI 1-5 leaves TCP, UNIX sockets or signals open."""
    monkeypatch.setattr(sandbox, "abi", lambda: abi)
    assert check(CORO, CORO, "f") == f"skipped: Landlock ABI {abi} too old"


@pytest.mark.parametrize(
    "expr",
    [
        "'{0[0].gi_frame.f_back.f_globals[job][token]}'.format([x])",
        "'{0.real}'.format(x)",
        "'{a[0]}'.format_map({'a': [x]})",
        "'{0:{1.real}}'.format(x, x)",
        "'{'.format(x)",
    ],
)
def test_format_fields_cannot_walk(expr):
    """Regression: a constant format string read the runner's globals and its job token."""
    code = f"def f(x: int):\n    return {expr}\n"
    assert check(code, code, "f").startswith("skipped: function uses reflection"), expr


def test_plain_format_fields_still_run():
    code = "def f(x: int):\n    return '{0!r:>5} {a}'.format(x, a=1)\n"
    assert check(code, code, "f") == "passed"


def sql(statement: str, params: str = "(x,)") -> str:
    return f"def f(cur, x: str):\n    return cur.execute({statement}, {params})\n"


BY_ID = """def f(cur, x: str):\n    return cur.execute(f"DELETE FROM t WHERE id='{x}'")\n"""


@pytest.mark.parametrize(
    "statement",
    [
        '"SELECT * FROM t WHERE id=?"',
        '"DELETE FROM t WHERE ? IS NOT NULL"',
        '"DELETE FROM u WHERE id=?"',
        '"DELETE FROM t WHERE id=? OR 1=1"',
        "\"DELETE FROM t WHERE id='%s'\"",
    ],
)
def test_changed_sql_fails(statement):
    """Regression: any statement that still received the value was verified."""
    assert check(BY_ID, sql(statement), "f").startswith("failed: the SQL statement changed")


@pytest.mark.parametrize("mark", ["?", "%s", ":id"])
def test_same_sql_with_a_bound_value_is_not_rejected(mark):
    fixed = sql(f'"delete from t  where id = {mark};"')
    assert check(BY_ID, fixed, "f") == "skipped: every generated input reaches a sink"


def test_route_sql_predicate_change_fails():
    gone = LAB_FIX.replace("WHERE n=?", "WHERE ? IS NOT NULL")
    assert gone != LAB_FIX
    assert check(LAB, gone, "lab").startswith("failed: the SQL statement changed")


def test_sql_that_is_not_text_cannot_be_verified():
    orig = 'def f(cur, x: str):\n    if x:\n        return cur.execute(text(f"SELECT {x}"))\n    return 0\n'
    orig = "from sqlalchemy import text\n" + orig
    out = check(orig, orig.replace('f"SELECT {x}"', 'f"SELECT 1 WHERE {x}"'), "f")
    assert out == "skipped: the SQL text could not be compared"


def test_event_loop_cannot_connect():
    code = (
        "import asyncio\n\n\nasync def f(x: int):\n    loop = asyncio.get_running_loop()\n"
        "    await loop.create_connection(object, '127.0.0.1', 9)\n"
    )
    assert check(code, code, "f").startswith("skipped: function uses reflection")
    guarded = property_check._GUARD + (
        "import asyncio\n"
        "async def main():\n"
        "    await asyncio.get_running_loop().create_connection(asyncio.Protocol, '127.0.0.1', 9)\n"
        "try:\n    asyncio.run(main())\nexcept PermissionError:\n    print('blocked')\n"
    )
    with tempfile.TemporaryDirectory() as d:
        r = property_check._spawn([sys.executable, "-I", "-S", "-B", "-c", guarded], "", d)
    assert r.stdout.split() == ["blocked"], r.stderr


def test_the_runner_itself_installs_the_guard():
    """Runs the real runner without Landlock: only its #GUARD line stands between it and a socket."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.settimeout(0.2)
    source = (
        "def f(x):\n    import socket\n    try:\n"
        f"        socket.create_connection(('127.0.0.1', {server.getsockname()[1]}))\n"
        "    except PermissionError:\n        return 'blocked'\n    return 'open'\n"
    )
    blocked = "def f(x):\n    return 'blocked'\n"
    job = {
        "orig": {"source": blocked, "stubbed": []},
        "patched": {"source": source, "stubbed": []},
        "name": "f", "types": ["int"], "params": ["x"], "words": [""], "instance": False,
        "n": 1, "path": property_check._site_packages(), "token": "t",
        "builtins": sorted(property_check.SAFE_BUILTINS), "modules": ["socket", "_socket"],
    }  # fmt: skip
    argv = [sys.executable, "-I", "-S", "-B", "-c", property_check._RUNNER]
    with tempfile.TemporaryDirectory() as d, server:
        r = property_check._spawn(argv, json.dumps(job), d)
        assert r.stdout.strip() == "t passed", r.stdout + r.stderr
        with pytest.raises(TimeoutError):
            server.accept()
