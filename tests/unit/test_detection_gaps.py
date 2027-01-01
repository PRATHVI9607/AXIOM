# Regression tests for the formerly known misses: stored SSTI, jinja2 Template, sh -c, Django
# .extra, DOM XSS, .c files, Koa ctx, and multi-hop helper flow.
from __future__ import annotations

import json
from pathlib import Path

import pytest

from axiom import cli
from tests.conftest import write_files


def _risk(root: Path, files: dict[str, str], capsys: pytest.CaptureFixture[str]) -> dict:
    write_files(root, files)
    cli.main(["check", str(root), "--format", "json", "--no-cache", "--threshold", "0"])
    report = json.loads(capsys.readouterr().out)
    return {f["function"]: (f["risk"], f["signals"]) for f in report["findings"]}


@pytest.mark.parametrize(
    ("files", "fn", "signal"),
    [
        (  # stored SSTI: Jinja source with pasted values written to a template file
            {
                "a.py": "def post(title, body):\n    t = f'{{% extends \"b.html\" %}}{title}{body}'\n"
                "    with open('x.html', 'w') as f:\n        f.write(t)\n"
            },
            "post",
            "template_write",
        ),
        (
            {
                "a.py": "from flask import request\nfrom jinja2 import Template\n"
                "def hello():\n    return Template('Hi ' + request.args['n']).render()\n"
            },
            "hello",
            "ssti",
        ),
        (
            {
                "a.py": "import subprocess\nfrom flask import request\n"
                "def run():\n    subprocess.run(['sh', '-c', request.args['c']])\n"
            },
            "run",
            "shell_c",
        ),
        (
            {
                "views.py": "def search(request):\n    q = request.GET['q']\n"
                "    return User.objects.extra(where=[\"name = '%s'\" % q])\n"
            },
            "search",
            "sql_format",
        ),
        (
            {
                "a.js": "function render() {\n  const q = new URLSearchParams(location.search)"
                ".get('q');\n  document.getElementById('o').innerHTML = q;\n}\n"
            },
            "render",
            "dom_xss",
        ),
        (
            {"a.c": "#include <stdlib.h>\nint main(int c, char **v) { system(v[1]); return 0; }\n"},
            "main",
            "c_system",
        ),
        (
            {"a.js": "router.get('/go', async (ctx) => { ctx.redirect(ctx.query.next); });\n"},
            "GET /go",
            "open_redirect",
        ),
        (
            {"a.js": "async function hi(ctx) { ctx.body = `<h1>${ctx.query.n}</h1>`; }\n"},
            "hi",
            "xss",
        ),
        (  # canonical Koa: bare `ctx` parameter, no parentheses
            {"a.js": "router.get('/x', async ctx => cp.exec(ctx.query.c));\n"},
            "GET /x",
            "js_child_process",
        ),
        (
            {"a.ts": "router.get('/x', async (ctx: Context) => { cp.exec(ctx.query.c); });\n"},
            "GET /x",
            "js_child_process",
        ),
        (  # Prettier breaks a long assignment after `=`
            {"a.js": "function f() {\n  el.innerHTML =\n    '<div>' + location.hash;\n}\n"},
            "f",
            "dom_xss",
        ),
    ],
)
def test_formerly_missed_sink_is_found(tmp_path, capsys, files, fn, signal) -> None:
    risk, signals = _risk(tmp_path, files, capsys)[fn]
    assert signal in signals and risk >= 0.6, (risk, signals)


@pytest.mark.parametrize(
    "files",
    [
        {"a.py": "def tpl(p):\n    open(p, 'w').write(\"{% extends 'base.html' %}\")\n"},
        {"a.py": "def note(f, x):\n    f.write(f'value {x}')\n"},
        {"a.py": "import string\ndef ok(v):\n    return string.Template(v).substitute(a=1)\n"},
        {"a.py": "import subprocess\ndef ls(x):\n    subprocess.run(['ls', x])\n"},
        {"a.py": "def q(qs, n):\n    return qs.extra(where=['name = %s'], params=[n])\n"},
        {"a.js": "function s() { const q = location.search; el.innerHTML = escapeHtml(q); }\n"},
        {"a.js": "function s(x) { el.innerHTML = '<b>' + x + '</b>'; }\n"},
        # review regressions: `{{` is a format escape, not Jinja; variable SQL is not formatted
        {"a.py": "def gen(out, n, b):\n    out.write('struct {} {{\\n{}\\n}};'.format(n, b))\n"},
        {"a.py": "import sys\ndef show(n):\n    sys.stdout.write('{{name}} = ' + n)\n"},
        {"a.py": "def annot(qs, sql, params):\n    return qs.annotate(v=RawSQL(sql, params))\n"},
        {
            "a.py": "import subprocess\ndef wc(p):\n    subprocess.run(['sh', '-c', 'wc -l \"$1\"', '_', p])\n"
        },
        {"a.js": "function f() { el.innerHTML = location.hash ? '<b>y</b>' : '<b>n</b>'; }\n"},
    ],
)
def test_safe_shapes_stay_below_the_gate(tmp_path, capsys, files) -> None:
    for risk, signals in _risk(tmp_path, files, capsys).values():
        new = {"template_write", "dom_xss", "shell_c"} & set(signals)
        assert risk < 0.7 and (not new or risk < 0.5), (risk, signals)  # at most a hygiene note


_HOPS = (
    "import requests\nfrom flask import request\n"
    "def fetch(u):\n    return requests.get(u)\n"
    "def mid(u):\n    return fetch(u)\n"
    "def outer(x):\n    return mid(x)\n"
    "def view():\n    return outer(request.args['u'])\n"
    "def fixed():\n    return outer('https://example.com')\n"
)


def test_koa_ctx_callback_on_a_cache_is_not_a_route(tmp_path, capsys) -> None:
    r = _risk(tmp_path, {"a.js": "cache.get('/k', (ctx) => { cp.exec(ctx.query.c); });\n"}, capsys)
    assert "GET /k" not in r


def test_multi_hop_helpers_reach_the_caller(tmp_path, capsys) -> None:
    r = _risk(tmp_path, {"a.py": _HOPS}, capsys)
    assert "ssrf" in r["view"][1]
    assert "fixed" not in r or "ssrf" not in r["fixed"][1]


def test_multi_hop_cross_file_needs_the_switch(tmp_path, capsys, monkeypatch) -> None:
    from axiom.core.config import environment_settings

    monkeypatch.delenv("AXIOM_CROSS_FILE_TAINT", raising=False)
    environment_settings.cache_clear()
    files = {
        "pkg/__init__.py": "",
        "pkg/net.py": "import requests\ndef get(u):\n    return requests.get(u)\n"
        "def wrap(u):\n    return get(u)\n",
        "b.py": "from flask import request\nfrom pkg.net import wrap\n"
        "def view():\n    return wrap(request.args['u'])\n",
    }
    off = _risk(tmp_path, files, capsys)
    assert "view" not in off or "ssrf" not in off["view"][1]
    monkeypatch.setenv("AXIOM_CROSS_FILE_TAINT", "true")
    environment_settings.cache_clear()
    try:
        assert "ssrf" in _risk(tmp_path, files, capsys)["view"][1]
    finally:
        monkeypatch.delenv("AXIOM_CROSS_FILE_TAINT")
        environment_settings.cache_clear()
