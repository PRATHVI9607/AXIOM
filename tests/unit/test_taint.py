"""Intra-function taint scoring and base-class call resolution."""

import time

import pytest

from axiom.services import taint
from axiom.services.ast_service import ASTParser, ParsedFunction
from axiom.services.gnn_service import get_gnn
from axiom.services.predict_service import FailurePredictor
from tests.unit.test_gnn_predict import edges, fn


def node(src, lang="python"):
    ext = {"python": "py", "javascript": "js", "java": "java", "go": "go"}[lang]
    g = get_gnn().build_graph([fn("f", src, lang=lang, file=f"f.{ext}")])
    return next(iter(g.nodes.values()))


@pytest.mark.parametrize(
    ("src", "lang", "high"),
    [
        ('def f():\n    os.system("ls")', "python", False),
        ("def f(cmd):\n    os.system(cmd)", "python", True),
        (
            'def f():\n    x = request.args["q"]\n    cur.execute(f"select * from t where a={x}")',
            "python",
            True,
        ),
        (
            'CONST = 1\ndef f():\n    cur.execute(f"select * from t where a={CONST}")',
            "python",
            False,
        ),
        (
            'def f(q):\n    cur.execute("select * from t where a=%s", (q,))\n    eval("1")',
            "python",
            False,
        ),
        ("def f(a):\n    b = a.strip()\n    c = b + 'x'\n    eval(c)", "python", True),
        ("def f(:\n    os.system('ls')", "python", True),  # SyntaxError -> conservative
        ("function f(req){ exec(req.query.cmd) }", "javascript", True),
        ('function f(){ exec("ls") }', "javascript", False),
        ('function f(){ child_process.exec("ls -l") }', "javascript", False),
        ('void f(){ Runtime.getRuntime().exec("ls"); }', "java", False),
        ("void f(String c){ Runtime.getRuntime().exec(c); }", "java", True),
        ('func f(){ exec.Command("ls", "-l") }', "go", False),
        ('func f(c string){ exec.Command("sh", "-c", c) }', "go", True),
    ],
)
def test_taint_scoring(src, lang, high):
    n = node(src, lang)
    assert n.features["signals"]
    assert set(n.features["taint"].values()) == {"tainted" if high else "constant"}
    if lang != "go":  # exec.Command's base severity (0.5) is already below the gate
        assert (n.risk_score >= 0.8) is high
    assert high or n.risk_score < 0.7


def test_taint_features_and_reason():
    n = node("def f(cmd):\n    os.system(cmd)")
    assert n.features["taint"] == {"os_system": "tainted"}
    assert node('def f():\n    os.system("ls")').features["taint"] == {"os_system": "constant"}
    assert "taint" not in node("def f():\n    h = hashlib.md5(b'x')").features
    n.features["signals"] = ["os_system"]
    assert "user-controlled input" in FailurePredictor._reason(n, ["g", "f"])


def test_method_text_with_deep_indent_parses():
    src = "def f(self, c):\n        os.system(c)"
    assert node(src).risk_score >= 0.85


def build(files):
    fns = []
    for path, src in files.items():
        fns += ASTParser().parse_file(path, src)
    return get_gnn().build_graph(fns), fns


def test_class_bases_roundtrip_and_langs():
    p = ASTParser()
    got = {
        "a.py": "class A(B, m.C):\n  def f(self): pass\n",
        "a.java": "class A extends B implements C { void f(){} }",
        "a.ts": "class A extends B implements C { f(){} }",
        "a.rs": "impl T for S { fn f(&self){} }",
        "a.cpp": "class A : public B { void f(){} };",
    }
    want = {
        "a.py": ["B", "C"],
        "a.java": ["B", "C"],
        "a.ts": ["B", "C"],
        "a.rs": ["T"],
        "a.cpp": ["B"],
    }
    for path, src in got.items():
        f = p.parse_file(path, src)[0]
        assert f.class_bases == want[path]
        assert ParsedFunction.from_dict(f.to_dict()).class_bases == want[path]


@pytest.mark.parametrize(
    ("path", "base", "child"),
    [
        (
            "py",
            "class Base:\n  def helper(self): pass\n",
            "class Kid(Base):\n  def run(self):\n    self.helper()\n",
        ),
        (
            "ts",
            "class Base { helper(){} }\n",
            "class Kid extends Base { run(){ this.helper() } }\n",
        ),
        (
            "java",
            "class Base { void helper(){} }\n",
            "class Kid extends Base { void run(){ this.helper(); } }\n",
        ),
    ],
)
def test_inherited_method_links(path, base, child):
    g, _ = build({f"b.{path}": base, f"k.{path}": child})  # cross-file, project-wide lookup
    assert ("run", "helper") in edges(g)


def test_super_call_and_cycle_and_diamond():
    g, _ = build(
        {
            "a.py": (
                "class Base:\n  def m(self): pass\n"
                "class Kid(Base):\n  def m(self):\n    super().m()\n"
            )
        }
    )
    assert ("m", "m") in edges(g) and len(g.edges) == 1
    cyc = "class A(B):\n  def f(self): self.nope()\nclass B(A):\n  def g(self): pass\n"
    assert build({"c.py": cyc})[0].edges == []  # cycle terminates
    dia = (
        "class Top:\n  def h(self): pass\nclass L(Top): pass\nclass R(Top): pass\n"
        "class D(L, R):\n  def run(self): self.h()\n"
    )
    assert edges(build({"d.py": dia})[0]) == {("run", "h")}


def test_build_graph_10k_fast():
    fns = [
        fn(f"f{i}", f"def f{i}(a):\n    return g{i % 50}(a)", calls=[f"g{i % 50}"])
        for i in range(10000)
    ]
    fns[0].source_text = "def f0(a):\n    os.system(a)"
    t = time.perf_counter()
    get_gnn().build_graph(fns)
    assert time.perf_counter() - t < 3.0  # ~0.5 s locally; slack for CI + coverage tracing


@pytest.mark.parametrize(
    "body",
    [
        "def f(self):\n    os.system(self.cmd)\n",
        "def f():\n    os.system(cmd)\n",
        "def f():\n    os.system(get_cmd())\n",
        "def f(cfg):\n    c = cfg['cmd']\n    os.system(c)\n",
        "def f():\n    for c in cmds:\n        os.system(c)\n",
    ],
)
def test_unknown_values_stay_tainted(body: str) -> None:
    """Recall first: attributes, unknown names, calls and loop values are never 'constant'."""
    assert taint.analyze("python", body, ["os_system"], {})["os_system"] == "tainted"


@pytest.mark.parametrize(
    "body",
    [
        'def f():\n    os.system("ls -l")\n',
        "def f():\n    os.system(CMD)\n",
        'def f():\n    base = "ls"\n    os.system(f"{base} -l")\n',
    ],
)
def test_provable_constants(body: str) -> None:
    assert taint.analyze("python", body, ["os_system"], {})["os_system"] == "constant"


@pytest.mark.parametrize(
    "src",
    [
        "function f(req) { exec(`ls ${req.query.d}`); }",
        "function f(req) { child_process.execSync(`rm ${req.params.x}`); }",
        "function f(req) { return eval(`${req.body}`); }",
        "function f(req) { return new Function(`return ${req.body}`); }",
    ],
)
def test_js_template_interpolation_is_tainted(src: str) -> None:
    from tests.unit.test_gnn_predict import fn as mk

    g = get_gnn().build_graph([mk("f", src, file="a.js", lang="javascript")])
    assert next(iter(g.nodes.values())).risk_score >= 0.8


@pytest.mark.parametrize(
    "src",
    [
        'def f(cur, name):\n    cur.execute("SELECT * FROM t WHERE n=\'" + name + "\'")\n',
        'def f(cur, name):\n    q = "SELECT * FROM t WHERE n=\'" + name + "\'"\n    cur.execute(q)\n',
        'def f(cur, uid):\n    q = f"SELECT * FROM t WHERE id={uid}"\n    cur.execute(q)\n',
    ],
)
def test_python_sql_built_by_concat_is_flagged(src: str) -> None:
    from tests.unit.test_gnn_predict import fn as mk

    g = get_gnn().build_graph([mk("f", src)])
    assert next(iter(g.nodes.values())).risk_score >= 0.7


def test_parameterized_sql_not_flagged() -> None:
    from tests.unit.test_gnn_predict import fn as mk

    src = 'def f(cur, name):\n    cur.execute("SELECT * FROM t WHERE n = ?", (name,))\n'
    g = get_gnn().build_graph([mk("f", src)])
    assert next(iter(g.nodes.values())).risk_score < 0.35
