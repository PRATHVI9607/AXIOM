"""Sink and source models against snippets from real CVE pre-fix code, each with a clean twin."""

from __future__ import annotations

import pytest

from axiom.services.ast_service import get_parser
from axiom.services.gnn_service import get_gnn

# (id, file, vulnerable code, signal, clean twin)
CASES = [
    (  # avaiga/taipy
        "py-prefix",
        "a.py",
        "def get(base, name):\n    file = (base / name).resolve()\n"
        "    if str(file).startswith(str(base)) and file.exists():\n        return file\n",
        "path_prefix_check",
        "def get(base, name):\n    file = (base / name).resolve()\n"
        '    if str(file).startswith(str(base) + "/") and file.exists():\n        return file\n',
    ),
    (  # vltpkg/vltpkg
        "js-prefix-dir",
        "a.ts",
        "const checkFs = (h, tarDir) => {\n  const p = h.path\n"
        "  if (!p.startsWith(tarDir)) return false\n  return true\n}\n",
        "path_prefix_check",
        "const checkFs = (h, tarDir) => {\n  const p = h.path\n"
        "  if (!p.startsWith(tarDir + path.sep)) return false\n  return true\n}\n",
    ),
    (  # angular/angular-cli
        "js-prefix-path",
        "a.ts",
        "async function render(publicPath, pathname) {\n"
        "  const pagePath = join(publicPath, pathname, 'index.html');\n"
        "  if (!pagePath.startsWith(normalize(publicPath))) return;\n"
        "  return fs.promises.readFile(pagePath, 'utf-8');\n}\n",
        "path_prefix_check",
        "function route(req, basePath) {\n  return req.pathname.startsWith(basePath);\n}\n",
    ),
    (  # mafintosh/tar-fs
        "js-slip",
        "a.js",
        "function onlink(header, cwd) {\n  const dst = path.join(cwd, header.linkname)\n"
        "  return xfs.createReadStream(dst)\n}\n",
        "archive_slip",
        "function onlink(header, cwd) {\n  const dst = path.join(cwd, path.basename(header.linkname))\n"
        "  return xfs.createReadStream(dst)\n}\n",
    ),
    (
        "py-slip",
        "a.py",
        "def save(f, root):\n    f.save(os.path.join(root, f.filename))\n",
        "archive_slip",
        "def save(f, root):\n    f.save(os.path.join(root, secure_filename(f.filename)))\n",
    ),
    (
        "sympify",
        "a.py",
        "def solve(expr):\n    return sympify(expr).evalf()\n",
        "expr_eval",
        "def solve(expr):\n    return ast.literal_eval(expr)\n",
    ),
    (
        "lxml-parser",
        "a.py",
        "def load_svg_file(path):\n    parser = etree.XMLParser(remove_comments=True)\n"
        "    return etree.parse(path, parser)\n",
        "xxe",
        "def load_svg_file(path):\n    parser = etree.XMLParser(resolve_entities=False)\n"
        "    return etree.parse(path, parser)\n",
    ),
    (  # sass/node-sass
        "js-tls",
        "a.js",
        "module.exports = function() {\n  return { rejectUnauthorized: false, timeout: 60000 };\n}\n",
        "tls_verify_off",
        "module.exports = function() {\n  return { rejectUnauthorized: true, timeout: 60000 };\n}\n",
    ),
    (
        "py-tls",
        "a.py",
        "def ctx():\n    return ssl._create_unverified_context()\n",
        "tls_verify_off",
        "def ctx():\n    return ssl.create_default_context()\n",
    ),
    (  # bootstrap-vue
        "vue-inner-html",
        "a.js",
        "function render(h, props) {\n  return h('h4', { domProps: { innerHTML: props.title } })\n}\n",
        "js_inner_html",
        "function render(h) {\n  return h('h4', { domProps: { innerHTML: '&nbsp;' } })\n}\n",
    ),
    (  # lifion/lifion-verify-deps
        "exec-async",
        "a.js",
        "async function versions(name) {\n"
        "  const { stdout } = await execAsync(`npm view ${name} versions --json`);\n}\n",
        "js_child_process",
        "async function versions() {\n  await execFileAsync('npm', ['view']);\n}\n",
    ),
    (  # gitroomhq/postiz-app
        "nest-ssrf",
        "a.ts",
        "class W {\n  async send(@Body() body: any, @Query('url') url: string) {\n"
        "    await fetch(url, { method: 'POST' });\n  }\n}\n",
        "ssrf",
        "class W {\n  async send(@Body() body: any) {\n"
        "    await fetch('https://api.example.com', { body });\n  }\n}\n",
    ),
    (  # davidjurgens/potato: aliased import
        "aliased-requests",
        "a.py",
        "import requests as req_lib\n\n@app.route('/p/<path:url>')\ndef proxy(url):\n"
        "    return req_lib.get(url).text\n",
        "ssrf",
        "import requests as req_lib\n\n@app.route('/p')\ndef proxy():\n"
        "    return req_lib.get('https://example.com').text\n",
    ),
    (  # graphite-project/graphite-web
        "http-connection",
        "a.py",
        "def send_email(request):\n    host = request.GET['url']\n"
        "    conn = HTTPConnection(host)\n    conn.request('GET', '/')\n",
        "ssrf",
        "def send_email(request):\n    conn = HTTPConnection('localhost')\n",
    ),
    (  # fastify/fastify-static
        "fastify-redirect",
        "a.js",
        "function send(request, reply) {\n  reply.redirect(301, fix(request.raw.url))\n}\n",
        "open_redirect",
        "function send(request, reply) {\n  reply.redirect(301, '/login')\n}\n",
    ),
    (  # mozilla/pollbot
        "aiohttp-redirect",
        "a.py",
        "async def handle_404(request):\n    raise web.HTTPFound(request.path[:-1])\n",
        "open_redirect",
        "async def handle_404(request):\n    raise web.HTTPFound('/')\n",
    ),
    (
        "dom-redirect",
        "a.js",
        "function go() {\n  const to = new URLSearchParams(location.search).get('next');\n"
        "  window.location.href = to;\n}\n",
        "open_redirect",
        "function go() {\n  window.location.href = location.pathname + '?x=1';\n}\n",
    ),
    (  # uppy: a multi-line object literal keeps the taint of its members
        "multiline-object",
        "a.js",
        "function get(req) {\n  const opts = {\n    uri: req.body.url,\n  }\n  request(opts)\n}\n",
        "ssrf",
        "function get(req) {\n  const opts = {\n    uri: 'https://example.com',\n  }\n  request(opts)\n}\n",
    ),
    (  # djblets gravatar template tag
        "templatetag-xss",
        "a.py",
        "@register.simple_tag\ndef gravatar(user, size):\n"
        "    return '<img alt=\"%s\"/>' % user.get_full_name()\n",
        "xss",
        "@register.simple_tag\ndef gravatar(user, size):\n"
        "    return '<img alt=\"%s\"/>' % escape(user.get_full_name())\n",
    ),
]


def _signals(path: str, code: str) -> dict[str, list[str]]:
    functions = get_parser().parse_file(path, code)
    graph = get_gnn().build_graph(functions)
    return {f.function_name: graph.nodes[f.id].features["signals"] for f in functions}


@pytest.mark.parametrize("path,bad,signal,good", [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_sink_model_fires_on_the_vulnerable_form_only(
    path: str, bad: str, signal: str, good: str
) -> None:
    assert any(signal in s for s in _signals(path, bad).values())
    assert not any(signal in s for s in _signals(path, good).values())


def test_js_request_data_reaches_a_sink_through_two_callees() -> None:
    code = (
        "const grab = async (target) => {\n  return fetch(target)\n}\n"
        "function relay(u) {\n  return grab(u)\n}\n"
        "function handler(req, res) {\n  return relay(req.body.url)\n}\n"
        "function fixed() {\n  return relay('https://example.com')\n}\n"
    )
    found = _signals("a.js", code)
    assert "ssrf" in found["handler"]
    assert "ssrf" not in found["grab"]
    assert "ssrf" not in found["relay"]
    assert "ssrf" not in found["fixed"]


def test_python_request_data_reaches_a_method_sink() -> None:
    code = (  # jupyter_server login handler
        "class Login:\n"
        "    def _redirect_safe(self, url):\n        self.redirect(url)\n"
        "    def get(self):\n        self._redirect_safe(self.get_argument('next'))\n"
        "    def post(self):\n        self._redirect_safe('/tree')\n"
    )
    found = _signals("a.py", code)
    assert "open_redirect" in found["get"]
    assert "open_redirect" not in found["post"]


def test_client_session_get_is_a_request_only_where_a_client_is_built() -> None:
    built = (
        "@app.route('/p')\nasync def proxy():\n    async with aiohttp.ClientSession() as session:\n"
        "        return await session.get(request.args['u'])\n"
    )
    cookie = "@app.route('/p')\ndef view():\n    return session.get(request.args['key'])\n"
    assert "ssrf" in _signals("a.py", built)["proxy"]
    assert "ssrf" not in _signals("a.py", cookie)["view"]


def _fires(code: str, signal: str, path: str = "a.py") -> bool:
    return any(signal in s for s in _signals(path, code).values())


@pytest.mark.parametrize(
    "path,code,signal",
    [
        (  # literal prefix
            "a.py",
            "def f(file):\n    if str(file).startswith('http:'):\n        raise ValueError\n",
            "path_prefix_check",
        ),
        (  # subject is not a path
            "a.py",
            "def f(name, prefix):\n    if str(name).startswith(prefix):\n        raise ValueError\n",
            "path_prefix_check",
        ),
        (
            "a.py",
            "def f(path, base):\n    root = base + os.sep\n"
            "    if not path.startswith(root):\n        raise ValueError\n",
            "path_prefix_check",
        ),
        (
            "a.js",
            "function f(filePath, dir) {\n  const root = dir + path.sep\n"
            "  return filePath.startsWith(root)\n}\n",
            "path_prefix_check",
        ),
        (
            "a.py",
            "def f(member, dest):\n    out = os.path.realpath(os.path.join(dest, member.name))\n"
            "    if os.path.commonpath([out, dest]) != dest:\n        raise ValueError\n",
            "archive_slip",
        ),
        (
            "a.js",
            "function f(file, dir) {\n  return path.join(dir, uuid() + path.extname(file.originalname))\n}\n",
            "archive_slip",
        ),
        ("a.py", "def f(s):\n    return my.sympify(s)\n", "expr_eval"),
        (
            "a.py",
            "import xml.etree.ElementTree as etree\ndef f(s):\n"
            "    return etree.fromstring(s, etree.XMLParser())\n",
            "xxe",
        ),
        (
            "a.py",
            "from lxml import etree\ndef f():\n    return etree.parse('c.xml', etree.XMLParser())\n",
            "xxe",
        ),
        (
            "a.py",
            "from lxml import etree\ndef f(s):\n    return etree.fromstring(\n"
            "        s, etree.XMLParser(\n            resolve_entities=False,\n        )\n    )\n",
            "xxe",
        ),
    ],
)
def test_parsed_arguments_decide_not_the_line(path: str, code: str, signal: str) -> None:
    assert not _fires(code, signal, path)


def test_aliased_sympy_import_and_constant_expression() -> None:
    code = "from sympy import sympify\nEXPR = 'x+1'\ndef f():\n    return sympify(EXPR)\n"
    functions = get_parser().parse_file("a.py", code)
    graph = get_gnn().build_graph(functions)
    assert graph.nodes[functions[0].id].risk_score < 0.5


def test_lxml_default_parser_is_reported_one_band_down() -> None:
    head = "from lxml import etree\ndef f(path):\n    p = etree.XMLParser(%s)\n"
    scores = []
    for kwargs in ("recover=True", "resolve_entities=True"):
        code = head % kwargs + "    return etree.parse(path, p)\n"
        functions = get_parser().parse_file("a.py", code)
        graph = get_gnn().build_graph(functions)
        node = graph.nodes[functions[0].id]
        scores.append(node.features["risk_breakdown"].get("xxe", 0.0))
    assert 0.5 <= scores[0] < 0.7


@pytest.mark.parametrize(
    "code,signal",
    [
        (  # django static finders: a URL prefix, not a directory
            "def f(path, prefix):\n    if not path.startswith(prefix):\n        return None\n",
            "path_prefix_check",
        ),
        (  # pip: a console-script entry point, not an archive member
            "def f(entry, d):\n    return os.path.join(d, entry.name)\n",
            "archive_slip",
        ),
        (  # pip: resolving a link inside the archive
            "def f(tarinfo):\n"
            "    return os.path.join(os.path.dirname(tarinfo.name), tarinfo.linkname)\n",
            "archive_slip",
        ),
        (  # pip: containment through a helper
            "def f(member, d):\n    path = os.path.join(d, member.name)\n"
            "    if not is_within_directory(d, path):\n        raise ValueError\n",
            "archive_slip",
        ),
    ],
)
def test_shapes_from_clean_repositories_stay_quiet(code: str, signal: str) -> None:
    assert not _fires(code, signal)
