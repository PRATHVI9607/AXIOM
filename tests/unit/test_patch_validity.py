"""Validity tests: patches are minimal, local, compile, and do not touch benign code."""

import ast

import pytest

from axiom.services.patch_service import get_patch_generator

gen = get_patch_generator()


def one(code, pattern):
    return next(c for c in gen.generate(code) if c.pattern == pattern)


def test_sql_fstring_to_params():
    c = one(
        'def f(cur, uid):\n    cur.execute(f"SELECT * FROM u WHERE id = {uid}")\n', "sql_injection"
    )
    assert c.verified
    assert 'cur.execute("SELECT * FROM u WHERE id = ?", (uid,))' in c.patched_file


def test_sql_quoted_placeholder_unquoted_and_psycopg_style():
    code = "import psycopg2\ndef f(cur, n, a):\n    cur.execute(f\"SELECT * FROM u WHERE n = '{n}' AND a = {a}\")\n"
    c = one(code, "sql_injection")
    assert c.verified
    assert 'cur.execute("SELECT * FROM u WHERE n = %s AND a = %s", (n, a))' in c.patched_file


@pytest.mark.parametrize(
    "expr",
    [
        '"SELECT * FROM u WHERE id = %s" % uid',
        '"SELECT * FROM u WHERE id = " + uid',
        '"SELECT * FROM u WHERE id = {}".format(uid)',
        '"SELECT * FROM u WHERE id = {id}".format(id=uid)',
    ],
)
def test_sql_other_shapes(expr):
    c = one(f"def f(cur, uid):\n    cur.execute({expr})\n", "sql_injection")
    assert c.verified
    assert '"SELECT * FROM u WHERE id = ?", (uid,))' in c.patched_file


def test_sql_identifier_and_like_not_autopatched():
    for q in ['f"SELECT * FROM {t} WHERE a = 1"', "f\"SELECT * FROM u WHERE n LIKE '%{n}%'\""]:
        c = one(f"def f(cur, t, n):\n    cur.execute({q})\n", "sql_injection")
        assert not c.verified and c.diff == ""


def test_sql_already_parameterised_not_flagged():
    code = 'cur.execute("SELECT * FROM u WHERE id = ?", (uid,))\n'
    assert gen.generate(code) == []


def test_command_shell_true():
    c = one("import subprocess\nsubprocess.run(cmd, shell=True)\n", "command_injection")
    assert c.verified
    assert "subprocess.run(shlex.split(cmd), shell=False)" in c.patched_file
    assert "import shlex" in c.patched_file


def test_os_system():
    c = one("import os\nos.system(cmd)\n", "command_injection")
    assert c.verified
    assert "subprocess.run(shlex.split(cmd), check=False)" in c.patched_file
    assert "import shlex" in c.patched_file and "import subprocess" in c.patched_file


def test_os_system_value_used_keeps_int():
    c = one("import os\nrc = os.system(cmd)\n", "command_injection")
    assert c.patched_file.rstrip().endswith("check=False).returncode")


def test_constant_command_not_flagged():
    assert (
        gen.generate('import subprocess\nsubprocess.run("ls -l", shell=True)\nos.system("clear")\n')
        == []
    )


def test_path_traversal_join_and_benign_open_untouched():
    code = (
        "import os\n"
        "def f(request):\n"
        "    a = open('/etc/config')\n"
        "    b = open(os.path.join(BASE, request.args['f']))\n"
        "    return a, b\n"
    )
    cands = [c for c in gen.generate(code) if c.pattern == "path_traversal"]
    assert len(cands) == 1 and cands[0].verified
    out = cands[0].patched_file
    assert "open('/etc/config')" in out
    assert "open(_axiom_safe_path(BASE, request.args['f']))" in out
    assert out.count("def _axiom_safe_path") == 1


def test_path_traversal_lone_source_adds_os_and_helper():
    c = one("def f(request):\n    return open(request.args['f'])\n", "path_traversal")
    assert c.verified
    assert "import os" in c.patched_file
    assert "_axiom_safe_path(os.getcwd(), request.args['f'])" in c.patched_file


def test_path_traversal_plain_param_not_flagged():
    assert gen.generate("def f(p):\n    return open(p)\n") == []


def test_secret_adds_import_after_docstring_and_future():
    code = '"""Doc."""\nfrom __future__ import annotations\n\nAPI_KEY = "abcd1234efgh"\n'
    c = one(code, "hardcoded_credentials")
    assert c.verified
    lines = c.patched_file.splitlines()
    assert lines[0] == '"""Doc."""' and lines[1].startswith("from __future__")
    assert lines[2] == "import os"
    assert 'API_KEY = os.environ.get("API_KEY", "")' in c.patched_file


def test_secret_no_duplicate_import():
    c = one('import os\nPASSWORD = "hunter22"\n', "hardcoded_credentials")
    assert c.patched_file.count("import os") == 1


def test_secret_false_positives():
    code = 'TOKEN_URL = "https://x/y"\npassword = ""\napi_key_env = "MY_API_KEY"\nSECRET_NAME = "prod-secret"\n'
    assert gen.generate(code) == []


def test_eval_literal_patch_and_code_like_not_patched():
    c = one("x = eval(text)\n", "unsafe_eval")
    assert (
        c.verified and "ast.literal_eval(text)" in c.patched_file and "import ast" in c.patched_file
    )
    d = one('x = eval("1+" + text)\n', "unsafe_eval")
    assert not d.verified and d.diff == ""
    assert one("exec(text)\n", "unsafe_eval").verified is False


def test_weak_hash():
    c = one("import hashlib\nh = hashlib.md5(b)\n", "weak_hash")
    assert c.verified and "hashlib.sha256(b)" in c.patched_file
    assert gen.generate("import hashlib\nh = hashlib.md5(b, usedforsecurity=False)\n") == []


def test_yaml_and_pickle():
    assert one("import pickle\npickle.loads(b)\n", "deserialization").verified is False


def test_race_locked_and_init_not_flagged():
    code = (
        "class C:\n    def __init__(self):\n        self.n = 0\n        self.n += 1\n"
        "    def inc(self):\n        with self.lock:\n            self.n += 1\n"
    )
    assert gen.generate(code) == []


def test_unchecked_null_false_positives():
    assert gen.generate("import requests\nr = requests.get(u).json()\n") == []
    assert gen.generate("v = d.get(k, 1).real\n") == []


def test_scope_preserved_comments_and_other_code():
    code = "# keep me\nimport subprocess\n\n\ndef a():\n    return 1  # tail\n\n\ndef b(cmd):\n    subprocess.run(cmd, shell=True)\n"
    c = one(code, "command_injection")
    assert c.verified
    for keep in ("# keep me", "return 1  # tail", "def a():"):
        assert keep in c.patched_file
    assert c.diff.count("\n-") <= 2


def test_utf8_columns_handled():
    code = 'x = "héllo wörld"; import os\nos.system(cmd)\n'
    c = one(code, "command_injection")
    assert c.verified and "héllo wörld" in c.patched_file


def test_multi_finding_apply_all_compiles():
    code = (
        "import os, subprocess\n"
        "import hashlib\n"
        "API_KEY = 'abcdefgh1234'\n"
        "def f(cur, uid, cmd, request):\n"
        '    cur.execute(f"SELECT * FROM u WHERE id={uid}")\n'
        "    subprocess.run(cmd, shell=True)\n"
        "    os.system(cmd)\n"
        "    h = hashlib.sha1(b'x')\n"
        "    return open(os.path.join('/srv', request.args['f'])), h\n"
    )
    cands = gen.generate(code)
    assert sum(c.verified for c in cands) >= 5
    for c in cands:
        if c.verified:
            compile(c.patched_file, "x", "exec")
    out = gen.apply_all(code, cands)
    compile(out, "x", "exec")
    ast.parse(out)
    assert out != code and "shell=False" in out and "_axiom_safe_path(" in out and "?" in out
    assert out.count("def _axiom_safe_path") == 1 and out.count("import shlex") == 1
    assert gen.generate(out) == [] or all(not c.verified for c in gen.generate(out))


def test_no_trailing_newline_file():
    c = one("import os\nos.system(cmd)", "command_injection")
    assert c.verified
    compile(c.patched_file, "x", "exec")
