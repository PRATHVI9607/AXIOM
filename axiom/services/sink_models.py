"""Declarative sink, source and sanitizer models per language and framework (data for taint.py)."""

from __future__ import annotations

import re
from collections.abc import Iterator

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
PY_ALIASED_MODULES = frozenset(
    {"requests", "httpx", "subprocess", "os", "pickle", "yaml", "torch", "joblib", "ssl"}
)


class Guarded:
    """Regex sink that also needs evidence elsewhere in the function, or lacks a guard."""

    def __init__(self, sink: str, need: str = "", forbid: str = "") -> None:
        self.sink = re.compile(sink)
        self.need = re.compile(need) if need else None
        self.forbid = re.compile(forbid) if forbid else None

    def _open(self, text: str) -> bool:
        # the sink first: it is rarer than its context, and most functions have neither
        return (
            bool(self.sink.search(text))
            and (self.need is None or bool(self.need.search(text)))
            and (self.forbid is None or not self.forbid.search(text))
        )

    def search(self, text: str) -> re.Match[str] | None:
        """First sink occurrence, or None when the function's context rules it out."""
        return self.sink.search(text) if self._open(text) else None

    def finditer(self, text: str) -> Iterator[re.Match[str]]:
        """Every sink occurrence, under the same context rule."""
        return self.sink.finditer(text) if self._open(text) else iter(())


_Req = tuple[tuple[bool, tuple[str, ...]], ...]
Matcher = re.Pattern[str] | Guarded
# (signal, severity, languages, matcher, needs string literals, prefilter)
ExtraRule = tuple[str, float, tuple[str, ...], Matcher, bool, _Req]


def _need(*lits: str, also: tuple[str, ...] = ()) -> _Req:
    """One of ``lits`` (and one of ``also``) must be in the text before the regex runs."""
    return ((False, lits), (False, also)) if also else ((False, lits),)


# String-prefix containment (`/srv/a-evil` starts with `/srv/a`): no separator appended.
_PY_PREFIX = Guarded(
    r"\b(?:str|os\.path\.(?:realpath|abspath|normpath))\s*\((?:[^()\n]|\([^()\n]*\))*\)"
    r"\s*\.startswith\s*\((?![^\n]*(?:\bsep\b|\+|[\"']/))"
    r"|\bos\.path\.commonprefix\s*\(",
    # a containment check guards an access or rejects: a lookup loop does neither
    need=r"\braise\b|\babort\s*\(|\bopen\s*\(|\bsend_file\b|\bFileResponse\b|\.exists\s*\("
    r"|\bunlink\b|\brmtree\b|\bmakedirs\b|\breturn\s+(?:None|False)\b",
)
_NO_SEP = r"(?![^;\n]*(?:\bsep\b|\+|[\"']/))"  # no separator appended to the prefix
# anything against a `..dir` / `..root`
_JS_PREFIX_DIR = Guarded(
    r"(?<![\w$.])(?![\w$]*(?i:url|pathname|route))[\w$]+\s*\.startsWith\s*\("
    r"(?=\s*[\w$]*(?:[Dd]ir|[Rr]oot|cwd)[\w$]*\s*\))" + _NO_SEP
)
# a path-named subject against a directory, in a function that touches the file system
_JS_PREFIX_PATH = Guarded(
    r"(?<![\w$.])(?![\w$]*(?i:url|pathname|route))[\w$]*(?i:file|path|dir|dest|dst|target)[\w$]*"
    r"\s*\.startsWith\s*\((?=[^;\n]*(?i:dir|root|base|path|folder|cwd))" + _NO_SEP,
    need=r"\bfs\b|\bfsp\b|\b(?:readFile|writeFile|createReadStream|createWriteStream|mkdirp?|"
    r"unlink|sendFile)\w*\s*\(|\b(?:path\.)?(?:join|resolve)\s*\(",
)
# Entry names out of archives and uploads, joined into a destination path.
_PY_SLIP = Guarded(
    r"\bos\.path\.join\s*\([^()\n]*\b(?:member\.name|member\.filename|\w+\.linkname|"
    r"(?:zip)?info\.filename|(?:file|upload|f)\.filename)\b",
    forbid=r"secure_filename|basename|is_relative_to|commonpath",
)
_JS_SLIP = Guarded(
    r"\b(?:path|pth)\.(?:join|resolve)\s*\([^\n]*?\b(?:[\w$]+\.(?:linkname|entryName|originalname)"
    r"|header\.name|entryName)\b",
    forbid=r"\.relative\s*\(|path\.basename|path\.sep",
)

EXTRA_RULES: tuple[ExtraRule, ...] = (
    (  # `session.get(url)` only where the function builds an HTTP client
        "ssrf",
        0.75,
        ("python",),
        Guarded(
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
        _PY_PREFIX,
        True,
        _need("startswith", "commonprefix", also=("str(", "os.path")),
    ),
    ("path_prefix_check", 0.70, _JS, _JS_PREFIX_DIR, True, _need("startsWith")),
    ("path_prefix_check", 0.70, _JS, _JS_PREFIX_PATH, True, _need("startsWith")),
    ("archive_slip", 0.75, ("python",), _PY_SLIP, False, _need("os.path.join", also=("name",))),
    (
        "archive_slip",
        0.75,
        _JS,
        _JS_SLIP,
        False,
        _need("linkname", "entryName", "originalname", "header.name"),
    ),
    (
        "tar_extractall",
        0.75,
        ("python",),
        Guarded(
            r"\.extractall\s*\((?![^)\n]*(?:filter|members)\s*=)",
            need=r"\btarfile\b|\btar\w*\.extractall",
        ),
        False,
        _need(".extractall"),
    ),
    (
        "unsafe_model_load",
        0.70,
        ("python",),
        re.compile(
            r"\btorch\.load\s*\((?![^\n]*weights_only\s*=\s*True)|\bjoblib\.load\s*\("
            r"|\bread_pickle\s*\(|\ballow_pickle\s*=\s*True\b"
        ),
        False,
        _need("torch.load", "joblib.load", "read_pickle", "allow_pickle"),
    ),
    (
        "expr_eval",
        0.75,
        ("python",),
        re.compile(r"(?<![\w.])(?:sympy\.)?(?:sympify|parse_expr)\s*\(\s*(?![\"'\d)])"),
        True,
        _need("sympify", "parse_expr"),
    ),
    (
        "expr_eval",
        0.75,
        _JS,
        Guarded(
            r"\bvm\.runIn\w*Context\s*\(|\bstaticEval\s*\(|\b_?evaluate\.apply\s*\(",
            need=r"\bvm\.|static-?[Ee]val|_evaluate",
        ),
        False,
        _need("vm.runIn", "staticEval", "evaluate.apply"),
    ),
    (  # lxml resolves entities unless told not to
        "xml_entities",
        0.60,
        ("python",),
        re.compile(r"\betree\.XMLParser\s*\((?![^)]*resolve_entities\s*=\s*False)"),
        False,
        _need("XMLParser"),
    ),
    (
        "tls_verify_off",
        0.55,
        ("python",),
        re.compile(
            r"\bssl\._create_unverified_context\b|\bCERT_NONE\b|\bcheck_hostname\s*=\s*False\b"
        ),
        False,
        _need("_create_unverified_context", "CERT_NONE", "check_hostname"),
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
