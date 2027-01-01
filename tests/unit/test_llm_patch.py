# Tests for opt-in LLM patches and property checks (fake HTTP, no real Ollama).
from __future__ import annotations

import dataclasses
import time

import httpx
import pytest

from axiom.core import sandbox
from axiom.core.config import environment_settings
from axiom.services import llm_patch, patch_service, property_check
from axiom.services.patch_service import PatchGenerator

needs_landlock = pytest.mark.skipif(
    sandbox.abi() < 6, reason="property checks run only under Landlock ABI 6+"
)
CODE = "import subprocess\n\n\ndef run(c):\n    subprocess.run(c + ' x', shell=True, check=False)\n    return 1\n\n\ndef other():\n    return 2\n"
CODE_OS = (
    "import os\n\n\ndef run(c):\n    os.system(c)\n    return 1\n\n\ndef other():\n    return 2\n"
)


@pytest.fixture
def env(monkeypatch):
    def setup(**kw):
        for k, v in kw.items():
            monkeypatch.setenv(k, v)
        environment_settings.cache_clear()

    yield setup
    monkeypatch.undo()
    environment_settings.cache_clear()


class _FakeClient:
    """Stands in for httpx.Client; records constructor kwargs and POST urls."""

    inits: list[dict] = []
    calls: list[str] = []
    reply: str | Exception = ""

    def __init__(self, **kw):
        type(self).inits.append(kw)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, **kw):
        type(self).calls.append(url)
        if isinstance(self.reply, Exception):
            raise self.reply
        return httpx.Response(
            200, json={"response": self.reply}, request=httpx.Request("POST", url)
        )


def fake(monkeypatch, reply: str | Exception):
    _FakeClient.inits, _FakeClient.calls, _FakeClient.reply = [], [], reply
    monkeypatch.setattr(llm_patch.httpx, "Client", _FakeClient)
    return _FakeClient.calls


def gen(code=CODE_OS):
    return PatchGenerator().generate(code, file_path="a.py")


GOOD = "def run(c):\n    return 1\n"
LLM = {"AXIOM_LLM_PATCHES": "1"}


def _unsupported_code():
    # unknown DB driver: template SQL fix is never verified
    return 'def run(cur, x):\n    cur.execute(f"SELECT * FROM t WHERE id={x}")\n\n\ndef other():\n    return 2\n'


def llm_cands(code):
    return [c for c in gen(code) if c.source == "llm"]


SQL_FIX = 'cur.execute("SELECT * FROM t WHERE id=%s", (x,))\n'


def test_llm_verified_only_with_property_pass(env, monkeypatch):
    env(**LLM, AXIOM_PROPERTY_CHECKS="1")
    fake(monkeypatch, SQL_FIX)
    monkeypatch.setattr(property_check, "check", lambda *a: "passed")
    out = llm_cands(_unsupported_code())
    assert out and out[0].verified and out[0].test_results["compiles"] == 1


@pytest.mark.parametrize("result", ["skipped", "failed"])
def test_llm_without_property_pass_is_not_verified(env, monkeypatch, result):
    env(**LLM, AXIOM_PROPERTY_CHECKS="1")
    fake(monkeypatch, SQL_FIX)
    monkeypatch.setattr(property_check, "check", lambda *a: result)
    out = llm_cands(_unsupported_code())
    if result == "failed":
        assert out == []
    else:
        assert out and not out[0].verified and "needs review" in out[0].description


def test_llm_unverified_when_property_checks_off(env, monkeypatch):
    env(**LLM)
    fake(monkeypatch, SQL_FIX)
    out = llm_cands(_unsupported_code())
    assert out and not out[0].verified and out[0].source == "llm"


def test_llm_rejects_new_finding_in_other_pattern(env, monkeypatch):
    """Regression: a reply fixing SQL but adding os.system must not pass the gate."""
    env(**LLM, AXIOM_PROPERTY_CHECKS="1")
    fake(
        monkeypatch,
        "import os\nos.system(x)\n" + SQL_FIX,
    )
    monkeypatch.setattr(property_check, "check", lambda *a: "passed")
    assert llm_cands(_unsupported_code()) == []


def test_llm_one_call_per_function_and_budget(env, monkeypatch):
    env(**LLM)
    calls = fake(monkeypatch, SQL_FIX)
    two = (
        'def run(cur, x):\n    cur.execute(f"SELECT * FROM t WHERE id={x}")\n'
        '    cur.execute(f"SELECT * FROM u WHERE id={x}")\n'
    )
    gen(two)
    assert len(calls) == 1
    calls.clear()
    monkeypatch.setattr(patch_service, "LLM_FILE_BUDGET_S", 0.0)
    gen(two)
    assert calls == []


def test_llm_client_ignores_proxy_env(env, monkeypatch):
    env(**LLM)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    fake(monkeypatch, SQL_FIX)
    llm_cands(_unsupported_code())
    assert _FakeClient.inits and _FakeClient.inits[0]["trust_env"] is False


def test_llm_real_client_goes_direct_despite_proxy(env, monkeypatch):
    env(**LLM)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(200, json={"response": SQL_FIX})

    real = httpx.Client
    monkeypatch.setattr(
        llm_patch.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    assert llm_patch.suggest("sql_injection", "r", "def run(): pass") == SQL_FIX.strip("\n")
    assert seen == ["localhost"] or seen == ["127.0.0.1"]


@pytest.mark.parametrize(
    "reply",
    [
        "cur.execute(x:\n    return",  # does not compile
        'cur.execute(f"SELECT * FROM t WHERE id={x}")\n',  # pattern remains
        "def run(cur, x, y=1):\n    pass\n",  # signature changed
        "@staticmethod\ndef run(cur, x):\n    pass\n",
        "async def run(cur, x):\n    pass\n",
        "# nothing to do\n",
        httpx.ConnectError("down"),
    ],
)
def test_llm_rejected(env, monkeypatch, reply):
    env(**LLM)
    fake(monkeypatch, reply)
    assert llm_cands(_unsupported_code()) == []


def test_llm_not_called_when_off_remote_or_airgapped(env, monkeypatch):
    calls = fake(monkeypatch, SQL_FIX)
    for kw in (
        {},
        {**LLM, "AXIOM_OLLAMA_URL": "http://example.com:11434"},
        {**LLM, "AXIOM_AIR_GAPPED": "1"},
    ):
        env(**kw)
        assert llm_cands(_unsupported_code()) == []
    assert calls == []


def test_default_candidates_are_template(env):
    env()
    assert all(c.source == "template" for c in gen())


SAFE_A = "def f(x: int) -> int:\n    return x + 1\n"


@needs_landlock
def test_property_equivalent_passes():
    assert (
        property_check.check(SAFE_A, "def f(x: int) -> int:\n    return 1 + x\n", "f") == "passed"
    )


@needs_landlock
def test_property_behaviour_change_fails():
    assert property_check.check(
        SAFE_A, "def f(x: int) -> int:\n    return x + 2\n", "f"
    ).startswith("failed")


def test_property_impure_or_unsupported_skipped():
    impure = "def f(x: int):\n    return open(x)\n"
    assert property_check.check(impure, impure, "f").startswith("skipped: ")
    odd = "def f(x: dict):\n    return x\n"
    assert property_check.check(odd, odd, "f").startswith("skipped: ")


def test_property_timeout_skipped(monkeypatch):
    monkeypatch.setattr(property_check, "TIMEOUT_S", 0.01)
    assert property_check.check(SAFE_A, SAFE_A, "f").startswith("skipped: ")


def test_property_check_unverifies_changed_patch(env, monkeypatch):
    env(AXIOM_PROPERTY_CHECKS="1")
    monkeypatch.setattr(property_check, "check", lambda *a: "failed")
    code = (
        'import subprocess\n\n\ndef g(x: str):\n    return subprocess.run(f"ls {x}", shell=True)\n'
    )
    out = PatchGenerator().generate(code)
    assert out and not out[0].verified and out[0].test_results["property_check"] == "failed"


def test_property_check_skips_intended_behaviour_changes(env):
    """Regression: md5 -> sha256 changes the digest on purpose; it must stay verified."""
    env(AXIOM_PROPERTY_CHECKS="1")
    code = "import hashlib\n\n\ndef g(b: str):\n    return hashlib.md5(b.encode()).hexdigest()\n"
    out = PatchGenerator().generate(code)
    assert out and out[0].verified and out[0].test_results["property_check"].startswith("skipped: ")


@pytest.fixture(autouse=True)
def _single_user(monkeypatch):
    """Property checks are a single-user feature: tests run as one (the suite sets auth on)."""
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "false")
    environment_settings.cache_clear()
    yield
    monkeypatch.undo()
    environment_settings.cache_clear()


def test_property_skipped_on_auth_required_server(monkeypatch):
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "true")
    environment_settings.cache_clear()
    assert property_check.check(
        SAFE_A, "def f(x: int) -> int:\n    return x + 2\n", "f"
    ).startswith("skipped: ")


def _pure(src: str, name: str = "f") -> bool:
    import ast

    return not isinstance(property_check.module_source(ast.parse(src), name), str)


@pytest.mark.parametrize(
    "src",
    [
        "import shlex\n\n\ndef f(x: str):\n    return shlex.os.system(x)\n",
        "import json\n\n\ndef f(x: str):\n    return json.codecs.open(x)\n",
        "import json as j\n\n\ndef f(x: str):\n    return j.decoder.sys.exit(x)\n",
        "import json\n\n\ndef f(x: str):\n    m = json\n    return m.codecs\n",
        "from json import codecs\n\n\ndef f(x: str):\n    return codecs.open(x)\n",
    ],
)
def test_purity_rejects_module_attribute_escapes(src):
    assert not _pure(src)


def test_purity_accepts_allowlisted_calls():
    ok = (
        "import json\nimport math\nimport hashlib\n\n\n"
        "def f(x: str):\n    return json.dumps([math.sqrt(2), hashlib.sha256(x.encode()).hexdigest()])\n"
    )
    assert _pure(ok)


def _sandbox(code: str):
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        return property_check._spawn([sys.executable, "-I", "-S", "-B", "-c", code], "", d)


def test_sandbox_child_sees_no_environment(monkeypatch):
    monkeypatch.setenv("AXIOM_SENTINEL_SECRET", "s3cret")
    r = _sandbox("import os; print(sorted(os.environ))")
    assert "s3cret" not in r.stdout and "AXIOM_SENTINEL_SECRET" not in r.stdout


@pytest.mark.skipif(
    __import__("os").name != "posix" or __import__("os").geteuid() == 0,
    reason="RLIMIT_NPROC is not enforced for root",
)
def test_sandbox_blocks_fork_and_writes():
    r = _sandbox(
        "import os\n"
        "try:\n    os.fork(); print('forked')\nexcept OSError:\n    print('nofork')\n"
        "try:\n    with open('x','w') as f:\n        f.write('y')\n    print('wrote')\nexcept OSError:\n    print('nowrite')\n"
    )
    assert r.stdout.split() == ["nofork", "nowrite"]


def test_property_missing_hypothesis_logs_once(monkeypatch):
    import logging

    class Grab(logging.Handler):
        msgs: list[str] = []

        def emit(self, record):
            self.msgs.append(record.getMessage())

    h = Grab()
    h.msgs = []
    monkeypatch.setattr(property_check.logger, "disabled", False)
    monkeypatch.setattr(property_check.logger, "level", logging.WARNING)
    property_check.logger.addHandler(h)
    monkeypatch.setattr(property_check.importlib.util, "find_spec", lambda n: None)
    monkeypatch.setattr(property_check, "_warned_missing", False)
    try:
        assert property_check.check(SAFE_A, SAFE_A, "f").startswith("skipped: ")
        assert property_check.check(SAFE_A, SAFE_A, "f").startswith("skipped: ")
    finally:
        property_check.logger.removeHandler(h)
    assert sum("hypothesis not installed" in m for m in h.msgs) == 1


@pytest.mark.parametrize(
    "body",
    [
        '    p = __loader__.load_module("posix")\n    return p.getpid()\n',
        "    return __spec__\n",
        '    return __build_class__(lambda: None, "C")\n',
        '    return __builtins__["open"]\n',
    ],
)
def test_property_check_rejects_dunder_builtins(body):
    """Regression: dunder builtins reach the import machinery (posix.execv bypasses the sandbox)."""
    code = f"def f(x: int):\n{body}"
    assert property_check.check(code, code.replace("x: int", "x: int  "), "f").startswith(
        "skipped: "
    )


def test_property_check_result_needs_the_job_token(monkeypatch, tmp_path):
    """A payload that prints a bare 'passed' must not be trusted."""

    def fake_spawn(args, stdin, cwd):
        import subprocess

        return subprocess.CompletedProcess(args, 0, stdout="passed\n", stderr="")

    monkeypatch.setattr(property_check, "_spawn", fake_spawn)
    code = "def f(x: int):\n    return x + 1\n"
    assert property_check.check(code, code, "f").startswith("skipped: ")


@needs_landlock
def test_property_check_multiple_counterexamples_fail():
    """Regression: hypothesis raises an ExceptionGroup for several distinct failures."""
    orig = "def f(x: int):\n    if x > 0:\n        return 1\n    return 0\n"
    patched = "def f(x: int):\n    if x > 0:\n        return 6\n    raise ValueError(x)\n"
    assert property_check.check(orig, patched, "f").startswith("failed")


METHOD_CODE = '''def run(cur, x):
    return 1


class Repo:
    def run(self, cur, x):
        note = """
kept at column zero
"""
        cur.execute(f"SELECT * FROM t WHERE id={x}")
        return note

    def other(self):
        return 2
'''
METHOD_FIX = '''    note = """
kept at column zero
"""
    cur.execute("SELECT * FROM t WHERE id=%s", (x,))
    return note
'''
ASYNC_CODE = 'async def run(cur, x):\n    cur.execute(f"SELECT * FROM t WHERE id={x}")\n'
ASYNC_FIX = 'cur.execute("SELECT * FROM t WHERE id=%s", (x,))\n'


@pytest.mark.parametrize(
    ("code", "reply", "qualname"),
    [(METHOD_CODE, METHOD_FIX, "Repo.run"), (ASYNC_CODE, ASYNC_FIX, "run")],
    ids=["method", "async"],
)
def test_llm_reaches_methods_and_async_functions(env, monkeypatch, code, reply, qualname):
    """Regression: only top-level sync functions were sent to the model or property-checked."""
    env(**LLM, AXIOM_PROPERTY_CHECKS="1")
    calls = fake(monkeypatch, reply)
    checked: list[str] = []
    monkeypatch.setattr(
        property_check, "check", lambda _o, _p, name: checked.append(name) or "skipped"
    )
    out = llm_cands(code)
    assert calls and checked == [qualname]
    assert out and not out[0].verified and out[0].test_results["compiles"] == 1
    patched = PatchGenerator().apply_all(code, [dataclasses.replace(out[0], verified=True)])
    assert "WHERE id=%s" in patched
    assert compile(patched, "a.py", "exec")
    if qualname == "Repo.run":  # siblings untouched, string content not re-indented
        assert patched.startswith("def run(cur, x):\n    return 1\n")
        assert '"""\nkept at column zero\n"""' in patched and "    def other(self):" in patched


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (None, "no reply (error or timeout)"),
        ("run(c:\n", "reply is not Python"),
        ("def run(c, d):\n    return 1\n", "reply changes the def header"),
        ("os.system(c)\nreturn 1\n", "gate pattern_removed"),
    ],
)
def test_llm_candidate_says_why_it_rejected(env, monkeypatch, reply, reason):
    env(**LLM)
    monkeypatch.setattr(llm_patch, "suggest", lambda *a, **k: reply)
    generator = PatchGenerator()
    ctx, findings = generator._findings(CODE_OS, "python")
    f = findings[0]
    base = patch_service.PatchCandidate(
        pattern=f.pattern, original="", patched="", confidence=1.0, line=f.line,
        end_line=f.end_line, description="", file_path="a.py",
    )  # fmt: skip
    state = patch_service._LlmState(time.monotonic() + 60)
    cand, why = generator._llm_candidate(ctx, f, base, 1, (0, 0), state)
    assert cand is None and why.startswith(reason)


@needs_landlock
def test_llm_verified_needs_the_property_check(env, monkeypatch):
    """A security fix changes behaviour only on inputs that reach the sink."""
    code = (
        "def run(cur, x: str):\n    if not x:\n        return []\n"
        '    return cur.execute(f"SELECT * FROM t WHERE id={x}")\n'
    )
    fix = 'if not x:\n    return []\nreturn cur.execute("SELECT * FROM t WHERE id=?", (x,))\n'
    env(**LLM, AXIOM_PROPERTY_CHECKS="1")
    fake(monkeypatch, fix)
    out = llm_cands(code)
    assert out and out[0].verified and out[0].test_results["property_check"] == "passed"
    env(**LLM, AXIOM_PROPERTY_CHECKS="0")
    out = llm_cands(code)
    assert out and not out[0].verified
    assert out[0].test_results["property_check"] == "skipped: property checks are off"


def test_llm_rejects_finding_left_in_the_function(env, monkeypatch):
    """Regression: fixing one of two same-pattern findings counted as removing the finding."""
    code = (
        "def run(cur, x):\n"
        '    cur.execute(f"SELECT * FROM a WHERE id={x}")\n'
        '    cur.execute(f"SELECT * FROM b WHERE id={x}")\n'
    )
    env(**LLM)
    fake(monkeypatch, 'cur.execute("SELECT 1")\ncur.execute(f"SELECT * FROM b WHERE id={x}")\n')
    assert llm_cands(code) == []


def replies(monkeypatch, *texts: str) -> list[str]:
    """Answer successive requests with ``texts``; returns the feedback each request carried."""
    seen: list[str] = []

    def suggest(_pattern, _reasons, _source, timeout=0.0, feedback=""):
        seen.append(feedback)
        return texts[min(len(seen), len(texts)) - 1]

    monkeypatch.setattr(llm_patch, "suggest", suggest)
    return seen


def test_llm_splices_the_body_under_the_original_header(env, monkeypatch):
    env(**LLM)
    code = (
        "class R:\n    @staticmethod\n    def run(cur, x: str = 'a') -> None:  # keep\n"
        '        cur.execute(f"SELECT * FROM t WHERE id={x}")\n'
    )
    replies(monkeypatch, SQL_FIX)
    out = llm_cands(code)
    assert out
    patched = PatchGenerator().apply_all(code, [dataclasses.replace(out[0], verified=True)])
    assert patched.startswith(code.split("        cur")[0])
    assert patched.endswith('        cur.execute("SELECT * FROM t WHERE id=%s", (x,))\n')


@pytest.mark.parametrize(
    ("body", "module"),
    [
        ("return cur.run(ast.literal_eval(x))", "ast"),
        ("return cur.run(json.loads(x))", "json"),
    ],
)
def test_llm_adds_the_missing_stdlib_import(env, monkeypatch, body, module):
    """Regression: a fix using ast or json without importing it was offered broken."""
    env(**LLM)
    code = "def run(cur, x):\n    return cur.run(eval(x))\n"
    replies(monkeypatch, body)
    cand, _ = ask(code)  # a template also fixes eval, so ask the model directly
    assert cand and cand.imports == (module,) and cand.test_results["compiles"] == 1
    patched = PatchGenerator().apply_all(code, [dataclasses.replace(cand, verified=True)])
    assert patched.startswith(f"import {module}\n")


@pytest.mark.parametrize(
    "body",
    [
        "return cur.run(safe_eval(x))",  # nothing to import
        "return cur.run(json(x))",  # not used as a module
        "return cur.run(ast.no_such_thing(x))",
    ],
)
def test_llm_rejects_unresolved_names(env, monkeypatch, body):
    env(**LLM)
    replies(monkeypatch, body)
    cand, why = ask("def run(cur, x):\n    return cur.run(eval(x))\n")
    assert cand is None and why.startswith("unresolved name")


def test_name_local_to_another_function_is_unresolved():
    """Regression: a name stored anywhere in the module counted as defined everywhere."""
    code = "def a():\n    data = 1\n    return data\n\n\ndef f():\n    return data\n"
    assert property_check.unbound_names(code, "f") == {"data"}
    ok = (
        "import os\nX = 1\n\n\nclass C:\n    def m(self, p):\n        q = [os.sep for _ in p]\n"
        "        return X, q, len(p), __name__\n"
    )
    assert property_check.unbound_names(ok, "C.m") == set()


def ask(code: str):
    generator = PatchGenerator()
    ctx, findings = generator._findings(code, "python")
    f = findings[0]
    base = patch_service.PatchCandidate(
        pattern=f.pattern, original="", patched="", confidence=1.0, line=f.line,
        end_line=f.end_line, description="", file_path="a.py",
    )  # fmt: skip
    state = patch_service._LlmState(time.monotonic() + 60)
    return generator._llm_candidate(ctx, f, base, 1, (0, 0), state)


def test_llm_repair_round_gets_the_failing_check(env, monkeypatch):
    env(**LLM)
    seen = replies(monkeypatch, "os.system(c)\nreturn 1\n", "return 1\n")
    cand, why = ask(CODE_OS)
    assert cand is not None and why == "" and cand.test_results["repaired"] == 1
    assert seen[0] == "" and "os.system(c)" in seen[1] and "gate pattern_removed" in seen[1]


def test_llm_repairs_only_once(env, monkeypatch):
    env(**LLM)
    seen = replies(monkeypatch, "os.system(c)\n")
    cand, why = ask(CODE_OS)
    assert cand is None and why == "gate pattern_removed" and len(seen) == 2


@needs_landlock
def test_llm_repair_gets_the_counterexample(env, monkeypatch):
    env(**LLM, AXIOM_PROPERTY_CHECKS="1")
    code = (
        "def run(cur, x: str):\n    if not x:\n        return []\n"
        '    return cur.execute(f"SELECT * FROM t WHERE id={x}")\n'
    )
    good = 'if not x:\n    return []\nreturn cur.execute("SELECT * FROM t WHERE id=?", (x,))\n'
    seen = replies(monkeypatch, good.replace("return []", "return None"), good)
    cand, _ = ask(code)
    assert cand is not None and cand.verified and cand.test_results["repaired"] == 1
    assert "property check failed" in seen[1] and "None" in seen[1]


def test_llm_rejects_one_line_function(env, monkeypatch):
    env(**LLM)
    replies(monkeypatch, "return 1\n")
    cand, why = ask("import os\n\n\ndef run(c): os.system(c)\n")
    assert cand is None and why == "body shares a line with the def"


def test_sql_statement_is_not_a_credential():
    """Regression: `token_query = "SELECT ... token = ?"` rejected correct SQL fixes as a secret."""
    for value in (
        "SELECT * FROM tokens WHERE token = ?",
        "UPDATE users SET password = ? WHERE id = ?",
    ):
        assert [c for c in gen(f'token_query = "{value}"\n') if c.pattern.startswith("hard")] == []
    assert gen('password = "Select-From-2024!"\n')


HEADER = "@staticmethod\ndef run(cur, x: str = 'a') -> None:\n"
STATIC = (
    "from flask import request\nimport db\n\n\nclass R:\n"
    + "".join(f"    {line}\n" for line in HEADER.splitlines())
    + '        cur.execute(f"SELECT * FROM t WHERE id={x}")\n'
)


@pytest.mark.parametrize("lead", ["", "from flask import request\nimport json\n\n"])
def test_llm_takes_the_body_of_a_whole_function_reply(env, monkeypatch, lead):
    """Regression: a reply repeating the unchanged header was thrown away."""
    env(**LLM)
    replies(monkeypatch, lead + HEADER + "    # bound parameter\n    " + SQL_FIX)
    cand, why = ask(STATIC)
    assert why == "" and cand is not None
    assert cand.patched_file == STATIC.split("        cur")[0] + (
        '        # bound parameter\n        cur.execute("SELECT * FROM t WHERE id=%s", (x,))\n'
    )


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (HEADER.replace("@staticmethod\n", "") + "    pass\n", "reply changes the def header"),
        (HEADER.replace("cur, x", "x, cur") + "    pass\n", "reply changes the def header"),
        (HEADER.replace("x: str", "x: int") + "    pass\n", "reply changes the def header"),
        (HEADER.replace("'a'", "'b'") + "    pass\n", "reply changes the def header"),
        (HEADER.replace("-> None", "-> int") + "    pass\n", "reply changes the def header"),
        (HEADER.replace("def ", "async def ") + "    pass\n", "reply changes the def header"),
        (HEADER + "    pass\n\n\ndef other():\n    pass\n", "reply has code outside the function"),
        ("from evil import db\n" + HEADER + "    pass\n", "reply has code outside the function"),
        ("def run(cur, x: str = 'a') -> None: pass\n", "reply changes the def header"),
        (HEADER.rstrip("\n") + " pass\n", "body shares a line with the def"),
    ],
)
def test_llm_rejects_a_whole_function_reply(env, monkeypatch, reply, reason):
    env(**LLM)
    replies(monkeypatch, reply)
    cand, why = ask(STATIC)
    assert cand is None and why == reason
