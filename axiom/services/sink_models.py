"""Declarative sink, source and sanitizer models per language and framework (data for taint.py)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

_JS = ("javascript", "typescript")

# ── request sources ─────────────────────────────────────
# JS/TS request objects: Express, Koa, Fastify (`request.raw`), Hono (`c.req`), Next.js.
JS_SOURCE = (
    r"\breq(?:uest)?\.(?:raw\.)?"
    r"(?:query|body|params|cookies|signedCookies|headers|files|url|originalUrl|nextUrl)\b"
    r"|\bctx\.(?:query|querystring|params|headers|cookies|url|href|request\.(?:body|query|files))\b"
    r"|\bc\.req\.(?:query|queries|param|header|json|text|parseBody|raw)\b"
    r"|\bsearchParams\.get\b"
)
# NestJS handler parameters: `(@Query('url') url: string, @Body() body)`
JS_PARAM_SOURCE = re.compile(
    r"@(?:Query|Body|Param|Headers|UploadedFiles?)\s*\((?:[^()]|\([^()]*\))*\)\s*"
    r"(?:(?:public|private|readonly)\s+)*([A-Za-z_$][\w$]*)"
)
# Browser input that may name a redirect target (`location.pathname` alone stays same-origin).
JS_DOM_REDIRECT_SOURCE = re.compile(
    r"\blocation\.(?:search|hash)\b|\bdocument\.referrer\b|\bwindow\.name\b"
    r"|\b(?:URLSearchParams|searchParams)\b"
)
# Python attribute chains on `self` holding request data: BaseHTTPRequestHandler, Tornado,
# Django class-based views, Zope.
PY_SELF_SOURCES = frozenset(
    {"self.path", "self.headers", "self.rfile", "self.get_argument", "self.get_arguments",
     "self.get_query_argument", "self.get_body_argument"}
    | {
        f"self.request.{a}"
        for a in (
            "GET", "POST", "COOKIES", "FILES", "get", "args", "form", "query", "uri", "body",
            "data", "query_params", "arguments", "query_arguments", "headers", "cookies", "json",
        )
    }
)  # fmt: skip

# ── request-flow sink calls (Python, matched on the last part of the callee) ──
PY_REDIRECTS = frozenset(
    {
        "redirect", "HttpResponseRedirect", "RedirectResponse",
        "HTTPFound", "HTTPMovedPermanently", "HTTPSeeOther", "HTTPTemporaryRedirect",
    }
)  # fmt: skip
PY_FILE_SENDERS = frozenset({"send_file", "FileResponse"})
PY_CONNECTIONS = frozenset({"HTTPConnection", "HTTPSConnection"})  # arg 0 is the host
# `client.get(url)` is an outbound request only when the function builds such a client
PY_CLIENT_CLASSES = ("ClientSession", "AsyncClient", "AsyncHTTPClient", "httpx.Client")
PY_CLIENT_NAMES = frozenset({"session", "client", "http_client"})
PY_CLIENT_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "request", "fetch"})

# `import requests as r` / `import subprocess as sp`: modules whose sink rules name them
PY_ALIASED_MODULES = frozenset({"requests", "httpx", "subprocess", "os", "pickle", "yaml"})


class Checked:
    """Regex sink whose matches must also pass ``ok(text, match)``."""

    def __init__(self, sink: str, ok: Callable[[str, re.Match[str]], bool]) -> None:
        self.sink = re.compile(sink)
        self.ok = ok

    def search(self, text: str) -> re.Match[str] | None:
        """First qualifying occurrence."""
        return next(self.finditer(text), None)

    def finditer(self, text: str) -> Iterator[re.Match[str]]:
        """Every qualifying occurrence."""
        return (m for m in self.sink.finditer(text) if self.ok(text, m))


_Req = tuple[tuple[bool, tuple[str, ...]], ...]
Matcher = re.Pattern[str] | Checked
# (signal, severity, languages, matcher, needs string literals, prefilter)
ExtraRule = tuple[str, float, tuple[str, ...], Matcher, bool, _Req]


def _need(*lits: str) -> _Req:
    """One of ``lits`` must be in the text before the regex runs."""
    return ((False, lits),)


# String-prefix containment (`/srv/a-evil` starts with `/srv/a`). A containment check guards an
# access or rejects: a lookup loop does neither. The verdict itself is AST-based (taint.py).
_PY_GUARDS = re.compile(
    r"\braise\b|\babort\s*\(|\bopen\s*\(|\bsend_file\b|\bFileResponse\b|\.exists\s*\("
    r"|\bunlink\b|\brmtree\b|\bmakedirs\b|\breturn\s+(?:None|False)\b"
)
_JS_PATHISH = re.compile(r"(?i)file|path|dir|dest|dst|target|full|real|abs|root")
_JS_DIRISH = re.compile(r"(?i)dir|root|cwd|base|folder|path|dest|target")
_JS_URLISH = re.compile(r"(?i)url|pathname|route|href")
_JS_PATH_BUILT = re.compile(r"\.path\b|\b(?:join|resolve|normalize|realpath\w*)\s*\(")
_JS_SEP_END = re.compile(r"(?:\bsep|[\\/][\"'`])\s*$")
_JS_FS = re.compile(
    r"\bfs\b|\bfsp\b|\b(?:readFile|writeFile|createReadStream|createWriteStream|mkdirp?|unlink|"
    r"sendFile)\w*\s*\(|\b(?:path\.)?(?:join|resolve)\s*\("
)
_JS_ARGS = r"((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)"  # to the matching `)`, two levels deep


def _js_bound(text: str, name: str) -> str:
    """Right-hand side of the only `name = ..` in ``text`` ("" when none or several)."""
    found = re.findall(rf"(?<![\w$.]){re.escape(name)}\s*=(?![=>])\s*([^;\n]*)", text)
    return found[0] if len(found) == 1 else ""


def _js_prefix_check(text: str, m: re.Match[str]) -> bool:
    """`subject.startsWith(dir)`: a path-named subject, a directory without a separator."""
    args = re.compile(_JS_ARGS).match(text, m.end())
    arg = args[1].strip() if args else ""
    if not arg or arg[0] in "\"'`" and "${" not in arg or "," in arg.split("(")[0]:
        return False  # literal prefix, or a position argument
    bound = _js_bound(text, arg) if re.fullmatch(r"[\w$]+", arg) else ""
    if "sep" in arg or "+" in arg or _JS_SEP_END.search(arg) or _JS_SEP_END.search(bound):
        return False
    subject = m[1].rsplit(".", 1)[-1]
    if _JS_URLISH.search(subject) or not _JS_DIRISH.search(arg):
        return False
    if not (_JS_PATHISH.search(subject) or _JS_PATH_BUILT.search(_js_bound(text, subject))):
        return False
    return bool(_JS_FS.search(text))


_JS_ENTRY = re.compile(
    r"\b[\w$]+\.(?:linkname|entryName|originalname)\b|\bheader\.name\b|\bentryName\b"
)
_JS_NAME_ONLY = re.compile(
    r"(?:\b[\w$]+\.)?\b(?:basename|extname|sanitize\w*)\s*\((?:[^()]|\([^()]*\))*\)"
)


# a call that reads or writes the path it is given (`fs.open`, `mkdirp`, `Utils.writeFileTo`)
_JS_IO = (
    r"\b(?:write|read|append|unlink|mkdir|makeDir|ensureDir|outputFile|createWriteStream|"
    r"createReadStream|send[Ff]ile|download|rename|copy|move|symlink|link|chmod|rmdir|rm|open|"
    r"extract)[\w$]*\s*\("
)


def _js_slip(text: str, m: re.Match[str]) -> bool:
    """An archive or upload entry name joined into a path that is read or written and never
    contained."""
    args = re.compile(_JS_ARGS).match(text, m.end())
    if not args or not _JS_ENTRY.search(_JS_NAME_ONLY.sub("0", args[1])):
        return False
    target = re.search(r"([\w$]+)\s*=\s*$", text[max(0, m.start() - 60) : m.start()])
    if not target:  # joined in place: inside a file system call
        before = text[max(0, m.start() - 120) : m.start()]
        return bool(re.search(_JS_IO + r"[^;\n]*$", before))
    name = re.escape(target[1])
    if not re.search(_JS_IO + rf"\s*[^;\n]{{0,120}}?(?<![\w$.]){name}\b", text):
        return False
    return not re.search(
        rf"\.relative\s*\([^;\n]*\b{name}\b|\b{name}\b\s*\.startsWith\s*\([^;\n]*(?:sep|\+)",
        text,
    )


def _js_vm(text: str, m: re.Match[str]) -> bool:
    return bool(re.search(r"\bvm\.|static-?[Ee]val|_evaluate", text))


EXTRA_RULES: tuple[ExtraRule, ...] = (
    (  # `session.get(url)` only where the function builds an HTTP client
        "ssrf",
        0.75,
        ("python",),
        re.compile(
            rf"\b(?:{'|'.join(sorted(PY_CLIENT_NAMES))})\."
            rf"(?:{'|'.join(sorted(PY_CLIENT_METHODS))})\s*\("
        ),
        False,
        _need(*PY_CLIENT_CLASSES),
    ),
    (
        "path_prefix_check",
        0.70,
        ("python",),
        Checked(r"\.startswith\s*\(|\bcommonprefix\s*\(", lambda t, m: bool(_PY_GUARDS.search(t))),
        False,
        # every group must match before the text is masked: the verdict needs a directory-named
        # prefix, the matcher needs a guard
        (
            *_need("startswith", "commonprefix"),
            (True, ("dir", "root", "base", "folder", "cwd")),
            *_need(
                "raise",
                "abort",
                "open",
                "send_file",
                "FileResponse",
                ".exists",
                "unlink",
                "rmtree",
                "makedirs",
                "return None",
                "return False",
            ),
        ),
    ),
    (
        "path_prefix_check",
        0.70,
        _JS,
        Checked(r"(?<![\w$.])([\w$.]+)\s*\.startsWith\s*\(", _js_prefix_check),
        True,
        _need("startsWith"),
    ),
    (
        "archive_slip",
        0.75,
        _JS,
        Checked(r"\b(?:path|pth)\.(?:join|resolve)\s*\(", _js_slip),
        True,
        _need("linkname", "entryName", "originalname", "header.name"),
    ),
    (
        "expr_eval",
        0.75,
        ("python",),
        re.compile(r"\b(?:sympify|parse_expr)\s*\("),
        False,
        _need("sympify", "parse_expr"),
    ),
    (
        "expr_eval",
        0.75,
        _JS,
        Checked(r"\bvm\.runIn\w*Context\s*\(|\bstaticEval\s*\(|\b_?evaluate\.apply\s*\(", _js_vm),
        False,
        _need("vm.runIn", "staticEval", "evaluate.apply"),
    ),
    (
        "tls_verify_off",
        0.55,
        _JS,
        re.compile(
            r"\brejectUnauthorized\s*:\s*(?:false\b|!1)"
            r"|\bNODE_TLS_REJECT_UNAUTHORIZED[\"'\]]*\s*=\s*[\"']?0"
        ),
        True,
        _need("rejectUnauthorized", "NODE_TLS_REJECT_UNAUTHORIZED"),
    ),
    (  # Vue/React render objects: `domProps: { innerHTML: this.label }`
        "js_inner_html",
        0.60,
        _JS,
        re.compile(
            r"\binnerHTML\s*:\s*(?!(?:string|any)\b)(?:this\.|props\.|[A-Za-z_$][\w$]*\s*(?:[.|,}\n]|$))"
        ),
        False,
        _need("innerHTML"),
    ),
    (  # `const execAsync = promisify(exec)` is module level: the conventional name marks it
        "js_child_process",
        0.80,
        _JS,
        re.compile(r"(?<![\w$.])(?:execAsync|execPromise|execP)\s*\(\s*[^)\s]"),
        False,
        _need("execAsync", "execPromise", "execP"),
    ),
    (
        "js_child_process",
        0.80,
        _JS,
        re.compile(
            r"\b(?:spawn|spawnSync|execFile|execFileSync|execa)\s*\(\s*[^)\s](?=[^;]{0,300}?\bshell\s*:\s*true)"
        ),
        False,
        _need("shell"),
    ),
)


def unalias(text: str, imports: dict[str, str]) -> str:
    """``text`` with module aliases (`import requests as r`) written as the module name, so the
    sink rules see them."""
    for local, target in imports.items():
        if local != target and target in PY_ALIASED_MODULES and local in text:
            text = re.sub(rf"(?<![\w.]){re.escape(local)}(?=\.)", target, text)
    return text
