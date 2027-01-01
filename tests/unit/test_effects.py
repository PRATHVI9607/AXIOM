# Effect summaries, change classification and summary-diff impact.
"""Fields, change kinds, artifact keys, producer/consumer pairs and an end-to-end repo."""

from __future__ import annotations

import asyncio
import json
import textwrap

import pytest

from axiom.facts.build import build_store
from axiom.services import effects
from axiom.services.ast_service import ASTParser
from axiom.services.effects import (
    Program,
    Summary,
    artifact_key,
    changes_between,
    classify_change,
    impact,
    summarise_async,
)
from axiom.services.gnn_service import GNNEngine
from axiom.services.relations import (
    dead_artifacts,
    fed_by_dead,
    liveness,
    orphan_consumers,
    relations,
)


def build(files: dict[str, str]):
    parser, functions, modules = ASTParser(), [], {}
    for name, source in files.items():
        path = f"/repo/{name}"
        modules[path] = textwrap.dedent(source)
        functions += parser.parse_file(path, modules[path])
    graph = GNNEngine().build_graph(functions, is_test=lambda p: "test" in p)
    program = Program(functions, modules, "/repo", lambda p: "test" in p)
    return graph, program


def fid(program: Program, name: str) -> str:
    (found,) = [i for i, f in program.functions.items() if f.qualified_name == name]
    return found


def summary(source: str, name: str = "f") -> Summary:
    _, program = build({"m.py": source})
    found = program.summary(fid(program, name))
    assert found is not None
    return found


def change(old: str, new: str, name: str = "f"):
    return classify_change(name, summary(old, name), summary(new, name))


# ── summary fields ──────────────────────────────────────
def test_return_depends_on_data_and_control():
    s = summary("""
        def f(a, b, c, d):
            if c:
                x = a
            else:
                x = 0
            print(d)
            return x
        """)
    assert s.return_deps == ("a", "c")


def test_mutated_parameters():
    s = summary("def f(a, b, c, d):\n    a.x = 1\n    b.append(2)\n    c[0] = 3\n    return d\n")
    assert s.mutates == ("a", "b", "c")


def test_fields_globals_config_files_and_tables():
    s = summary(
        """
        CACHE = {}

        class User(Model):
            def label(self): return "u"

        class C:
            def f(self, user: User):
                self.total = self.base + 1
                CACHE["k"] = os.environ["HOME_DIR"]
                os.getenv("REGION")
                x = settings.DEBUG
                User.objects.create(name="a")
                user.email = "e"
                user.save()
                open("/etc/app.conf").read()
                Path("out.txt").write_text("1")
        """,
        "C.f",
    )
    assert {"state:m.C.total", "state:m.CACHE", "file:out.txt", "table:user"} <= set(s.writes)
    assert "table:user.email" in s.writes
    assert {"state:m.C.base", "config:HOME_DIR", "config:REGION", "config:DEBUG"} <= set(s.reads)
    assert "file:/etc/app.conf" in s.reads


def test_exceptions_raised_and_caught():
    s = summary("""
        def f(x):
            try:
                if x:
                    raise KeyError(x)
                int(x)
            except LookupError:
                pass
            except ValueError as e:
                raise RuntimeError from e
            assert x
        """)
    assert s.raises == ("AssertionError", "RuntimeError")
    assert s.catches == ("LookupError", "ValueError")


def test_signature_and_annotation_and_json():
    s = summary("def f(a, b=1, *c, d, **e) -> int:\n    return a\n")
    assert s.required == ("a", "d") and s.variadic == (True, True)
    assert "int" in s.return_annotation
    assert json.loads(json.dumps(s.to_dict()))["positional"] == ["a", "b"]
    assert summary("def f(a, b=1, *c, d, **e) -> int:\n    return a\n") == s  # deterministic
    _, program = build({"m.py": "def f(a):\n    return a\n"})
    (got,) = asyncio.run(summarise_async(program, [fid(program, "f")]))
    assert got is not None and got.return_deps == ("a",)


def test_dynamic_keys_are_wildcards():
    s = summary(
        """
        class C:
            def f(self, name, n, sql, db):
                getattr(self, name)
                setattr(self, "fixed", 1)
                os.getenv(f"X_{n}")
                db.execute("SELECT * FROM Users JOIN orders ON 1")
                db.execute(f"SELECT * FROM {name}")
                db.execute("DELETE FROM logs")
        """,
        "C.f",
    )
    assert {"state:m.C.*", "config:X_*", "table:*", "table:users", "table:orders"} <= set(s.reads)
    assert {"state:m.C.fixed", "table:logs"} <= set(s.writes)


# ── change kinds ────────────────────────────────────────
BASE = "def f(a, b):\n    total = a + b\n    return total\n"


@pytest.mark.parametrize(
    ("new", "kinds"),
    [
        ("def f(a, b, c=0):\n    total = a + b\n    return total\n", ("signature",)),
        ("def f(a, b):\n    total = a - b\n    return total\n", ("return contract",)),
        ("def f(a, b):\n    total = a + b\n    notify(a)\n    return total\n", ("side effect",)),
        (
            "def f(a, b):\n    if not a:\n        raise ValueError(a)\n"
            "    total = a + b\n    return total\n",
            ("exception contract",),
        ),
        (
            "def f(a, b):\n    '''Add.'''\n    logger.info(a)\n    result = a + b\n"
            "    return result\n",
            ("internal-only",),
        ),
    ],
)
def test_change_kinds(new, kinds):
    got = change(BASE, new)
    assert got.kinds[: len(kinds)] == kinds
    if kinds == ("signature",):
        assert got.compatible


def test_removed_and_incompatible():
    assert not classify_change("f", summary(BASE), None).compatible
    assert not change(BASE, "def f(a, b, c):\n    return a + b\n").compatible


# a refactor that only renames locals is internal-only, whatever the shape of the function
@pytest.mark.parametrize(
    "body",
    [
        "def f(a):\n    {x} = a\n    for {y} in {x}:\n        if {y}:\n            return {y}\n",
        "def f(a):\n    with open(a) as {x}:\n        {y} = {x}.read()\n    a.seen = {y}\n",
        "def f(a):\n    try:\n        {x} = int(a)\n    except ValueError as {y}:\n"
        "        raise KeyError from {y}\n    return [{x} for _ in a]\n",
        "def f(a):\n    {x} = []\n    {y} = 0\n    while {y} < a:\n        {x}.append({y})\n"
        "        {y} += 1\n    return {x}\n",
    ],
)
@pytest.mark.parametrize("names", [("u", "v"), ("value", "other"), ("v", "u")])
def test_renaming_locals_is_internal_only(body, names):
    got = change(body.format(x="x", y="y"), body.format(x=names[0], y=names[1]))
    assert got.kinds == ("internal-only",) and got.channels == ()


# ── artifact keys ───────────────────────────────────────
@pytest.mark.parametrize(
    "written",
    ["/api/items/{item_id}", "/api/items/:id", "/api/items/${id}", "/api/items/<int:id>/"],
)
def test_route_templates_normalise(written):
    assert artifact_key("route", written, "get") == "route:GET /api/items/{}"


def test_other_keys_normalise():
    assert artifact_key("route", "https://h/api//a?q=1") == "route:GET /api/a"
    assert artifact_key("table", "User.Email") == "table:user.email"
    assert artifact_key("file", "./a//b.txt") == "file:a/b.txt"


def test_router_base_paths():
    _, program = build(
        {
            "api.py": """
                router = APIRouter(prefix="/items")

                @router.get("/{item_id}")
                def get_item(item_id):
                    return item_id
                """,
            "app.py": "def setup(app):\n    app.include_router(router, prefix='/api')\n",
        }
    )
    found = program.summary(fid(program, "get_item"))
    assert found is not None and "route:GET /api/items/{}" in found.produces


# ── producer -> consumer, one pair per artifact kind ────
PAIRS = {
    "state": ("STORE = {}\n\ndef make(x):\n    STORE['a'] = x\n", "def use():\n    return STORE\n"),
    "config": (
        "def make(x):\n    os.environ['REGION'] = x\n",
        "def use():\n    return os.getenv('REGION')\n",
    ),
    "table": (
        "class User(Model):\n    def n(self): return 1\n\ndef make(x):\n"
        "    User.objects.create(name=x)\n",
        "def use():\n    return User.objects.filter(name=1)\n",
    ),
    "file": (
        "def make(x):\n    Path('out/a.json').write_text(x)\n",
        "def use():\n    return open('out/a.json').read()\n",
    ),
    "event": (
        "def make(x):\n    bus.emit('saved', x)\n",
        "@bus.on('saved')\ndef use(x):\n    return x\n",
    ),
    "topic": (
        "def make(x):\n    mq.publish('jobs', x)\n",
        "def use():\n    mq.subscribe('jobs')\n",
    ),
    "route": (
        "@app.get('/api/a')\ndef make(x):\n    return x\n",
        "def use():\n    return requests.get('http://h/api/a')\n",
    ),
}


@pytest.mark.parametrize("kind", PAIRS)
def test_producer_and_consumer(kind):
    maker, user = PAIRS[kind]
    source = maker + "\n" + user
    graph, program = build({"m.py": source})
    (key,) = [k for k in program.summary(fid(program, "make")).produces if k.startswith(kind)]
    assert fid(program, "use") in program.consumers(key)
    edges = [e for e in relations(graph, program) if e.kind == kind]
    assert [(e.source, e.target) for e in edges] == [(fid(program, "use"), fid(program, "make"))]
    assert 0 < edges[0].weight <= edges[0].confidence


def test_type_and_exception_artifacts():
    _, program = build({"m.py": """
                class Token:
                    def ok(self): return True

                class Expired(Exception):
                    def why(self): return ""

                def make() -> Token:
                    raise Expired()

                def use(t: Token):
                    try:
                        make()
                    except Expired:
                        return t.kind
                """})
    made, used = program.summary(fid(program, "make")), program.summary(fid(program, "use"))
    assert {"type:m.Token", "exc:m.Expired"} <= set(made.produces)
    assert {"type:m.Token", "type:m.Token.kind", "exc:m.Expired"} <= set(used.consumes)


def test_unrelated_classes_of_one_name_do_not_share_state():
    graph, program = build({"t.py": """
                def one():
                    class Ctx:
                        def __init__(self): self.val = 1
                        def out(self): return self.val

                def two():
                    class Ctx:
                        def __init__(self): self.val = 2
                        def out(self): return self.val
                """})
    for e in relations(graph, program):
        a, b = program.functions[e.source], program.functions[e.target]
        assert a.qualified_name.split(".")[0] == b.qualified_name.split(".")[0]


def test_what_a_test_produces_stays_with_it():
    graph, program = build(
        {
            "app.py": "def read():\n    return os.getenv('MODE')\n",
            "test_a.py": """
                def test_sets():
                    os.environ['MODE'] = '1'

                def test_routes():
                    @app.get('/add')
                    def add():
                        return 1
                    client.get('/add')
                """,
            "other.py": "@app.get('/add')\ndef add():\n    return 2\n",
        }
    )
    edges = {(e.source, e.target) for e in relations(graph, program) if e.artifact}
    assert (fid(program, "read"), fid(program, "test_sets")) not in edges
    assert (fid(program, "test_routes"), fid(program, "add")) not in edges
    assert (fid(program, "test_routes"), fid(program, "test_routes.add")) in edges


def test_own_assignment_kills_the_read():
    s = summary("class C:\n    def f(self):\n        self.x = 1\n        return self.x\n", "C.f")
    assert "state:m.C.x" not in s.reads


def test_dynamic_keys_stay_out_of_default_relations():
    graph, program = build(
        {"m.py": "def a(n):\n    os.environ[f'X_{n}'] = 1\n\ndef b():\n    os.getenv('X_1')\n"}
    )
    assert not [e for e in relations(graph, program) if e.artifact]
    (edge,) = [e for e in relations(graph, program, include_dynamic=True) if e.artifact]
    assert edge.confidence == 0.2
    assert program.dynamic_keys() == {"config": 1}


# ── liveness, orphans, dead artifacts ───────────────────
def test_only_calls_and_references_make_a_function_live():
    graph, program = build({"m.py": """
                STORE = {}

                def main():
                    use()

                def use():
                    return STORE

                def never_called():
                    STORE['a'] = 1
                """})
    edges = relations(graph, program)
    live = liveness(edges, [fid(program, "main")])
    assert live == {fid(program, "main"), fid(program, "use")}
    assert fed_by_dead(edges, live) == {fid(program, "never_called"): {"state:m.STORE"}}


def test_orphans_and_dead_artifacts():
    _, program = build(
        {
            "proj/settings.py": "NAME = 'x'\n",
            "m.py": """
                class C:
                    def __init__(self):
                        self.unused = 1
                        self.seen = 2

                    def f(self):
                        bus.emit('lost')
                        return self.seen, self.typo, settings.NAME, settings.MISSING, settings.DEBUG

                class D(external.Base):
                    def f(self):
                        return self.inherited

                class E:
                    def __init__(self, **kw):
                        for k, v in kw.items():
                            setattr(self, k, v)

                    def f(self):
                        return self.anything
                """,
        }
    )
    orphans = {k for k, _ in orphan_consumers(program)}
    # DEBUG is a Django default: an orphan only where Django is not installed to say so
    assert orphans - {"config:DEBUG"} == {"state:m.C.typo", "config:MISSING"}
    assert "config:MISSING" not in {
        k for k, _ in orphan_consumers(program, frozenset({"config:MISSING"}))
    }
    assert {k for k, _ in dead_artifacts(program)} == {"state:m.C.unused", "event:lost"}


# ── impact ──────────────────────────────────────────────
REPO = {
    "lib.py": """
        class BadInput(ValueError):
            def why(self): return ""

        LIMITS = {}

        def price(x):
            if x < 0:
                raise BadInput()
            return x * 2

        def fill(box):
            box.append(1)

        def tune(v):
            LIMITS['max'] = v

        def tidy(x):
            y = x + 1
            return y
        """,
    "app.py": """
        from lib import price, fill, tune, tidy, LIMITS

        def uses(x):
            return price(x) + 1

        def ignores(x):
            price(x)
            return 0

        def guards(x):
            try:
                price(x)
            except ValueError:
                return None

        def looks_after():
            box = []
            fill(box)
            return len(box)

        def forgets():
            box = []
            fill(box)

        def reader():
            return LIMITS.get('max')

        def neat(x):
            return tidy(x)

        def top(x):
            return uses(x)
        """,
    "test_app.py": """
        from app import top, neat
        from lib import tidy

        def test_top():
            assert top(1) == 3

        def test_neat():
            assert neat(1) == 2

        def test_tidy():
            assert tidy(1) == 2
        """,
}


def run_impact(edit: tuple[str, str], width: int = 30, capped=None) -> dict[str, str]:
    graph, old = build(REPO)
    files = {**REPO, "lib.py": REPO["lib.py"].replace(*edit)}
    assert files["lib.py"] != REPO["lib.py"]
    _, new = build(files)
    found = impact(graph, old, changes_between(old, new), width, capped)
    return {old.functions[i.function_id].function_name: i.channel for i in found}


def test_changed_return_reaches_only_users_of_the_result():
    found = run_impact(("return x * 2", "return x * 3"))
    assert {"uses", "top", "test_top"} <= set(found)
    assert "ignores" not in found and "guards" not in found


def test_changed_exception_reaches_handlers_and_uncaught_tests():
    found = run_impact(("raise BadInput()", "raise KeyError()"))
    assert found["guards"] == "raise" and found["test_top"] == "raise"
    assert "reader" not in found


def test_changed_mutation_reaches_callers_that_look_again():
    found = run_impact(("box.append(1)", "box.append(2)"))
    assert found.get("looks_after") == "mutate" and "forgets" not in found


def test_changed_write_reaches_readers():
    assert run_impact(("LIMITS['max'] = v", "LIMITS['max'] = v + 1")) == {"reader": "write"}


def test_signature_reaches_every_caller():
    found = run_impact(("def price(x):", "def price(x, y):"))
    assert {"uses", "ignores", "guards", "test_top"} <= set(found)


def test_internal_refactor_reaches_only_its_own_tests():
    assert run_impact(("y = x + 1\n            return y", "z = x + 1\n            return z")) == {
        "test_tidy": "tests"
    }


def test_walk_width_is_capped_and_recorded():
    capped: dict[str, int] = {}
    assert run_impact(("LIMITS['max'] = v", "LIMITS['max'] = 0"), 0, capped) == {}
    assert capped == {"state:lib.LIMITS": 1}


def test_call_on_a_call_result_does_not_crash():
    assert summary("def f(a):\n    return a().get('/x')\n").reads == ()


def test_base_that_shadows_the_class_name_is_external():
    _, program = build({"m.py": """
                class TextWrapper(textwrap.TextWrapper):
                    def f(self):
                        return self.drop_whitespace
                """})
    assert orphan_consumers(program) == []


def test_router_prefixes_are_parsed_once_per_file(monkeypatch):
    source = "router = APIRouter(prefix='/a')\n" + "".join(
        f"def f{i}():\n    return {i}\n" for i in range(5)
    )
    _, program = build({"m.py": source})
    calls = []
    real = effects._mounts
    monkeypatch.setattr(effects, "_mounts", lambda *a: calls.append(a) or real(*a))
    for i in program.functions:
        program.summary(i)
    assert len(calls) == 1


def test_facts_name_the_relation_by_artifact():
    _, program = build({"m.py": """
                def f(n):
                    os.environ['A'] = n
                    os.getenv(f'B_{n}')
                    bus.emit('saved')
                    try:
                        raise KeyError(n)
                    except ValueError:
                        raise Gone()
                """})
    program.summary(fid(program, "f"))
    rows = program.store.outgoing(fid(program, "f"))
    assert {(r.kind, r.object, r.confidence) for r in rows} == {
        ("writes", "config:A", "exact"),
        ("reads", "config:B_*", "guess"),
        ("produces", "event:saved", "exact"),
        ("raises", "exc:Gone", "exact"),
        ("raises", "exc:KeyError", "exact"),
        ("catches", "exc:ValueError", "exact"),
    }


def test_literal_keys_of_a_field_are_separate_artifacts():
    graph, program = build({"m.py": """
                class App:
                    def set_debug(self, v):
                        self.config["DEBUG"] = v

                    def secret(self):
                        return self.config["SECRET"]

                    def debug(self):
                        return self.config.get("DEBUG")

                    def all(self):
                        return dict(self.config)
                """})
    users = {e.source for e in relations(graph, program) if e.artifact}
    assert users == {fid(program, "App.debug"), fid(program, "App.all")}


def test_writing_nothing_writes_nothing():
    s = summary("class C:\n    def f(self):\n        self.stream.write(b'')\n", "C.f")
    assert s.writes == ()


def test_unknown_entry_of_another_objects_field_is_dynamic():
    graph, program = build({"m.py": """
                class App:
                    def secret(self):
                        return self.config["SECRET"]

                def store(app: App, name, v):
                    app.config[name] = v
                """})
    assert not [e for e in relations(graph, program) if e.artifact]


def test_one_summary_parses_only_the_modules_it_imports():
    _, program = build(
        {
            "a.py": "X = 1\n\ndef g():\n    return X\n",
            "b.py": "Y = 1\n\ndef h():\n    return Y\n",
            "c.py": "from a import X\n\ndef f():\n    return X\n",
        }
    )
    found = program.summary(fid(program, "f"))
    assert found is not None and found.reads == ("state:a.X",)
    assert sorted(program._globals) == ["/repo/a.py", "/repo/c.py"]


def test_effects_are_a_fact_provider():
    source = "def make():\n    os.environ['A'] = '1'\n\ndef use():\n    os.getenv('A')\n"
    graph, program = build({"m.py": source})
    functions = list(program.functions.values())
    store = build_store(functions, graph, [effects.EffectsProvider(program.modules, "/repo")])
    assert [f.subject for f in store.incoming("config:A", "writes")] == [fid(program, "make")]
    assert [f.subject for f in store.incoming("config:A", "reads")] == [fid(program, "use")]
    assert {f.provider for f in store.by_kind("reads")} == {"effects"}


# ── regressions from the hand audit of 100 relation edges ──
def test_storing_an_entry_does_not_read_the_field():
    s = summary("class C:\n    def f(self):\n        self.config['A'] = 1\n", "C.f")
    assert s.reads == ()


def test_an_http_client_verb_is_not_a_mutation():
    s = summary("class C:\n    def f(self):\n        self.client.put('/x')\n", "C.f")
    assert s.writes == ()


MODEL = "class Lab(Model):\n    def n(self): return 1\n\n"


def artifact_edges(files: dict[str, str]) -> set[tuple[str, str]]:
    graph, program = build(files)
    name = {i: f.qualified_name for i, f in program.functions.items()}
    return {(name[e.source], name[e.target]) for e in relations(graph, program) if e.artifact}


def test_a_column_write_reaches_only_readers_of_that_column():
    source = MODEL + textwrap.dedent("""
        def rename(pk):
            lab = Lab.objects.get(id=pk)
            lab.build = 'x'
            lab.save()

        def reads_name(pk):
            lab = Lab.objects.get(id=pk)
            return lab.name

        def reads_chain():
            return Lab.objects.get().live

        def reads_build(pk):
            return Lab.objects.get(id=pk).build

        def makes():
            lab = Lab.objects.create(name='a')
            return lab.build
        """)
    users = {u for u, maker in artifact_edges({"m.py": source}) if maker == "rename"}
    # `rename` saves the whole row, so row-level readers stay
    graph, program = build({"m.py": source})
    columns = {
        program.functions[e.source].qualified_name
        for e in relations(graph, program)
        if e.artifact == "table:lab.build"
    }
    assert columns == {"reads_build"} and "reads_build" in users


def test_a_test_database_sees_only_what_the_test_runs():
    edges = artifact_edges(
        {
            "app.py": MODEL + "def add():\n    Lab.objects.create(name='a')\n\n"
            "def drop():\n    Lab.objects.delete()\n",
            "test_a.py": """
                from app import add

                def test_add():
                    add()
                    assert Lab.objects.count()
                """,
        }
    )
    assert ("test_add", "add") in edges and ("test_add", "drop") not in edges


def test_a_standalone_app_serves_only_its_own_directory():
    edges = artifact_edges(
        {
            "labs/one/app.py": """
                app = Flask(__name__)

                @app.post('/register')
                def register():
                    return 1
                """,
            "labs/one/client.py": "def near():\n    requests.post('http://h/register')\n",
            "site/tests.py": "def far():\n    client.post('/register')\n",
        }
    )
    assert edges == {("near", "register")}


def test_nested_blueprint_prefixes_compose():
    _, program = build({"m.py": """
                bp = Blueprint('a', __name__)
                sub = Blueprint('b', __name__)

                @sub.get('/x')
                def inner():
                    return 1

                bp.register_blueprint(sub, url_prefix='/two')
                app.register_blueprint(bp, url_prefix='/one')
                """})
    found = program.summary(fid(program, "inner"))
    assert found is not None and "route:GET /one/two/x" in found.produces


def test_printing_to_a_stream_field_writes_no_state():
    s = summary("class C:\n    def f(self):\n        self.stdout.write('hi')\n", "C.f")
    assert s.writes == ()
