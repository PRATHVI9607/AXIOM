# Static test selection must not drop a test that can reach the change by any path.
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from axiom.cli import is_test_path, load_project
from axiom.services.insights import test_impact as select

CORE = """
class Base:
    def run(self, x):
        return self.step(x)

    def step(self, x):
        return x


class Option(Base):
    def step(self, x):
        return x + 2


class Command:
    def invoke(self, x):
        return self.parse(x)

    def parse(self, x):
        return x + 2

    def __call__(self, x):
        return self.parse(x)


class Runner:
    def invoke(self, cmd, x):
        return cmd.invoke(x)


def command(fn):
    return Command()


def apply(fn, x):
    return fn(x)


def lonely(x):
    return x
"""

TESTS = """
from pkg.core import Command, Option, apply, command, lonely


def test_direct():
    assert Option().step(1) == 3
    assert Command().parse(1) == 3


def test_unrelated():
    assert lonely(1) == 1
"""


def selected(tmp_path: Path, files: dict[str, str], name: str) -> tuple[set[str], dict]:
    """Names of the tests selected when function `name` (maybe `Class.name`) changes."""
    for rel, text in {"pkg/__init__.py": "", "pkg/core.py": CORE, **files}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    functions, graph = load_project(tmp_path)
    ids = {
        f.id for f in functions if ".".join(p for p in (f.class_name, f.function_name) if p) == name
    }
    assert ids, name
    res = select(
        graph,
        functions,
        ids,
        is_test=lambda p: is_test_path(Path(p).relative_to(tmp_path).as_posix()),
        root=str(tmp_path),
    )
    return {t["name"] for t in res["tests"]}, res


def one(tmp_path: Path, body: str, name: str, **extra: str) -> set[str]:
    files = {"tests/test_core.py": TESTS + body, **{f"tests/{k}.py": v for k, v in extra.items()}}
    return selected(tmp_path, files, name)[0]


def test_fixture_injected_object(tmp_path):
    conftest = (
        "import pytest\nfrom pkg.core import Runner\n\n\n"
        "@pytest.fixture\ndef engine():\n    return Runner()\n\n\n"
        "@pytest.fixture\ndef runner(engine):\n    return engine\n"
    )
    body = "\n\ndef test_fixture(runner):\n    assert runner.invoke(object(), 1)\n"
    assert "test_fixture" in one(tmp_path, body, "Runner.invoke", conftest=conftest)


def test_autouse_fixture_reaches_every_test_below_its_conftest(tmp_path):
    conftest = (
        "import pytest\nfrom pkg.core import lonely\n\n\n"
        "@pytest.fixture(autouse=True)\ndef env():\n    lonely(0)\n"
    )
    assert one(tmp_path, "", "lonely", conftest=conftest) == {"test_direct", "test_unrelated"}


@pytest.mark.parametrize("changed", ["Command.parse", "Command.__call__", "command"])
def test_decorator_that_returns_an_object(tmp_path, changed):
    body = "\n\n@command\ndef cli():\n    pass\n\n\ndef test_decorated():\n    assert cli(1)\n"
    assert "test_decorated" in one(tmp_path, body, changed)


@pytest.mark.parametrize("changed", ["Option.step", "Base.run"])
def test_override_fans_out_over_the_hierarchy(tmp_path, changed):
    body = "\n\ndef test_override():\n    assert Option().run(1) == 3\n"
    assert "test_override" in one(tmp_path, body, changed)


@pytest.mark.parametrize(
    "lookup",
    [
        "getattr(Option(), 'step')(1)",
        "getattr(Option(), name)(1)",
        "getattr(Option(), f'st{name}')(1)",
        "globals()[name](1)",
        "getattr(Option(), 'st' + 'ep')(1)",
    ],
)
def test_string_lookups(tmp_path, lookup):
    body = f"\n\ndef test_lookup(name='step'):\n    assert {lookup}\n"
    assert "test_lookup" in one(tmp_path, body, "Option.step")


def test_callbacks_and_registries(tmp_path):
    body = (
        "\n\nTABLE = {'k': lonely}\n\n\n"
        "def test_callback():\n    assert apply(Option().step, 1) == 3\n\n\n"
        "def test_registry():\n    assert TABLE['k'](1)\n"
    )
    assert "test_callback" in one(tmp_path, body, "Option.step")
    assert "test_registry" in one(tmp_path, body, "lonely")


def test_unrelated_tests_are_still_dropped(tmp_path):
    got, res = selected(tmp_path, {"tests/test_core.py": TESTS}, "Option.step")
    assert got == {"test_direct"} and not res["run_all"]


def test_forwarding_getattr_and_external_processes_do_not_select_everything(tmp_path):
    wrapper = (
        "import subprocess\n\n\nclass Wrapper:\n"
        "    def __getattr__(self, name):\n        return getattr(self.inner, name)\n\n\n"
        "def pager():\n    subprocess.run(['less'])\n"
    )
    body = "\n\ndef test_wrapper():\n    from pkg.wrap import Wrapper, pager\n    pager()\n"
    files = {"tests/test_core.py": TESTS + body, "pkg/wrap.py": wrapper}
    assert selected(tmp_path, files, "Option.step")[0] == {"test_direct"}


def test_module_level_binding_is_visible_only_to_importers(tmp_path):
    files = {
        "tests/test_core.py": TESTS + "\n\ndef test_name():\n    handle = 1\n    assert handle\n",
        "pkg/bound.py": "from pkg.core import lonely\nhandle = lonely\n",
        "tests/test_bound.py": "from pkg.bound import handle\n\n\ndef test_bound():\n    handle(1)\n",
    }
    assert selected(tmp_path, files, "lonely")[0] == {"test_unrelated", "test_bound"}


def test_an_external_decorator_does_not_bind_the_function_to_its_module(tmp_path):
    lib = "import typing as t\n\n\n@t.no_type_check\ndef lonely2():\n    pass\n\n\nV = t.TypeVar('V')\n"
    files = {
        "tests/test_core.py": TESTS
        + "\n\ndef test_typing():\n    from pkg.lib import V\n    assert V\n",
        "pkg/lib.py": lib,
        "tests/typing/sample.py": "",
    }
    assert selected(tmp_path, files, "lonely2")[0] == set()


def test_computed_names_in_code_no_test_imports_do_not_select_everything(tmp_path):
    script = "def load(name):\n    return __import__(name).run_it()\n\n\ndef run_it():\n    pass\n"
    files = {"tests/test_core.py": TESTS, "examples/load.py": script}
    assert selected(tmp_path, files, "Option.step")[0] == {"test_direct"}


def test_names_alone_do_not_link_super_nested_defs_or_parameters(tmp_path):
    other = (
        "from pkg.core import lonely\n\n\nclass Other:\n    def __init__(self):\n        lonely(1)\n\n\n"
        "class Base:\n    def __init__(self):\n        pass\n\n\n"
        "class Err(Base):\n    def __init__(self):\n        super().__init__()\n\n\n"
        "def takes(lonely):\n    kept = lonely\n    return dict(lonely=kept)\n"
    )
    body = (
        "from pkg.other import Err, takes\n\n\ndef test_err():\n    Err()\n    takes(1)\n\n\n"
        "def test_nested():\n    def helper():\n        from pkg.core import lonely\n\n"
        "        lonely(1)\n\n    helper()\n\n\ndef test_local():\n    helper = 1\n    assert helper\n"
    )
    files = {"pkg/other.py": other, "tests/test_other.py": body}
    assert selected(tmp_path, files, "lonely")[0] == {"test_nested"}


def test_a_string_cannot_name_code_in_a_module_nothing_loads(tmp_path):
    script = "from pkg.core import lonely\n\n\ndef cli():\n    lonely(1)\n"
    body = "\n\ndef test_prog():\n    assert 'cli'\n"
    files = {"tests/test_core.py": TESTS + body, "examples/demo.py": script}
    assert selected(tmp_path, files, "lonely")[0] == {"test_unrelated"}


def test_computed_calls_in_another_language_do_not_select_everything(tmp_path):
    files = {
        "tests/test_core.py": TESTS,
        "static/a.js": "function run(o, k) { return o[k]() }\nrun({}, 'x')\n",
    }
    got, res = selected(tmp_path, files, "Option.step")
    assert got == {"test_direct"} and not res["run_all"]


@pytest.mark.parametrize(
    "lib",
    [
        "NAME = 'st' + 'ep'\n\n\ndef call(o):\n    return getattr(o, NAME)(1)\n",
        "def pick(o, name):\n    return getattr(o, name)(1)\n\n\n"
        "def call(o):\n    return pick(o, 'st' + 'ep')\n",
    ],
)
def test_a_name_composed_elsewhere_still_selects(tmp_path, lib):
    body = "\n\ndef test_composed():\n    from pkg.lib import call\n    assert call(object())\n"
    files = {"tests/test_core.py": TESTS + body, "pkg/lib.py": lib}
    assert "test_composed" in selected(tmp_path, files, "Option.step")[0]


def test_self_calls_do_not_reach_a_sibling_override(tmp_path):
    lib = (
        "class A:\n    def go(self):\n        return 1\n\n\n"
        "class B(A):\n    def go(self):\n        return 2\n\n\n"
        "class C(A):\n    def go(self):\n        return 3\n\n    def use(self):\n        return self.go()\n"
    )
    body = "\n\ndef test_c():\n    from pkg.lib import C\n    C().use()\n"
    files = {"tests/test_core.py": TESTS + body, "pkg/lib.py": lib}
    assert selected(tmp_path, files, "B.go")[0] == set()


def test_cached_facts_follow_the_file_content(tmp_path):
    files = {"tests/test_core.py": TESTS}
    assert selected(tmp_path, files, "lonely")[0] == {"test_unrelated"}
    body = "\n\ndef test_later():\n    lonely(2)\n"
    again = selected(tmp_path, {"tests/test_core.py": TESTS + body}, "lonely")[0]
    assert again == {"test_unrelated", "test_later"}


def test_an_imported_registry_decorator_hands_the_function_over(tmp_path):
    files = {
        "tests/test_core.py": TESTS,
        "registry.py": "_H = []\n\n\ndef register(fn):\n    _H.append(fn)\n    return fn\n\n\n"
        "def run_all():\n    return [h() for h in _H]\n",
        "plugins.py": "from registry import register\n\n\n@register\ndef f():\n    return 2\n",
        "test_reg.py": "import plugins\nfrom registry import run_all\n\n\n"
        "def test_all():\n    assert run_all()\n",
    }
    assert "test_all" in selected(tmp_path, files, "f")[0]


def test_every_test_reaching_computed_names_is_said_so(tmp_path):
    body = "\n\ndef load(name):\n    return __import__(name)\n\n\n"
    tests = TESTS.replace("def test_direct():", "def test_direct():\n    load('a')").replace(
        "def test_unrelated():", "def test_unrelated():\n    load('a')"
    )
    got, res = selected(tmp_path, {"tests/test_core.py": tests + body}, "Option.step")
    assert got == {"test_direct", "test_unrelated"}
    assert res["run_all"] and "load (`__import__`)" in res["reason"]


def test_concurrent_selections_over_many_projects(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    loaded = []
    for k in range(8):
        root = tmp_path / str(k)
        for rel, text in {"pkg/__init__.py": "", "pkg/core.py": CORE, "test_m.py": TESTS}.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        loaded.append((root, *load_project(root)))

    def run(case):
        root, functions, graph = case
        ids = {f.id for f in functions if f.function_name == "lonely"}
        res = select(graph, functions, ids, is_test=lambda p: "test_" in p, root=str(root))
        return [t["name"] for t in res["tests"]]

    with ThreadPoolExecutor(8) as pool:
        assert all(r == ["test_unrelated"] for r in pool.map(run, loaded * 40))


def test_facts_come_from_the_scan_and_are_cached_privately(tmp_path):
    for rel, text in {"pkg/__init__.py": "", "pkg/core.py": CORE, "test_m.py": TESTS}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    for _ in range(2):  # computed, then read back from the cache
        facts: dict = {}
        functions, graph = load_project(tmp_path, use_cache=True, facts=facts)
        assert str(tmp_path / "pkg/core.py") in facts
    cached = (tmp_path / ".axiom/cache/v1").glob("??/*")
    # scan entries are compressed; the resolver's plain JSON cache holds no source
    entries = [e for e in cached if e.read_bytes()[:1] == b"x"]
    assert entries and all(e.stat().st_mode & 0o077 == 0 for e in entries)
    assert (tmp_path / ".axiom/cache/v1").stat().st_mode & 0o077 == 0


def test_javascript_module_code_runs_all(tmp_path):
    files = {
        "src/a.js": "export function lonely(x) { return x }\n",
        "src/eager.js": "import { lonely } from './a'\nexport const X = lonely(1)\n",
        "src/a.test.js": "import { lonely } from './a'\ntest('t', () => { lonely(1) })\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    res = selected(tmp_path, {}, "lonely")[1]
    assert res["run_all"] and "src/eager.js" in res["reason"]


def test_import_time_change_reaches_only_the_tests_that_can_import_it(tmp_path):
    files = {
        "tests/test_core.py": TESTS,
        "tests/test_eager.py": "import pkg.eager\n\n\ndef test_eager():\n    assert pkg.eager\n",
        "pkg/eager.py": "from pkg.core import lonely\nX = lonely(1)\n",
        "examples/demo.py": "from pkg.core import lonely\nlonely(1)\n",
    }
    got, res = selected(tmp_path, files, "lonely")
    assert got == {"test_unrelated", "test_eager"} and not res["run_all"]


@pytest.mark.parametrize(
    "how",
    [
        {"pytest.ini": "[pytest]\naddopts = -p pkg.plugin\n"},
        {"tests/conftest.py": 'pytest_plugins = ["pkg.plugin"]\n'},
    ],
)
def test_module_loaded_by_name_runs_for_the_tests_that_load_it(tmp_path, how):
    plugin = "from pkg.core import lonely\nX = lonely(1)\n"
    files = {"tests/test_core.py": TESTS, "pkg/plugin.py": plugin, **how}
    assert selected(tmp_path, files, "lonely")[0] == {"test_direct", "test_unrelated"}


def test_inherited_test_is_selected_under_the_subclass(tmp_path):
    files = {
        "tests/test_core.py": "from pkg.core import lonely\n\n\nclass TestA:\n"
        "    def test_it(self):\n        assert lonely(1)\n",
        "tests/test_more.py": "from test_core import TestA\n\n\nclass TestB(TestA):\n    pass\n",
    }
    res = selected(tmp_path, files, "lonely")[1]
    assert any(t["node_id"].endswith("test_more.py::TestB::test_it") for t in res["tests"])


_SHARED = (
    "import pytest\nSTATE = {}\n\n\n@pytest.fixture(autouse=True)\ndef env():\n"
    "    STATE['x'] = 1\n\n\ndef test_a():\n    assert STATE\n\n\n"
    "class TestK:\n    def test_k(self):\n        assert STATE\n"
)


@pytest.mark.parametrize(
    "imports, expected",
    [
        ("from tests.test_a import *\n", {"test_b.py::test_a", "test_b.py::TestK::test_k"}),
        ("from tests.test_a import env, STATE\n", set()),
        (
            "from tests.test_a import test_a as test_again, TestK\n",
            {"test_b.py::test_again", "test_b.py::TestK::test_k"},
        ),
    ],
    ids=["star", "fixture-by-name", "test-by-name"],
)
def test_imported_fixtures_and_tests_run_in_the_importing_module(tmp_path, imports, expected):
    other = f"{imports}\n\ndef test_b():\n    assert True\n"
    files = {"tests/__init__.py": "", "tests/test_a.py": _SHARED, "tests/test_b.py": other}
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    functions, graph = load_project(tmp_path)
    env = {f.id for f in functions if f.function_name == "env"}
    res = select(graph, functions, env, is_test=lambda p: "test_" in p, root=str(tmp_path))
    got = {t["node_id"].split("tests/")[-1] for t in res["tests"]}
    assert "test_b.py::test_b" in got and not res["run_all"]
    assert {n for n in got if n.startswith("test_b") and n != "test_b.py::test_b"} == expected


def test_what_runs_in_the_importing_module_runs_the_imported_test(tmp_path):
    """An autouse fixture of test_b also wraps the tests test_b imports from test_a."""
    files = {
        "lib.py": "def f():\n    return 1\n",
        "tests/__init__.py": "",
        "tests/test_a.py": "def test_a():\n    assert True\n",
        "tests/test_b.py": "import pytest\nfrom lib import f\nfrom tests.test_a import *\n\n\n"
        "@pytest.fixture(autouse=True)\ndef env():\n    f()\n\n\ndef test_b():\n    pass\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    functions, graph = load_project(tmp_path)
    changed = {f.id for f in functions if f.function_name == "f"}
    res = select(graph, functions, changed, is_test=lambda p: "test_" in p, root=str(tmp_path))
    assert "tests/test_b.py::test_a" in {
        t["node_id"].removeprefix(f"{tmp_path}/") for t in res["tests"]
    }


_ADD = "def test_gen():\n    assert f() == 1\n"


@pytest.mark.parametrize(
    "where, code",
    [
        ("tests/test_g.py", "globals().update(test_gen=make())\n"),
        ("tests/test_g.py", "globals()['test_gen'] = make()\n"),
        ("tests/test_g.py", "vars()['test_gen'] = make()\n"),
        ("tests/test_g.py", "import sys\nsetattr(sys.modules[__name__], 'test_gen', make())\n"),
        ("tests/test_g.py", "exec('test_gen = make()')\n"),
        ("tests/test_g.py", "def add(ns):\n    ns['test_gen'] = make()\n\n\nadd(globals())\n"),
        ("tests/conftest.py", "globals().update(pytest_configure=lambda config: None)\n"),
        ("tests/gen.py", "globals()['test_gen'] = make()\n"),  # star-imported by test_g
    ],
    ids=["update", "item", "vars", "setattr", "exec", "handed-over", "conftest", "star"],
)
def test_a_namespace_built_at_run_time_runs_all(tmp_path, where, code):
    make = "from lib import f\n\n\ndef make():\n    def check():\n        assert f() == 1\n\n    return check\n\n\n"
    files = {
        "lib.py": "def f():\n    return 1\n\n\ndef g():\n    return 2\n",
        "tests/__init__.py": "",
        "tests/test_other.py": "from lib import g\n\n\ndef test_other():\n    assert g()\n",
        where: make + code,
    }
    if where.endswith("gen.py"):
        files["tests/test_g.py"] = "from tests.gen import *\n"
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    (tmp_path / "conftest.py").write_text("")  # puts the root on sys.path
    run = subprocess.run(  # the probe is real: pytest runs what no function in the file declares
        [sys.executable, "-m", "pytest", "-q", "--co", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert ("conftest" in where) or "::test_gen" in run.stdout
    functions, graph = load_project(tmp_path)
    changed = {f.id for f in functions if f.function_name == "g"}
    res = select(graph, functions, changed, is_test=lambda p: "test_" in p, root=str(tmp_path))
    assert res["run_all"] and where in res["reason"]


def test_reading_the_namespace_stays_selective(tmp_path):
    body = (
        "from lib import f\nNAMES = list(globals().keys())\nSELF = globals()['__name__']\n"
        "KNOWN = globals().get('x')\n\n\ndef test_f():\n    exec('x = 1')\n    assert f()\n\n\ndef test_idle():\n    pass\n"
    )
    (tmp_path / "lib.py").write_text("def f():\n    return 1\n")
    (tmp_path / "test_r.py").write_text(body)
    functions, graph = load_project(tmp_path)
    changed = {f.id for f in functions if f.function_name == "f"}
    res = select(graph, functions, changed, is_test=lambda p: "test_" in p, root=str(tmp_path))
    assert not res["run_all"], res["reason"]
