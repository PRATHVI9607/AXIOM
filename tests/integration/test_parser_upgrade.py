"""A parser upgrade re-parses unchanged files, so stored units gain new fields such as public_name."""

from __future__ import annotations

from axiom.services import graph_store, scan_cache, vector_store
from axiom.services.ast_service import ParsedFunction
from tests.integration.test_multi_replica import add_project, make_worker

SRC = 'const o = {"some secret": () => go()}\n'


def _old_parser(parse):
    """`parse` as the previous release behaved: no public_name."""

    def run(*args, **kwargs) -> list[ParsedFunction]:
        fns = parse(*args, **kwargs)
        for fn in fns:
            fn.public_name = ""
        return fns

    return run


async def test_snapshot_from_before_the_upgrade_gets_public_name(tmp_path, monkeypatch):
    pid = "parser-upgrade"
    await add_project(pid)
    path = tmp_path / "a.js"
    path.write_text(SRC)

    async def stored() -> list[str]:
        state = await graph_store.load(pid)
        assert state is not None
        return [f.get("public_name", "") for fns in state["files"].values() for f in fns]

    for full in (True, False):  # workspace and single-file analysis
        old = make_worker()
        old._rules = b"rules of the previous release"
        with monkeypatch.context() as m:
            m.setattr(old.parser, "parse_file", _old_parser(old.parser.parse_file))
            await old.analyze_paths(pid, [str(path)], full=full)
        assert await stored() == [""]

        sent: list[str] = []
        new = make_worker()
        build = new.embedder.build_descriptor
        monkeypatch.setattr(
            new.embedder, "build_input", lambda fn, b=build, out=sent: out.append(b(fn)) or out[-1]
        )
        await new.analyze_paths(pid, [str(path)], full=full)  # same bytes, new parser
        assert await stored() == ["method"]
        assert len(sent) == 1 and "secret" not in sent[0]


def test_cli_scan_cache_is_keyed_by_the_parser(tmp_path, monkeypatch):
    assert "axiom.services.ast_service" in scan_cache._RULE_MODULES
    path = tmp_path / "a.js"
    path.write_text(SRC)

    def names() -> list[str]:
        ((fns, _),) = scan_cache.scan_files([(str(path), False, False)], cache_dir=tmp_path / "c")
        return [f.public_name for f in fns]

    with monkeypatch.context() as m:
        parser = scan_cache.importlib.import_module("axiom.services.ast_service").get_parser()
        m.setattr(parser, "parse_file", _old_parser(parser.parse_file))
        m.setattr(scan_cache, "rules_hash", lambda: "previous release")
        assert names() == [""]
    assert names() == ["method"]


def meta_old(meta: dict) -> dict:
    """Vector metadata as the previous release wrote it."""
    return {k: meta[k] for k in ("function_name", "qualified_name")}


async def test_parser_upgrade_overwrites_every_stored_vector_name(tmp_path, monkeypatch):
    """A Chroma filled by the previous release holds raw names: the next analysis replaces them."""
    pid = "parser-upgrade-vectors"
    await add_project(pid)
    paths = [tmp_path / "a.js", tmp_path / "b.js"]
    for path in paths:
        path.write_text(SRC)

    old = make_worker()
    old._rules = b"rules of the previous release"
    with monkeypatch.context() as m:
        m.setattr(old.parser, "parse_file", _old_parser(old.parser.parse_file))
        m.setattr(vector_store, "_scalar_meta", lambda meta, project: dict(meta_old(meta)))
        await old.analyze_paths(pid, [str(p) for p in paths], full=True)

    def names(store) -> list[str]:
        return sorted(
            meta[key]
            for collection in store._mem.values()
            for k, (_, meta) in collection.items()
            if k.startswith(f"{pid}:")
            for key in ("function_name", "qualified_name")
        )

    assert names(old.store) == ["some secret"] * 4
    new = make_worker()
    new.store = old.store  # the same remote collections
    await new.analyze_paths(pid, [str(p) for p in paths], full=True)
    assert names(new.store) == ["method"] * 4
