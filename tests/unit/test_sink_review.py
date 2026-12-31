"""Regressions from the review of the CVE sink models: callee checks, internal redirects, cost."""

from __future__ import annotations

import pytest

from axiom.services import gnn_service
from axiom.services.ast_service import get_parser
from axiom.services.gnn_service import DATA_FLOWS_TO, IntentGraph, get_gnn
from axiom.services.taint import _js_internal_url


def _graph(path: str, code: str) -> tuple[IntentGraph, dict[str, str], dict[str, list[str]]]:
    functions = get_parser().parse_file(path, code)
    graph = get_gnn().build_graph(functions)
    ids = {f.function_name: f.id for f in functions}
    return graph, ids, {n: graph.nodes[i].features["signals"] for n, i in ids.items()}


def _js_handler(callee: str, arg: str) -> str:
    return f"{callee}function handler(req, res) {{\n  run(res, {arg})\n}}\n"


@pytest.mark.parametrize(
    "callee,arg,signal",
    [
        (
            "function run(res, name) {\n  res.send('<b>' + escapeHtml(name))\n}\n",
            "req.query.n",
            "xss",
        ),
        ("function run(res, x) {\n  libxml.parseXml(x)\n}\n", "req.body", "xxe"),
        ("function run(res, p) {\n  res.redirect('/app' + p)\n}\n", "req.query.p", "open_redirect"),
    ],
    ids=["escaped-in-callee", "no-noent", "internal-redirect"],
)
def test_callee_checks_apply_across_the_call(callee: str, arg: str, signal: str) -> None:
    _, _, found = _graph("a.js", _js_handler(callee, arg))
    assert signal not in found["handler"]


def test_unsafe_callee_still_reaches_the_caller() -> None:
    callee = "function run(res, name) {\n  res.send('<b>' + name)\n}\n"
    assert "xss" in _graph("a.js", _js_handler(callee, "req.query.n"))[2]["handler"]


@pytest.mark.parametrize(
    "body",
    [
        "async def login(settings: Settings = Depends(get_settings)):\n"
        "    return RedirectResponse(f'{GITHUB}?{settings.client}')\n",
        "async def cb(code: str):\n    t = exchange(code)\n"
        "    return RedirectResponse(f'{settings.frontend}/#{t}')\n",
    ],
    ids=["depends-default", "settings-host"],
)
def test_redirect_to_a_coded_origin_is_internal(body: str) -> None:
    _, _, found = _graph("a.py", "@router.get('/x')\n" + body)
    assert not any("open_redirect" in s for s in found.values())


def test_redirect_to_a_parameter_still_fires() -> None:
    code = "@router.get('/x')\nasync def go(next: str):\n    return RedirectResponse(f'{next}/a')\n"
    assert "open_redirect" in _graph("a.py", code)[2]["go"]


@pytest.mark.parametrize(
    "body",
    [
        "window.location.href = '/login?next=' + encodeURIComponent(location.search)",
        "const q = new URLSearchParams(location.search).get('q')\n"
        "  window.open('https://twitter.com/intent/tweet?text=' + encodeURIComponent(q))",
    ],
    ids=["same-origin", "fixed-origin"],
)
def test_js_redirect_with_a_fixed_prefix_is_not_open(body: str) -> None:
    _, _, found = _graph("a.js", f"function go() {{\n  {body}\n}}\n")
    assert "open_redirect" not in found["go"]


def test_self_method_finding_has_a_flow_edge() -> None:
    code = (
        "class Login:\n    def _go(self, url):\n        self.redirect(url)\n"
        "    def get(self):\n        self._go(self.get_argument('next'))\n"
    )
    graph, ids, _ = _graph("a.py", code)
    assert any(
        e.source == ids["get"] and e.target == ids["_go"] and e.type == DATA_FLOWS_TO
        for e in graph.edges
    )


def test_many_js_helper_calls_are_analysed_once_per_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    helpers = "".join(f"function h{j}(a, b) {{\n  return fetch(a + b)\n}}\n" for j in range(40))
    body = "\n".join(f"  const v{k} = x{k} + y{k}" for k in range(60))
    calls = "".join(f"  h{j}(p, q)\n" for j in range(40))
    callers = "".join(f"function c{i}(p, q) {{\n{body}\n{calls}}}\n" for i in range(40))
    functions = get_parser().parse_file("a.js", helpers + callers)
    built: list[str] = []

    class Counted(gnn_service.JsCaller):
        def __init__(self, text: str) -> None:
            built.append(text)
            super().__init__(text)

    monkeypatch.setattr(gnn_service, "JsCaller", Counted)
    get_gnn().build_graph(functions)
    assert len(built) == 40  # one per caller, not one per call edge


@pytest.mark.parametrize(
    "target,bound",
    [("location.origin + n", '"@evil.com"'), ("location.origin + n", "req.query.n")],
    ids=["literal", "request"],
)
def test_origin_concatenation_is_internal_only_with_a_literal_path(target: str, bound: str) -> None:
    text = f"const n = {bound}\nres.redirect({target})"
    assert not _js_internal_url(text, target + ")")
    assert _js_internal_url(text, "location.origin + '/x?n=' + n)")


def test_redirect_to_origin_plus_request_data_is_open() -> None:
    body = "function go(req, res) {\n  res.redirect(location.origin + req.query.n)\n}\n"
    assert "open_redirect" in _graph("a.js", body)[2]["go"]


def test_string_prefix_without_file_access_is_not_a_containment_check() -> None:
    code = "function f(file, scopeDir) {\n  return file.path.startsWith(scopeDir)\n}\n"
    assert "path_prefix_check" not in _graph("a.js", code)[2]["f"]


@pytest.mark.parametrize(
    "body,fires",
    [
        ("const p = path.join(dir, file.originalname)\n  fs.writeFileSync(p, b)", True),
        ("fs.writeFileSync(path.join(dir, file.originalname), b)", True),
        ("const p = path.join(dir, sanitize(file.originalname))\n  fs.writeFileSync(p, b)", False),
        ("const p = path.join(dir, file.originalname)\n  console.log(p)", False),
        ("console.log(path.join(dir, file.originalname))", False),
    ],
    ids=["bound", "inline", "sanitized", "bound-logged", "inline-logged"],
)
def test_archive_name_must_reach_the_file_system(body: str, fires: bool) -> None:
    code = f"function save(file, dir, b) {{\n  {body}\n}}\n"
    assert ("archive_slip" in _graph("a.js", code)[2]["save"]) is fires
