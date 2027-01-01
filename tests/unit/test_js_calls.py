"""JS/TS call graph: module resolution and value flow (base tier), TypeScript provider."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from axiom.cli import load_project
from axiom.core.config import get_settings
from axiom.facts.build import build_store, graph_edges
from axiom.services import ts_provider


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


def typescript_dir() -> Path | None:
    for base in (Path.home() / ".cache/axiom-eval/js/ky", Path(__file__).parents[2] / "dashboard"):
        if (found := base / "node_modules" / "typescript").is_dir():
            return found
    return None


@pytest.mark.skipif(not (shutil.which("node") and typescript_dir()), reason="needs typescript")
def test_boosted_tier_replaces_a_name_guess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "a.ts": "export class A { go() {} }\nexport function make(): A { return new A() }\n",
        "b.ts": "import {make} from './a'\nexport function run() { make().go() }\n",
    }
    monkeypatch.setenv("AXIOM_TYPESCRIPT", str(typescript_dir()))
    get_settings.cache_clear()
    try:
        assert ("b.ts:run", "a.ts:A.go", "exact") in graph(tmp_path, files, use_cache=True)
        functions, built = load_project(tmp_path)
        store = build_store(functions, built)
        boosted = [f for f in store.by_kind("calls") if f.tier == "boosted"]
        assert boosted and {f.provider for f in boosted} == {"typescript"}
        assert {(e.source, e.target) for e in graph_edges(store)} == {
            (e.source, e.target) for e in built.edges
        }
        monkeypatch.setattr(ts_provider, "_run", lambda *a: pytest.fail("cache missed"))
        assert ("b.ts:run", "a.ts:A.go", "exact") in graph(tmp_path, {}, use_cache=True)
    finally:
        get_settings.cache_clear()


@pytest.mark.skipif(not (shutil.which("node") and typescript_dir()), reason="needs typescript")
def test_compiler_never_names_a_getter_or_a_reassignable_binding(tmp_path: Path) -> None:
    (tmp_path / "a.ts").write_text(
        "export class C { get text(): () => void { return () => {} } }\n"
        "let set: () => void = () => {}\nexport function later(f: () => void) { set = f }\n"
        "export function run() { new C().text(); set() }\n"
    )
    found = ts_provider.resolve_calls([str(tmp_path / "a.ts")], typescript_dir())
    assert [c for c in found[str(tmp_path / "a.ts")] if c[1] in ("text", "set")] == []


def test_provider_is_off_by_default_and_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ts_provider.package(str(tmp_path)) is None
    monkeypatch.setenv("AXIOM_TYPESCRIPT", "project")
    get_settings.cache_clear()
    try:
        assert ts_provider.package(str(tmp_path)) is None
    finally:
        get_settings.cache_clear()


def test_a_broken_compiler_leaves_the_base_tier(tmp_path: Path) -> None:
    (tmp_path / "ts").mkdir()
    (tmp_path / "ts" / "package.json").write_text("{}")
    (tmp_path / "a.js").write_text("function a() {}\n")
    assert ts_provider.resolve_calls([str(tmp_path / "a.js")], tmp_path / "ts") == {}
