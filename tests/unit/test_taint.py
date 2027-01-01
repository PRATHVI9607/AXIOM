"""Intra-function taint scoring and base-class call resolution."""

import sys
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
        "a.py": ["B", "m.C"],  # Python keeps the module: it decides which C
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


@pytest.mark.skipif(
    sys.gettrace() is not None, reason="would time the coverage tracer; run without --cov"
)
def test_build_graph_10k_fast():
    fns = [
        fn(f"f{i}", f"def f{i}(a):\n    return g{i % 50}(a)", calls=[f"g{i % 50}"])
        for i in range(10000)
    ]
    fns[0].source_text = "def f0(a):\n    os.system(a)"
    t = time.process_time()
    get_gnn().build_graph(fns)
    assert time.process_time() - t < 3.0  # CPU time: about 1 s, whatever else runs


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


def sigs(src, lang="python"):
    return set(node(src, lang).features["signals"])


@pytest.mark.parametrize(
    ("src", "sig", "hit"),
    [
        ("def f():\n    return redirect(request.args['next'])", "open_redirect", True),
        ("def f():\n    return redirect('/home')", "open_redirect", False),
        ("def f(p):\n    return redirect(p)", "open_redirect", False),  # plain param: not a request
        ("def f():\n    u = request.args['u']\n    return requests.get(u)", "ssrf", True),
        ("def f(url):\n    return requests.get(url)", "ssrf", False),
        ("def f():\n    return send_file(request.args['f'])", "file_inclusion", True),
        (
            "def f():\n    return send_from_directory('d', request.args['f'])",
            "file_inclusion",
            False,  # werkzeug safe_join
        ),
        (
            "def f():\n    return send_from_directory(request.args['d'], 'ok.txt')",
            "file_inclusion",
            True,  # a user-chosen directory
        ),
        ("def f():\n    return open(secure_filename(request.args['f']))", "file_inclusion", False),
        (
            "def f():\n    return open(os.path.join(BASE, request.args['f']))",
            "file_inclusion",
            True,
        ),
        (
            "def f():\n    t = '<p>' + request.args['x']\n    return render_template_string(t)",
            "ssti",
            True,
        ),
        ("def f():\n    return render_template_string('<p>hi</p>')", "ssti", False),
        ("def f():\n    return f\"<b>{request.args['q']}</b>\"", "xss", True),
        ("def f():\n    return f\"<b>{escape(request.args['q'])}</b>\"", "xss", False),
        ("def f():\n    return '<b>static</b>'", "xss", False),
        (
            "def csrf_input(request):\n    return format_html('<input value=\"{}\">', get_token(request))",
            "xss",
            False,
        ),  # format_html escapes its arguments
        (
            "def csrf_input(request):\n    if not request:\n        return ''\n"
            "    return django.utils.html.format_html('<i v=\"{}\">', request.GET['q'])",
            "xss",
            False,
        ),  # dotted spelling after an early return
        ("def f():\n    return '<b>%s</b>' % conditional_escape(request.GET['q'])", "xss", False),
        ("def f():\n    return Markup('<b>{}</b>').format(request.args['q'])", "xss", False),
        ("def f():\n    return Markup('<b>%s</b>') % request.args['q']", "xss", False),
        ("def f():\n    return '<b>' + bleach.clean(request.args['q'])", "xss", False),
        ("def f():\n    return ''.join(['<p>', request.args['q'], '</p>'])", "xss", True),
        (
            "def f():\n    p = utils.clean(request.args['p'])\n    return open(p)",
            "file_inclusion",
            True,
        ),  # an HTML escaper / generic `clean` is not a path sanitizer
        ("def f():\n    return f'<p>{request.method}</p>'", "xss", False),
        ("def f():\n    return f'<p>{request.user.username}</p>'", "xss", True),  # user-chosen
        ("def f():\n    return f'<p>{request.user.id}</p>'", "xss", False),
        ("def f():\n    return redirect(reverse(request.args['next']))", "open_redirect", True),
        ("def f():\n    return requests.get(reverse(request.args['u']))", "ssrf", True),
        (
            "def sanitize_input(s):\n    return s.strip()\n\n"
            "def f():\n    return requests.get(sanitize_input(request.args['u']))",
            "ssrf",
            True,
        ),  # a name is not a sanitizer
        (
            "def f():\n    return send_from_directory('.', request.args['f'])",
            "file_inclusion",
            True,
        ),
        (
            "def f():\n    return send_from_directory(app.root_path, request.args['f'])",
            "file_inclusion",
            True,
        ),
        (
            "def f():\n    q = f\"SELECT * FROM u WHERE n='{request.form['n']}'\"\n"
            "    return c.execute(q)",
            "sql_concat",
            True,
        ),  # inner quotes of the other kind inside an f-string
        ("def f():\n    return ImageMath.eval(request.form['e'])", "eval_call", True),
        (
            "def f():\n    p = make_parser()\n    p.setFeature(feature_external_ges, True)\n"
            "    return parseString(request.data, parser=p)",
            "xxe",
            True,
        ),
        (
            "def f():\n    return redirect(url_for('index', next=request.args['n']))",
            "open_redirect",
            False,
        ),
        ("def f():\n    return redirect(request.referrer or '/')", "open_redirect", True),
        ("def f(request):\n    return render(request, 'a.html', {'x': '<b>'})", "xss", False),
        ("@app.route('/u/<int:uid>')\ndef f(uid):\n    return f'<b>{uid}</b>'", "xss", False),
        ("@app.route('/u/<name>')\ndef f(name):\n    return f'<b>{name}</b>'", "xss", True),
        ("def f():\n    return '<b>%s</b>' % request.args['q']", "xss", True),
        ("def f():\n    return '<b>{}</b>'.format(request.args['q'])", "xss", True),
        ("def f():\n    return Markup(f'<b>{request.args[\"q\"]}</b>')", "xss", True),
        ("def f():\n    r.headers['X'] = request.args['v']", "header_injection", True),
        ("def f():\n    r.headers['X'] = 'v'", "header_injection", False),
        (
            "def f():\n    p = etree.XMLParser(resolve_entities=True)\n    return etree.fromstring(x, p)",
            "xxe",
            True,
        ),
        (
            "def f():\n    p = etree.XMLParser(resolve_entities=False)\n    return etree.fromstring(request.data, p)",
            "xxe",
            False,
        ),
        ("@app.route('/x/<n>')\ndef f(n):\n    return redirect(n)", "open_redirect", True),
    ],
)
def test_request_sinks_python(src, sig, hit):
    assert (sig in sigs(src)) is hit


@pytest.mark.parametrize(
    ("src", "sig", "hit"),
    [
        ("function f(req, res) { res.redirect(req.query.url) }", "open_redirect", True),
        ("function f(req, res) { res.redirect('/login') }", "open_redirect", False),
        ("function f(req, res) { const u = req.body.u; fetch(u) }", "ssrf", True),
        ("function f(u) { fetch(u) }", "ssrf", False),
        (
            "function f(req, res) { const { n } = req.query; res.sendFile(n) }",
            "file_inclusion",
            True,
        ),
        (
            "function f(req, res) { res.sendFile(path.join(__dirname, 'a.html')) }",
            "file_inclusion",
            False,
        ),
        ("function f(req, res) { res.send('<h1>' + req.query.q + '</h1>') }", "xss", True),
        ("function f(req, res) { res.send('<h1>hi</h1>') }", "xss", False),
        ("function f(req, res) { res.send(req.query.q) }", "xss", False),  # no markup: not flagged
        (
            "function f(req, res) { res.send('<b>' + escapeHtml(req.query.q) + '</b>') }",
            "xss",
            False,
        ),
        (
            'function f(req, res) { res.send(`<a href="?q=${encodeURIComponent(req.query.q)}">`) }',
            "xss",
            False,
        ),
        (
            "function f(req, res) { res.send(`<p>${parseInt(req.params.id, 10)}</p>`) }",
            "xss",
            False,
        ),
        (
            "function f(req, res) { res.send('<p>' + req.body.name.length + '</p>') }",
            "xss",
            True,
        ),  # `.length` of request JSON is attacker text: {"name": {"length": "<script>"}}
        ("function f(req, res) { res.setHeader('X', req.query.v) }", "header_injection", True),
        ("function f(req, res) { db.users.find(req.body) }", "nosql_injection", True),
        (
            "function f(req, res) { db.User.find({where: {id: req.body.id}}) }",
            "nosql_injection",
            False,
        ),
        (
            "function f(req) { return items.find(i => i.id === req.params.id) }",
            "nosql_injection",
            False,
        ),
        (
            "function f(t) { return {$where: `this.stocks > '${t}'`} }",
            "nosql_injection",
            True,
        ),  # $where runs JS: interpolation is injection even without req in sight
        ("function f(b) { return libxmljs.parseXml(b, {noent: true}) }", "xxe", True),
        ("function f(b) { return libxmljs.parseXml(b) }", "xxe", False),
        (
            "function f(req, res) { res.send('ok'); res.send('<b>' + req.query.q) }",
            "xss",
            True,
        ),  # a later call site still counts
    ],
)
def test_request_sinks_js(src, sig, hit):
    assert (sig in sigs(src, "javascript")) is hit


def test_request_sink_severity_and_sql_quote():
    assert node("def f():\n    return redirect(request.args['n'])").risk_score < 0.7
    sql = 'function f(req) { return db.q("SELECT * FROM t WHERE n LIKE \'%" + req.body.name + "%\'") }'
    assert "sql_concat" in sigs(sql, "javascript")
    assert "sql_concat" in sigs(
        "function f(n) { return db.q(`SELECT * FROM t WHERE n='${n}'`) }", "javascript"
    )


def test_unparsable_python_request_sink_is_tainted() -> None:
    from axiom.services import taint

    assert taint.analyze("python", "def f(:\n  !!", ["command_injection"], {}) == {
        "command_injection": "tainted"
    }


def test_route_decorator_taints_params() -> None:
    from axiom.services import taint

    src = "def view(p):\n    return open(p)\n"
    assert taint._python_taint(src, ["file_inclusion"], []) == {"file_inclusion": "safe"}
    got = taint._python_taint(src, ["file_inclusion"], ["@bp.get('/x')"])
    assert got == {"file_inclusion": "tainted"}


def test_assign_regex_not_quadratic() -> None:
    import time

    from axiom.services import taint

    t = time.perf_counter()
    taint._js_tainted("a" * 200_000)
    assert time.perf_counter() - t < 0.5


def test_fstring_fields_are_code_on_every_python() -> None:
    """3.11 tokenizes f-strings as one STRING; fields must still be scanned as code."""
    from axiom.services.gnn_service import mask_source

    code, _ = mask_source(
        "def f(x):\n    return f\"v={eval(x)!r:>5} {{lit}} {d['k']}\"\n", "python"
    )
    assert "eval(x)" in code and "lit" not in code and "'k'" not in code and "d[' ']" in code


def test_wrapper_helpers_pass_params_into_sinks():
    from axiom.services.taint import wrapper_calls, wrapper_sinks

    fetch = wrapper_sinks("def fetch(u, t=5):\n    return urlopen(u, timeout=t)\n", ["ssrf"])
    assert fetch == {"fetch": (["u", "t"], {"ssrf": {"u"}})}
    assert wrapper_sinks("A, F = 1, lambda u: requests.get(u)\n", ["ssrf"])["F"][1] == {
        "ssrf": {"u"}
    }
    assert wrapper_sinks("lambda u: urlopen(u)", ["ssrf"], "FETCH")["FETCH"][1] == {"ssrf": {"u"}}
    assert wrapper_sinks("def ping():\n    return urlopen('http://x')\n", ["ssrf"]) == {}
    call = "def view():\n    return fetch({})\n".format
    assert wrapper_calls(call("request.args['u']"), [], fetch) == {"ssrf"}
    assert wrapper_calls(call("u=request.args['u']"), [], fetch) == {"ssrf"}
    assert wrapper_calls(call("'http://x'"), [], fetch) == set()
    assert wrapper_calls(call("'http://x', request.args['t']"), [], fetch) == set()  # timeout only
    kw = "def view():\n    d = {}\n    return fetch(**d)\n".format
    assert wrapper_calls(kw("{'u': request.args['u']}"), [], fetch) == {"ssrf"}
    assert wrapper_calls(kw("{'t': request.args['t'], 'u': 'http://x'}"), [], fetch) == set()
    assert wrapper_calls(kw("{'u': 'http://x', 'request': request}"), [], fetch) == set()
    assert wrapper_calls(call("**{'u': request.args['u']}"), [], fetch) == {"ssrf"}
    assert wrapper_calls(call("**request.args"), [], fetch) == {"ssrf"}  # unknown keys
    guarded = (
        "def safe_redirect(url):\n"
        "    if not url_has_allowed_host_and_scheme(url, ALLOWED):\n        url = '/'\n"
        "    return redirect(url)\n"
    )
    assert wrapper_sinks(guarded, ["open_redirect"]) == {}  # the helper validates its input


def test_helper_sink_reaches_the_request_handler():
    """Regression (DSVW): FETCH = lambda u: urlopen(u); a handler calls FETCH(request data)."""
    src = (
        "import urllib.request\n"
        "FETCH = lambda url: urllib.request.urlopen(url)\n\n"
        "def view():\n    return FETCH(request.args['u']).read()\n\n"
        "def safe():\n    return FETCH('https://example.com').read()\n"
    )
    import tempfile
    from pathlib import Path

    from axiom.services.ast_service import get_parser
    from axiom.services.gnn_service import get_gnn

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "app.py"
        f.write_text(src)
        g = get_gnn().build_graph(get_parser().parse_file(str(f)))
    sig = {n.label: n.features["signals"] for n in g.nodes.values()}
    assert "ssrf" in sig["view"] and "ssrf" not in sig["safe"] and "ssrf" not in sig["FETCH"]


def test_jwt_token_in_header_is_not_injection():
    """Regression (Vulnerable-Flask-App login): a JWT is base64url, it cannot carry CR/LF."""
    src = (
        "def login():\n    u = request.json['username']\n"
        "    tok = jwt.encode({'user': u}, KEY)\n    resp.headers['Authorization'] = tok\n"
    )
    assert "header_injection" not in sigs(src)
    assert "header_injection" in sigs(src.replace("jwt.encode({'user': u}, KEY)", "u"))


# Real code: PyGoat introduction/static/js/lab_manager.js `stopLab` (clears a list) ...
_CLEAR_LIST = """async function stopLab(labName) {
  const labList = document.getElementById('manage-lab-list');
  const listData = await (await fetch('/challenge/list-labs/')).json();
  if (listData.status === 'success' && listData.labs.length > 0) {
    renderManageLabList(listData.labs, labList);
  } else {
    labList.innerHTML = '';
    modalStopAllBtn.style.display = 'none';
  }
}"""
# ... and its twins: dependency_attack_lab/templates/lab.html and a9_uckv_lab/templates/lab1.html
_ONE_LINE_DATA = """function logActivity(message, type) {
  const activityItem = document.createElement('div');
  activityItem.innerHTML = `<span class="activity-time">[${timestamp}]</span> ${message}`;
}"""
_MULTI_LINE_DATA = """function show(data) {
  const versionDiv = document.getElementById('versionInfo');
  versionDiv.innerHTML = `
      <div class="alert alert-info">
          <strong>PyYAML Version:</strong> ${data.pyyaml}<br>
      </div>
  `;
}"""
# paella-core CaptionsCanvas.ts (CVE pre-fix): clears with a literal, then appends caption data
_APPEND_DATA = """function timeChanged(cue) {
  this._captionsContainer.innerHTML = "";
  cue && cue.captions.forEach(c => {
      this._captionsContainer.innerHTML += c;
      this._captionsContainer.innerHTML += '<br/>';
  });
}"""


@pytest.mark.parametrize(
    ("src", "hit"),
    [
        (_APPEND_DATA, True),
        # a unicode escape spells the sink without its name
        (_CLEAR_LIST.replace("= '';", "= '';\n    labList.inner\\u0048TML = listData.html;"), True),
        (_CLEAR_LIST.replace("= '';", "= '';\n    labList.\\u{69}nnerHTML = listData.html;"), True),
        (_CLEAR_LIST.replace("= '';", "= '\\u2713';"), False),  # inside a literal it is just text
        # review twins: logical assignment and every other route to the same sink
        *(
            (_CLEAR_LIST.replace("= '';", f"= '';\n    {write}"), True)
            for write in (
                "labList.innerHTML ||= listData.html;",
                "labList.innerHTML ??= listData.html;",
                "labList.innerHTML &&= listData.html;",
                "labList['innerHTML'] = listData.html;",
                "Object.assign(labList, {innerHTML: listData.html});",
                "labList.setHTMLUnsafe(listData.html);",
                "$(labList).html(listData.html);",
                "frame.srcdoc = listData.html;",
                "labList.append(range.createContextualFragment(listData.html));",
            )
        ),
        (_APPEND_DATA.replace("+= c;", "+= '<hr>';"), False),
        (_CLEAR_LIST, False),
        # "clear, then append": jQuery and DOMParser parse the string as HTML
        *(
            (_CLEAR_LIST.replace("= '';", f"= '';\n    {write}"), True)
            for write in (
                "$(labList).append(listData.html);",
                "$list.prepend(listData.html);",
                "$list.after(listData.html);",
                "$list.before(listData.html);",
                "$list.replaceWith(listData.html);",
                "$list.wrapAll(listData.html);",
                "$(listData.html).appendTo(labList);",
                "jQuery(listData.html).appendTo(labList);",
                "new DOMParser().parseFromString(listData.html, 'text/html');",
                "Document.parseHTMLUnsafe(listData.html);",
                "document['write'](listData.html);",
            )
        ),
        (_CLEAR_LIST.replace("= '';", "= '';\n    $('#list').append('<li></li>');"), False),
        (_ONE_LINE_DATA, True),
        (_MULTI_LINE_DATA, True),
        (_CLEAR_LIST.replace("= '';", "= '<b>' +\n      listData.message;"), True),
        (_CLEAR_LIST.replace("= '';", "= ''\n      + listData.message;"), True),
        (_CLEAR_LIST.replace("= '';", "= listData.html;"), True),
        # one literal write does not clear a function that also writes data
        (_CLEAR_LIST.replace("= '';", "= '';\n    labList.innerHTML = listData.html;"), True),
        (_CLEAR_LIST.replace("labList.innerHTML = '';", "document.write('<hr>');"), False),
        (_CLEAR_LIST.replace("labList.innerHTML = '';", "document.write(listData.x);"), True),
    ],
)
def test_constant_html_writes_are_not_a_sink(src: str, hit: bool) -> None:
    assert ("js_inner_html" in sigs(src, "javascript")) is hit


# Real code: PyGoat challenge/views.py, a lock file named from a filtered username
_LOCK_VIEWS = """import os, tempfile

def _sanitize_username(username: str) -> str:
    return "".join(ch for ch in username if ch.isalnum() or ch in "-_")

def _user_lab_lock(username: str):
    path = os.path.join(tempfile.gettempdir(), f"pygoat-lab-{_sanitize_username(username)}.lock")
    with open(path, "w") as fh:
        yield

def start_lab(request, lab_image_name):
    username = request.user.username
    with _user_lab_lock(username):
        pass
"""


@pytest.mark.parametrize(
    ("src", "hit"),
    [
        (_LOCK_VIEWS, True),  # a sound filter too: by choice, see eval/PRECISION.md
        (_LOCK_VIEWS.replace('ch in "-_"', 'ch in "-_./"'), True),  # lets `../` through
        (_LOCK_VIEWS.replace("if ch.isalnum() or ch in", "if ch.isprintable() or ch in"), True),
        (_LOCK_VIEWS.replace("{_sanitize_username(username)}", "{username}"), True),
        # the name is bound a second time, anywhere in the file
        *(
            (_LOCK_VIEWS + "\n" + rebind + "\n", True)
            for rebind in (
                "_sanitize_username = lambda s: s",
                "_sanitize_username = str",
                "from util import _sanitize_username",
                "import util as _sanitize_username",
                "from util import *",
                "def patch():\n    global _sanitize_username\n    _sanitize_username = str",
                "for _sanitize_username in HOOKS:\n    pass",
                "with hooks() as _sanitize_username:\n    pass",
                "if DEBUG:\n    _sanitize_username = str",
                # dynamic rebinds never spell the name as a binding
                "globals()['_sanitize_username'] = lambda s: s",
                "vars()['_sanitize_username'] = str",
                "exec('_sanitize_username = str')",
                "eval(CONFIG)",
                "setattr(sys.modules[__name__], '_sanitize_username', str)",
                "sys.modules[__name__]._sanitize_username = str",
                "this = importlib.import_module(__name__)\nsetattr(this, HOOK, str)",
                "from sys import modules",
                "import builtins",
                "this.__dict__[HOOK] = str",
                # the filter escapes: anything but its def and a direct call
                "_sanitize_username.__code__ = (lambda s: s).__code__",
                "locals()['_sanitize_username'] = str",
                "sys._getframe().f_globals['_sanitize_username'] = str",
                "importlib.import_module(__name__).__setattr__('_sanitize_username', str)",
                "other = _sanitize_username",
                "patch(_sanitize_username)",
                "HOOK = '_sanitize_username'",
                "locals()[HOOK] = str",
                "sys._getframe().f_locals[HOOK] = str",
                "getattr(importlib.import_module(__name__), '__dict__')[HOOK] = str",
                "s = setattr\ns(mod, HOOK, str)",
                "apply(getattr)",
                "f.__globals__[HOOK] = str",
                "sys._getframe().f_globals[HOOK] = str",
            )
        ),
        # the name is redefined, or only a nested function is the filter
        (_LOCK_VIEWS + "\ndef _sanitize_username(username):\n    return username\n", True),
        (
            _LOCK_VIEWS.replace(
                "def _sanitize_username(username: str) -> str:\n",
                "def _sanitize_username(username):\n    return username\n\n"
                "def _other():\n    def _sanitize_username(username):\n    ",
            ),
            True,
        ),
    ],
)
def test_rebound_or_weak_filters_never_hide_a_finding(src: str, hit: bool) -> None:
    graph, fns = build(
        {"challenge/views.py": src.replace("request.user.username", "request.GET['u']")}
    )
    start = next(f for f in fns if f.function_name == "start_lab")
    assert ("file_inclusion" in graph.nodes[start.id].features["signals"]) is hit


# PyGoat's lock helper again, with the filtered value changed on its way to `open`
_USE = "{_sanitize_username(username)}"
_PATH = f'os.path.join(tempfile.gettempdir(), f"pygoat-lab-{_USE}.lock")'


@pytest.mark.parametrize(
    ("path", "hit"),
    [
        ("_sanitize_username(username).replace('-', '/')", True),
        ("os.path.join('/tmp', _sanitize_username(username).replace('-', '/'))", True),
        (f"{_PATH}.replace('-', '/')", True),
        ("base64.urlsafe_b64decode(_sanitize_username(username))", True),
        ("bytes.fromhex(_sanitize_username(username))", True),
        ("_sanitize_username(username)[::-1]", True),
    ],
)
def test_transformed_filtered_values_never_hide_a_finding(path: str, hit: bool) -> None:
    assert _PATH in _LOCK_VIEWS
    src = _LOCK_VIEWS.replace(_PATH, path).replace("request.user.username", "request.GET['u']")
    graph, fns = build({"challenge/views.py": src})
    start = next(f for f in fns if f.function_name == "start_lab")
    assert ("file_inclusion" in graph.nodes[start.id].features["signals"]) is hit


def test_old_snapshot_with_char_filter_key_loads() -> None:
    old = {"id": "i", "file_path": "a.py", "language": "python", "function_name": "f"}
    assert ParsedFunction.from_dict({**old, "char_filter": True}).function_name == "f"
