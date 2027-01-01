"""JS/TS call graph: module resolution and value flow."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from axiom.cli import load_project
from axiom.services.ast_service import ParsedFunction, collect_source_files, get_parser
from axiom.services.gnn_service import BuildMemo, get_gnn
from axiom.services.js_flow import JSFlow
from tests.conftest import write_files


def graph(root: Path, files: dict[str, str], **kw: object) -> set[tuple[str, str, str]]:
    """(caller, callee, confidence) of the CALLS edges, names being `file:qualified`."""
    for rel, code in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(code)
    functions, built = load_project(root, **kw)
    name = {f.id: f"{Path(f.file_path).name}:{f.qualified_name}" for f in functions}
    return {
        (name[e.source], name[e.target], e.confidence)
        for e in built.call_edges()
        if e.type == "CALLS"
    }


def pairs(edges: set[tuple[str, str, str]]) -> set[tuple[str, str]]:
    return {(a, b) for a, b, c in edges if c != "guess"}


def test_esm_reexports_index_and_package_exports(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "package.json": json.dumps({"name": "pkg", "exports": {".": "./dist/index.js"}}),
        "src/index.js": "export * from './impl/index.js'\nexport {two as deux} from './two'\n",
        "src/impl/index.js": "export function one() {}\n",
        "src/two.js": "export default 1\nexport function two() {}\n",
        "test/use.js": "import {one, deux} from 'pkg'\nfunction run() { one(); deux() }\n",
    }))  # fmt: skip
    assert found == {("use.js:run", "index.js:one"), ("use.js:run", "two.js:two")}


def test_commonjs_exports_object_and_object_literals(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "lib/a.js": "function hidden() {}\nmodule.exports = { shown: hidden, "
                    "obj: { deep() { this.other() }, other() {} } }\n",
        "b.js": "const a = require('./lib/a')\nfunction run() { a.shown(); a.obj.deep() }\n",
    }))  # fmt: skip
    assert found == {
        ("b.js:run", "a.js:hidden"), ("b.js:run", "a.js:deep"), ("a.js:deep", "a.js:other"),
    }  # fmt: skip


def test_this_in_classes_and_prototypes_and_constructors(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "m.js": "class Base { constructor() { this.init() } init() {} run() {} }\n"
                "class Kid extends Base {}\n"
                "function Old() {}\nOld.prototype.a = function () { this.b() }\n"
                "Old.prototype.b = function () {}\n"
                "function main() { const k = new Kid(); k.run(); new Old().a() }\n",
    }))  # fmt: skip
    assert ("m.js:Base.constructor", "m.js:Base.init") in found
    assert ("m.js:main", "m.js:Base.constructor") in found
    assert ("m.js:main", "m.js:Base.run") in found
    assert ("m.js:main", "m.js:Old") in found
    assert {b for a, b in found if a.endswith(":a")} == {"m.js:b"}


def test_callbacks_passed_as_values_and_mixins(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "proto.js": "const proto = module.exports = {}\nproto.handle = function handle() {}\n",
        "app.js": "const mixin = require('merge-descriptors')\nconst proto = require('./proto')\n"
                  "function create() { const app = function (q) { app.handle(q) }\n"
                  "  mixin(app, proto, false); return app }\n"
                  "function each(fn) { fn() }\nfunction work() {}\n"
                  "function main() { each(work) }\n",
    }))  # fmt: skip
    assert ("app.js:each", "app.js:work") in found
    assert any(b == "proto.js:handle" for _, b in found)


def test_library_and_builtin_members_are_not_matched_by_name(tmp_path: Path) -> None:
    found = graph(tmp_path, {
        "a.js": "export const store = { then() {}, save() {} }\n",
        "b.js": "import fs from 'node:fs'\nfunction run(p) { p.then(); fs.save() }\n",
    })  # fmt: skip
    assert pairs(found) == set()


def test_typescript_annotations_and_interfaces(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "a.ts": "export interface Shape { area(): number }\n"
                "export class Square implements Shape { area() { return 1 } }\n",
        "b.ts": "import type {Shape} from './a.js'\nimport {Square} from './a.js'\n"
                "export function total(s: Shape) { return s.area() }\n"
                "export class Box { constructor(private s: Square) {} use() { this.s.area() } }\n",
    }))  # fmt: skip
    assert ("b.ts:total", "a.ts:Square.area") in found
    assert ("b.ts:Box.use", "a.ts:Square.area") in found


def test_a_property_stored_after_it_is_read(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "a.js": "const o = {}\nfunction run() { o.later() }\no.later = function later() {}\n",
    }))  # fmt: skip
    assert found == {("a.js:run", "a.js:later")}


def test_a_user_merge_function_copies_members(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "m.js": "function merge(a) {\n  let out = {}\n"
                "  for (const [k, v] of Object.entries(a)) out = {...out, [k]: v}\n  return out\n}\n"
                "function hit() {}\nfunction run() { merge({hit}).hit() }\n",
    }))  # fmt: skip
    assert ("m.js:run", "m.js:hit") in found


def test_computed_keys_from_known_constants_only(tmp_path: Path) -> None:
    found = pairs(graph(tmp_path, {
        "k.js": "export const verbs = ['get', 'put']\n",
        "a.js": "import {verbs} from './k.js'\nconst api = function api() {}\n"
                "for (const verb of verbs) { api[verb] = function send() {} }\n"
                "const bag = {}\nfunction other() {}\n"
                "export function wire(name) { bag[name] = other }\n"
                "function run() { api.get(); bag.thing() }\n",
    }))  # fmt: skip
    assert found == {("a.js:run", "a.js:send")}


def test_module_level_change_invalidates_the_resolve_cache(tmp_path: Path) -> None:
    files = {
        "a.js": "function one() {}\nfunction two() {}\nexports.pick = one\n",
        "b.js": "const a = require('./a')\nfunction run() { a.pick() }\n",
    }
    assert pairs(graph(tmp_path, files, use_cache=True)) == {("b.js:run", "a.js:one")}
    files["a.js"] = files["a.js"].replace("pick = one", "pick = two")
    assert pairs(graph(tmp_path, files, use_cache=True)) == {("b.js:run", "a.js:two")}


def flow_of(root: Path, files: dict[str, str]) -> JSFlow:
    write_files(root, files)
    functions, _ = load_project(root, use_cache=False)
    return JSFlow(functions, range(len(functions)))


def test_modules_outside_the_scanned_folder_are_never_read(tmp_path: Path) -> None:
    """A project inside a bigger repository must not pull in its neighbours, by `..`, by a
    package name or through a symlink."""
    outside = "export function secret() {}\n"
    write_files(tmp_path, {
        ".git/HEAD": "x", "package.json": '{"name": "top", "main": "other.js"}',
        "other.js": outside, "near/package.json": '{"name": "near", "main": "n.js"}',
        "near/n.js": outside, "real/l.js": outside,
    })  # fmt: skip
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "link").symlink_to(tmp_path / "real")
    flow = flow_of(tmp_path / "proj", {
        "a.js": "import {secret} from '../other.js'\nimport n from 'near'\nimport t from 'top'\n"
                "import l from './link/l.js'\nexport function run() { secret(); n(); t(); l() }\n",
    })  # fmt: skip
    assert [m.name for m in flow.modules] == ["a.js"]


@pytest.mark.parametrize(
    "manifest",
    ["[" * 100_000, '{"exports": ' + '{"a":' * 50_000, '{"name": 1, "main": {"x": 1}}',
     '{"name": "p", "main": "a\\u0000b.js"}', '{"name": "p", "exports": {"./*": null}}', "\\xff"],
)  # fmt: skip
def test_hostile_manifests_do_not_stop_the_analysis(tmp_path: Path, manifest: str) -> None:
    flow = flow_of(tmp_path, {
        "package.json": manifest, "sub/package.json": manifest,
        "a.js": "import {one} from 'p'\nimport {two} from './b'\nimport x from './sub'\n"
                "export function run() { one(); two(); x() }\n",
        "b.js": "export function two() {}\n",
    })  # fmt: skip
    run = next(i for i, f in enumerate(flow.functions) if f.function_name == "run")
    assert {flow.functions[j].function_name for j in flow.targets(run)["two"]} == {"two"}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs permissions")
def test_an_unreadable_folder_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "closed").mkdir()
    write_files(tmp_path, {"a.js": "import p from 'p'\nexport function run() { p() }\n"})
    (tmp_path / "closed").chmod(0)
    try:
        assert len(flow_of(tmp_path, {}).modules) == 1
    finally:
        (tmp_path / "closed").chmod(0o700)


def test_cycles_and_deep_nesting_terminate(tmp_path: Path) -> None:
    deep = "a(" * 3000 + ")" * 3000
    flow = flow_of(tmp_path, {
        "a.js": "import {B} from './b'\nexport class A extends B { m() { this.m() } }\n",
        "b.js": "import {A} from './a'\nexport class B extends A { m() { super.m() } }\n",
        "c.js": f"function f() {{ return {deep} }}\n",
    })  # fmt: skip
    assert {"a.js", "b.js"} <= {m.name for m in flow.modules}


def links(functions: list[ParsedFunction], memo: BuildMemo | None) -> set[tuple[str, ...]]:
    built = get_gnn().build_graph(functions, memo=memo)
    return {(e.source, e.target, e.type, e.confidence) for e in built.edges}


@pytest.mark.parametrize(
    "file,text",
    [
        ("p/index.js", "export {two as go} from './two'\n"),  # a barrel: no function in it
        ("p/package.json", '{"name": "p", "main": "two.js"}'),
        ("p/one.js", "export function go() {}\nexport function two() { go() }\n"),
        ("use.js", "import {two} from 'p/two'\nlet f = two\nexport function run() { f() }\n"),
    ],
)
def test_incremental_build_equals_a_full_one(tmp_path: Path, file: str, text: str) -> None:
    """Regression: an edit to a file without functions, or to a manifest, left old links."""
    write_files(tmp_path, {
        "p/package.json": '{"name": "p", "main": "index.js"}',
        "p/index.js": "export {go} from './one'\n", "p/one.js": "export function go() {}\n",
        "p/two.js": "export function two() {}\nexport function go() {}\n",
        "use.js": "import {go} from 'p'\nexport function run() { go() }\n",
    })  # fmt: skip

    def parsed() -> list[ParsedFunction]:
        return [f for p in collect_source_files(str(tmp_path)) for f in get_parser().parse_file(p)]

    memo = BuildMemo()
    before = links(parsed(), memo)
    write_files(tmp_path, {file: text})
    warm = links(parsed(), memo)
    assert warm == links(parsed(), None) != before


def test_an_edit_resolves_only_what_it_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: one JS edit resolved every JS function of the project again."""
    files = {
        f"m{n}.js": f"function a{n}() {{}}\nexport function b{n}() {{ a{n}() }}\n" for n in range(9)
    }
    write_files(tmp_path, files)
    parse = get_parser().parse_file
    functions = {p: parse(str(tmp_path / p)) for p in files}
    memo = BuildMemo()
    links([f for v in functions.values() for f in v], memo)
    write_files(tmp_path, {"m3.js": files["m3.js"] + "const x = b3\n"})
    functions["m3.js"] = parse(str(tmp_path / "m3.js"))
    asked: list[int] = []
    real = JSFlow.by_name
    monkeypatch.setattr(JSFlow, "digest", lambda self, i: "")  # asks by_name of everything
    monkeypatch.setattr(JSFlow, "by_name", lambda self, i: asked.append(i) or real(self, i))
    memo.links["js"] = {}
    links([f for v in functions.values() for f in v], memo)
    assert len(asked) <= 2
