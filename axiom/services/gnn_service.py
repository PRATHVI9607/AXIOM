"""GNN intent-graph engine (PRD §7.4).

Builds a call graph of functions with accurate call resolution and scores per-node
risk from token-level signals, structure and one-hop neighbourhood aggregation using
the bundled numpy MLP (heuristic fallback when weights are absent or mismatched).
All passes are O(V+E) and vectorised with numpy.
"""

from __future__ import annotations

import io
import itertools
import logging
import re
import tokenize
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from axiom.core.config import get_settings
from axiom.services.ast_service import ParsedFunction
from axiom.services.credentials import SECRET_MATCHER, SecretMatcher
from axiom.services.scope_scan import Scope, scan_scope
from axiom.services.taint import (
    CONSTANT_FACTOR,
    SINKS,
    Helper,
    analyze,
    wrapper_calls,
    wrapper_helper,
    wrapper_sinks,
)

logger = logging.getLogger(__name__)

MAX_AMBIGUOUS = 5

_ALL = ("python", "javascript", "typescript", "go", "c", "cpp", "rust", "java")
_JS = ("javascript", "typescript")
# real SQL shape, so English messages ("Update failed: %s") are not SQL
# The shape stays inside one string literal; a keyword that ends the literal counts only when the
# concatenation after it (`+` or an adjacent literal) supplies the rest ("UPDATE " + t + " SET").
_SQL = (
    r"""(?:select\b(?:[^"'`;]{0,2000}?\bfrom\b"""
    r"""|(?=[^"'`;]{0,2000}["'`]\s*(?:\+|[fFrRbBuU]{0,2}["'`])[^;]{0,300}?\bfrom\b))"""
    r"""|update\b(?:\s+[^\s"'`]+)?\s+set\b"""
    r"""|update\b(?=\s*["'`]\s*(?:\+|[fFrRbBuU]{0,2}["'`])[^;]{0,300}?\bset\b)"""
    r"""|insert\s+(?:or\s+\w+\s+)?into\b|delete\s+from\b)"""
)

# name -> (severity, languages, regex). Matched on comment/string-masked code, except the
# _STRING_SIGNALS which inherently involve literals (run on comment-stripped text, code-anchored).
# Severities are calibrated per-signal probabilities; combined as 1 - prod(1 - sev).
_STRING_SIGNALS = frozenset(
    {"sql_format", "sql_concat", "hardcoded_secret", "path_traversal", "weak_hash_js", "xss",
     "shell_c"}
)  # fmt: skip
_SIGNAL_DEFS: list[tuple[str, float, tuple[str, ...], str]] = [
    # Severity bands (CWE-style): critical 0.85, high 0.75-0.80, medium 0.5-0.6, low 0.3-0.4.
    # The default gate (0.7) fails on high and critical findings only.
    (
        "eval_call",
        0.85,
        ("python", *_JS),
        r"(?<![\w.])eval\s*\(|\bmathjs\.eval\s*\(|\bImageMath\.(?:unsafe_)?eval\s*\(",
    ),
    ("js_deserialize", 0.80, _JS, r"\.unserialize\s*\("),
    ("exec_call", 0.85, ("python",), r"(?<![\w.])exec\s*\("),
    ("os_system", 0.85, ("python",), r"\bos\.(?:system|popen)\s*\("),
    (
        "shell_true",
        0.85,
        ("python",),
        r"\bsubprocess\.(?:run|call|Popen|check_output|check_call)\s*\((?s:.){0,300}?shell\s*=\s*True",
    ),
    (  # ["sh", "-c", cmd]: a shell parses cmd exactly as with shell=True
        "shell_c",
        0.85,
        ("python",),
        r"""\b(?:subprocess\.\w+|os\.(?:exec|spawn)\w*)\s*\((?s:.){0,80}?["'](?:/(?:usr/)?bin/)?(?:ba|z|da|k)?sh["']\s*,\s*["']-c["']""",
    ),
    # Jinja source written to a file with values pasted in: stored SSTI once it is rendered.
    ("template_write", 0.85, ("python",), r"\.write(?:_text)?\s*\("),
    ("pickle_load", 0.80, ("python",), r"\b(?:pickle|cPickle|marshal|dill)\.loads?\s*\("),
    (
        "yaml_unsafe_load",
        0.80,
        ("python",),
        r"\byaml\.load\s*\((?!.*Loader\s*=\s*(?:yaml\.)?(?:Safe|CSafe)Loader)",
    ),
    (
        "sql_format",
        0.85,
        ("python",),
        # (?P=q) closes on the SAME quote, so "... n='" + name + "'" is still matched.
        rf"""(?i)\.execute(?:many)?\s*\(\s*(?:f["']\s*{_SQL}|(?P<q>["'])\s*{_SQL}(?:(?!(?P=q)).)*(?P=q)\s*(?:%|\+|\.format\s*\())"""
        # Django raw-SQL fragments built by formatting: .extra(where=[".." % x]), RawSQL(f"..")
        r"""|(?:\.extra\s*\([^)]{0,300}?\b(?:where|select|tables|order_by)\s*=\s*[\[(]?|\bRawSQL\s*\()"""
        r"""\s*(?:f["']|(?P<q2>["'])(?:(?!(?P=q2)).){0,300}(?P=q2)\s*(?:%|\+|\.format\s*\())""",
    ),
    (
        # SQL assembled outside execute() (q = "SELECT ..." + x; cur.execute(q)).
        "sql_concat",
        0.80,
        ("python",),
        rf"""(?i)(?:\bf(?P<fq>["'])\s*{_SQL}(?:(?!(?P=fq))[^\n])*\{{|(?P<q>["'])\s*{_SQL}(?:(?!(?P=q)).)*(?P=q)\s*(?:\+|%\s*[\w(]|\.format\s*\())""",
    ),
    (
        "sql_concat",
        0.80,
        (*_JS, "go", "java", "rust", "cpp", "c"),
        # same-quote backreference: "... LIKE '%" + x still matches despite the inner quote
        rf"""(?i)(?P<q>["'`])\s*{_SQL}(?s:(?!(?P=q)).)*?(?:(?P=q)\s*\+|%[sdv]|\$\{{|\{{\}})""",
    ),
    ("weak_hash", 0.30, ("python",), r"\bhashlib\.(?:md5|sha1)\s*\("),
    (
        "weak_hash_js",
        0.30,
        (*_JS, "java", "go", "rust", "cpp", "c"),
        r"""(?i)(?:createHash\s*\(\s*["'](?:md5|sha1)|getInstance\s*\(\s*["'](?:md5|sha-?1)|\b(?:md5|sha1)\.(?:New|Sum)\b)""",
    ),
    (
        "hardcoded_secret",
        0.75,
        _ALL,
        r"""(?i)\b(?:\w+_)?(?:password|passwd|secret|api_?key|token)\s*(?::|=|:=)\s*[r]?["'][^"'\s]{6,}["']""",
    ),
    (
        "path_traversal",
        0.75,
        _ALL,
        r"""\b(?:open|join|readFile\w*|ReadFile|Open|Path|File)\s*\([^)\n]{0,300}["'][^"'\n]{0,300}\.\./""",
    ),
    # Request-flow sinks (CWE-22/918/601/1336/79/611/113/943): kept only when the argument
    # derives from a request source (taint.REQUEST_SINKS); otherwise the signal is dropped.
    (
        "file_inclusion",
        0.75,
        ("python",),
        r"(?<![\w.])open\s*\(|\b(?:send_file|send_from_directory)\s*\(",
    ),
    (
        "file_inclusion",
        0.75,
        _JS,
        r"\bfs(?:\.promises)?\.(?:readFile\w*|createReadStream|readdir\w*)\s*\(|\bres\.(?:sendFile|sendfile|download)\s*\(",
    ),
    (
        "ssrf",
        0.75,
        ("python",),
        r"\b(?:requests|httpx)\.(?:get|post|put|delete|patch|head|options|request)\s*\(|(?<![\w.])urlopen\s*\(|\burllib\.request\.urlopen\s*\(",
    ),
    (
        "ssrf",
        0.75,
        _JS,
        r"(?<![\w$.])(?:fetch|axios|needle|got|request|superagent)\s*\(|(?<![\w$.])(?:axios|needle|got|request|superagent)\.(?:get|post|put|delete|patch|head|request)\s*\(|\bhttps?\.(?:get|request)\s*\(",
    ),
    (
        "open_redirect",
        0.60,
        ("python",),
        r"\b(?:redirect|HttpResponseRedirect)\s*\(|\.send_header\s*\(",
    ),
    ("open_redirect", 0.60, _JS, r"\b(?:res|ctx|reply)\.redirect\s*\("),
    (
        "ssti",
        0.85,
        ("python",),
        r"\brender_template_string\s*\(|\.format\s*\(|(?<![\w.])(?:jinja2\.)?Template\s*\(|\.from_string\s*\(",
    ),
    (
        "xss",
        0.75,
        ("python",),
        r"(?:\breturn|\+=|\bMarkup\s*\(|\bwrite\s*\()(?s:.){0,300}?<[A-Za-z/!]",
    ),
    ("xss", 0.75, _JS, r"\b(?:res|reply)\.(?:send|write|end)\s*\(|\bctx\.body\s*=(?!=)"),
    (
        "xxe",
        0.75,
        ("python",),
        r"\bXMLParser\s*\(|\b(?:etree|lxml\.etree|minidom)\.\w+\s*\(|\bfeature_external_ges\b",
    ),
    ("xxe", 0.75, _JS, r"\bparseXml\w*\s*\("),
    (
        "header_injection",
        0.50,
        ("python",),
        r"\.headers\s*\[[^\]\n]*\]\s*=(?!=)|\.(?:send_header|add_header)\s*\(|\.headers\.(?:add|set)\s*\(",
    ),
    ("header_injection", 0.50, _JS, r"\bres\.(?:setHeader|header|set|append)\s*\("),
    (
        "nosql_injection",
        0.75,
        _JS,
        r"\.(?:find|findOne|findOneAndUpdate|findOneAndDelete|updateOne|updateMany|deleteOne|deleteMany|countDocuments)\s*\(|\$where\b",
    ),
    ("tls_verify_off", 0.55, ("python",), r"\bverify\s*=\s*False\b"),
    ("js_dynamic_code", 0.85, _JS, r"\bnew\s+Function\s*\("),
    ("js_child_process", 0.80, _JS, r"\b(?:child_process\.)?(?:exec|execSync)\s*\(\s*[^)\s]"),
    (
        "js_inner_html",
        0.60,
        _JS,
        r"\.(?:innerHTML|outerHTML)\s*=(?!=)|\bdocument\.write\s*\(|\bdangerouslySetInnerHTML\b",
    ),
    (  # browser data (location, referrer, window.name) written as HTML: DOM XSS
        "dom_xss",
        0.75,
        _JS,
        r"\.(?:innerHTML|outerHTML)\s*=(?!=)|\b(?:document\.write(?:ln)?|insertAdjacentHTML)\s*\(",
    ),
    ("go_exec_command", 0.50, ("go",), r"\bexec\.Command\s*\("),
    ("c_unsafe_string", 0.75, ("cpp", "c"), r"(?<![\w.])(?:strcpy|strcat|sprintf|gets)\s*\("),
    ("c_system", 0.85, ("cpp", "c"), r"(?<![\w.:])system\s*\("),
    (
        "java_exec",
        0.80,
        ("java",),
        r"\bRuntime\.getRuntime\s*\(\)\s*\.exec\b|\bnew\s+ProcessBuilder\b",
    ),
    ("java_deserialize", 0.80, ("java",), r"\bnew\s+ObjectInputStream\b"),
    ("rust_unsafe", 0.30, ("rust",), r"\bunsafe\s*\{"),
    ("rust_command", 0.40, ("rust",), r"\bCommand::new\s*\("),
]
# Cheap necessary conditions per rule, keyed (name, first language): every group needs one of its
# literals in the text (ci groups are matched against the lower-cased text). A rule whose
# conditions fail cannot match, so its regex is skipped; a missing key means "no prefilter".
_REQ: dict[tuple[str, str], tuple[tuple[bool, tuple[str, ...]], ...]] = {
    ("eval_call", "python"): ((False, ("eval",)),),
    ("js_deserialize", "javascript"): ((False, ("unserialize",)),),
    ("exec_call", "python"): ((False, ("exec",)),),
    ("os_system", "python"): ((False, ("os.system", "os.popen")),),
    ("shell_true", "python"): ((False, ("subprocess.",)), (False, ("shell",))),
    ("pickle_load", "python"): ((False, (".load",)),),
    ("yaml_unsafe_load", "python"): ((False, ("yaml.load",)),),
    ("sql_format", "python"): ((True, (".execute", ".extra", "rawsql")),),
    ("shell_c", "python"): ((False, ("-c",)), (False, ("subprocess.", "os.exec", "os.spawn"))),
    ("template_write", "python"): ((False, (".write",)), (False, ("{%",))),
    ("sql_concat", "python"): ((True, ("select", "insert", "update", "delete")),),
    ("sql_concat", "javascript"): ((True, ("select", "insert", "update", "delete")),),
    ("weak_hash", "python"): ((False, ("hashlib.",)),),
    ("weak_hash_js", "javascript"): ((True, ("createhash", "getinstance", "md5.", "sha1.")),),
    ("hardcoded_secret", "python"): (
        (True, ("password", "passwd", "pwd", "secret", "apikey", "api_key", "token",
                "private_key", "privatekey", "credential")),
    ),  # fmt: skip
    ("path_traversal", "python"): ((False, ("../",)),),
    ("file_inclusion", "python"): ((False, ("open", "send_file", "send_from_directory")),),
    ("file_inclusion", "javascript"): (
        (False, ("readFile", "createReadStream", "readdir", "sendFile", "sendfile", "download")),
    ),
    ("ssrf", "python"): ((False, ("requests.", "httpx.", "urlopen")),),
    ("ssrf", "javascript"): (
        (False, ("fetch", "axios", "needle", "got", "request", "superagent", "http")),
    ),
    ("open_redirect", "python"): ((False, ("redirect", "HttpResponseRedirect", ".send_header")),),
    ("open_redirect", "javascript"): ((False, ("res.redirect", "ctx.redirect", "reply.redirect")),),
    ("ssti", "python"): (
        (False, ("render_template_string", ".format", "Template", "from_string")),
    ),
    ("xss", "python"): ((False, ("return", "+=", "Markup", "write")), (False, ("<",))),
    ("xss", "javascript"): (
        (False, ("res.send", "res.write", "res.end", "reply.send", "reply.write", "ctx.body")),
    ),
    ("xxe", "python"): ((False, ("XMLParser", "etree.", "minidom.", "feature_external_ges")),),
    ("xxe", "javascript"): ((False, ("parseXml",)),),
    ("header_injection", "python"): ((False, (".headers", ".send_header", ".add_header")),),
    ("header_injection", "javascript"): ((False, ("res.set", "res.header", "res.append")),),
    ("nosql_injection", "javascript"): (
        (False, (".find", ".updateOne", ".updateMany", ".deleteOne", ".deleteMany",
                 ".countDocuments", "$where")),
    ),  # fmt: skip
    ("tls_verify_off", "python"): ((False, ("verify",)),),
    ("js_dynamic_code", "javascript"): ((False, ("Function",)),),
    ("js_child_process", "javascript"): ((False, ("exec",)),),
    ("js_inner_html", "javascript"): (
        (False, ("innerHTML", "outerHTML", "document.write", "dangerouslySetInnerHTML")),
    ),
    ("dom_xss", "javascript"): (
        (False, ("innerHTML", "outerHTML", "document.write", "insertAdjacentHTML")),
        (False, ("location", "document.URL", "documentURI", "referrer", "baseURI", "window.name")),
    ),
    ("go_exec_command", "go"): ((False, ("exec.Command",)),),
    ("c_unsafe_string", "cpp"): ((False, ("strcpy", "strcat", "sprintf", "gets")),),
    ("c_system", "cpp"): ((False, ("system",)),),
    ("java_exec", "java"): ((False, ("Runtime", "ProcessBuilder")),),
    ("java_deserialize", "java"): ((False, ("ObjectInputStream",)),),
    ("rust_unsafe", "rust"): ((False, ("unsafe",)),),
    ("rust_command", "rust"): ((False, ("Command::new",)),),
}
_Req = tuple[tuple[bool, tuple[str, ...]], ...]
_Rule = tuple[str, float, "re.Pattern[str] | SecretMatcher", bool, _Req]
_SIGNALS: dict[str, list[_Rule]] = {lang: [] for lang in _ALL}
_SEV: dict[str, float] = {}
for _name, _w, _langs, _rx in _SIGNAL_DEFS:
    # Credential names alone aren't enough: the value must look like a real secret.
    _pat: re.Pattern[str] | SecretMatcher = (
        SECRET_MATCHER if _name == "hardcoded_secret" else re.compile(_rx)
    )
    _public = _name.removesuffix("_js")
    _req = _REQ.get((_name, _langs[0]), ())
    for _lang in _langs:
        _SIGNALS[_lang].append((_public, _w, _pat, _name in _STRING_SIGNALS, _req))
    _SEV[_public] = _w


def _passes(req: tuple[tuple[bool, tuple[str, ...]], ...], text: str, low: str) -> bool:
    """True when every literal group of ``req`` has a member in ``text`` (or ``low`` for ci)."""
    for ci, lits in req:
        hay = low if ci else text
        for lit in lits:
            if lit in hay:
                break
        else:
            return False
    return True


_PY_RX = re.compile(
    r"""(?P<c>\#[^\n]*)|(?P<s>[rRbBuUfF]{0,2}(?:\"\"\".*?\"\"\"|\'\'\'.*?\'\'\'|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'))""",
    re.S,
)
_TOKENIZE_ONLY = re.compile(r"""\\\"\"\"|\\\'\'\'|[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]""")
_QUOTE_RX = re.compile(r"""[A-Za-z]*(\"\"\"|\'\'\'|["'`])""")


def _fstring_literal_spans(s: str, lo: int, hi: int) -> list[tuple[int, int]]:
    """Spans of ``s[lo:hi]`` (an f-string body) to blank, matching the 3.12 tokenizer.

    Literal text, ``{{``/``}}`` escapes, format specs (``{x:>10}``) and the contents of
    string literals nested inside fields are blanked; field expressions stay as code.
    """
    out: list[tuple[int, int]] = []
    i, lit = lo, lo
    while i < hi:
        c = s[i]
        if c in "{}" and i + 1 < hi and s[i + 1] == c:  # escaped brace: literal
            i += 2
            continue
        if c != "{":
            i += 1
            continue
        out.append((lit, i))  # literal text before the field
        i += 1
        depth, nest = 1, 0  # brace depth, ()/[] nesting inside the field
        while i < hi and depth:
            c = s[i]
            if c in "\"'":  # nested string: blank its contents, keep the quotes
                j = s.find(c, i + 1, hi)
                j = hi if j < 0 else j
                out.append((i + 1, j))
                i = j + 1
                continue
            if c in "([":
                nest += 1
            elif c in ")]":
                nest -= 1
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == ":" and depth == 1 and nest == 0:  # format spec until the closing brace
                j = i + 1
                while j < hi and s[j] != "}":
                    j += 1
                out.append((i + 1, j))
                i = j
                continue
            i += 1
        lit = i
    out.append((lit, hi))
    return [(a, b) for a, b in out if b > a]


def _blank(t: str) -> str:
    """Replace every non-newline char with a space."""
    if "\n" not in t:
        return " " * len(t)
    return "\n".join([" " * len(x) for x in t.split("\n")])


class _NeedTokenize(Exception):
    """The regex masker cannot reproduce tokenize's result for this text."""


def _mask_rx(text: str, strict: bool = False) -> tuple[str, str]:
    """Regex masker -> (code, nocomment): code has comments and string contents blanked.

    ``strict`` raises `_NeedTokenize` on an f-string with replacement fields, whose `{expr}`
    parts tokenize keeps as code.
    """
    code: list[str] = []
    nocom: list[str] = []
    pos = 0
    for m in _PY_RX.finditer(text):
        start = m.start()
        gap = text[pos:start]
        code.append(gap)
        nocom.append(gap)
        piece = m.group(0)
        if piece[0] == "#":
            blank = _blank(piece)
            code.append(blank)
            nocom.append(blank)
        else:
            q = _QUOTE_RX.match(piece)
            ql = len(q.group(1)) if q else 1
            head = q.end() if q else 1
            if strict and ("{" in piece or "}" in piece) and "f" in piece[: head - ql].lower():
                raise _NeedTokenize
            code.append(
                piece[:head] + _blank(piece[head : len(piece) - ql]) + piece[len(piece) - ql :]
            )
            nocom.append(piece)
        pos = m.end()
    tail = text[pos:]
    code.append(tail)
    nocom.append(tail)
    return "".join(code), "".join(nocom)


_REGEX_PREV = frozenset("(,=:[!&|?{};+-*%<>~^")


def _mask_c(text: str, language: str) -> tuple[str, str]:
    """Scanner masker for C-like languages -> (code, nocomment).

    Template-literal `${...}` bodies stay code (nesting handled by recursion); regex literals and
    anything unterminated are left unmasked: under-masking only risks false positives.
    """
    n = len(text)
    code, nocom = list(text), list(text)
    js = language in ("javascript", "typescript")
    quote_max = n if js else 12  # C/Rust/Go char literals and lifetimes are short

    def blank(buf: list[str], a: int, b: int) -> None:
        for k in range(a, b):
            if buf[k] != "\n":
                buf[k] = " "

    def template(i: int) -> int:
        """Mask a JS template literal starting at the backtick at i; return index after it."""
        j, seg = i + 1, i + 1
        while j < n:
            ch = text[j]
            if ch == "\\":
                j += 2
            elif ch == "`":
                blank(code, seg, j)
                return j + 1
            elif ch == "$" and text.startswith("{", j + 1):
                blank(code, seg, j)
                j = scan(j + 2, True) + 1
                seg = j
            else:
                j += 1
        return i + 1  # unterminated: leave as code

    def scan(i: int, in_expr: bool) -> int:
        depth, prev = 0, ""
        while i < n:
            c = text[i]
            nxt = text[i + 1] if i + 1 < n else ""
            if c == "/" and nxt == "/":
                e = text.find("\n", i)
                e = n if e < 0 else e
                blank(code, i, e)
                blank(nocom, i, e)
                i = e
                continue
            if c == "/" and nxt == "*":
                e = text.find("*/", i + 2)
                if e >= 0:
                    blank(code, i, e + 2)
                    blank(nocom, i, e + 2)
                    i = e + 2
                    continue
            elif c in "\"'":
                j = i + 1
                while j < n and text[j] != c and text[j] != "\n" and j - i <= quote_max:
                    j += 2 if text[j] == "\\" else 1
                if j < n and text[j] == c:
                    blank(code, i + 1, j)
                    i, prev = j + 1, c
                    continue
            elif c == "`":
                if js:
                    i, prev = template(i), "`"
                    continue
                if language == "go":  # raw string: no escapes, no nesting
                    e = text.find("`", i + 1)
                    if e >= 0:
                        blank(code, i + 1, e)
                        i, prev = e + 1, "`"
                        continue
            elif c == "/" and js and (not prev or prev in _REGEX_PREV):
                j, cls = i + 1, False
                while j < n and text[j] != "\n":
                    ch = text[j]
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == "[":
                        cls = True
                    elif ch == "]":
                        cls = False
                    elif ch == "/" and not cls:
                        break
                    j += 1
                if j < n and text[j] == "/":
                    i, prev = j + 1, "/"  # regex literal: keep as code
                    continue
            if in_expr:
                if c == "{":
                    depth += 1
                elif c == "}":
                    if depth == 0:
                        return i
                    depth -= 1
            if not c.isspace():
                prev = c
            i += 1
        return i

    scan(0, False)
    return "".join(code), "".join(nocom)


def _mask_py(text: str) -> tuple[str, str]:
    """Python masker via stdlib tokenize; falls back to the regex masker on tokenize errors."""
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (
        tokenize.TokenError,
        IndentationError,
        SyntaxError,
        ValueError,
    ):  # incl. UnicodeDecodeError
        return _mask_rx(text)
    starts = [0]
    for ln in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(ln))
    code, nocom = list(text), list(text)
    fmid = getattr(tokenize, "FSTRING_MIDDLE", -1)

    def blank(buf: list[str], a: int, b: int) -> None:
        for k in range(a, min(b, len(buf))):
            if buf[k] != "\n":
                buf[k] = " "

    for t in toks:
        if t.type not in (tokenize.COMMENT, tokenize.STRING, fmid):
            continue
        a, b = starts[t.start[0] - 1] + t.start[1], starts[t.end[0] - 1] + t.end[1]
        if t.type == tokenize.COMMENT:
            blank(code, a, b)
            blank(nocom, a, b)
        elif t.type == tokenize.STRING:
            q = _QUOTE_RX.match(t.string)
            lo, hi = a + (q.end() if q else 1), b - (len(q.group(1)) if q else 1)
            if "f" in t.string[: q.start(1) if q else 0].lower():
                # Python < 3.12 tokenizes f-strings as one STRING: keep `{...}` fields as code
                # (3.12+ emits FSTRING_MIDDLE, which is blanked piecewise below).
                for x, y in _fstring_literal_spans(t.string, lo - a, hi - a):
                    blank(code, a + x, a + y)
            else:
                blank(code, lo, hi)
        else:
            blank(code, a, b)
    return "".join(code), "".join(nocom)


def mask_source(text: str, language: str) -> tuple[str, str]:
    """Return same-length (code, nocomment) texts.

    `code` blanks comments and string contents; `nocomment` blanks only comments. Quotes are
    kept so call syntax stays intact.
    """
    if not any(c in text for c in "#\"'/`"):
        return text, text
    if language != "python":
        return _mask_c(text, language)
    # The regex masker equals the tokenize one except for f-strings with {expr} fields (those
    # parts stay code), `\"""` escapes inside triple quotes, and line breaks tokenize and
    # splitlines disagree on.
    if _TOKENIZE_ONLY.search(text):
        return _mask_py(text)
    try:
        return _mask_rx(text, strict=True)
    except _NeedTokenize:
        return _mask_py(text)


def _link_lang(language: str) -> str:
    """Language key for call resolution."""
    return "cpp" if language == "c" else language


_BRANCH_RE = re.compile(r"\b(?:if|elif|for|while|case|catch|except|match)\b|&&|\|\||\band\b|\bor\b")
# The leading lookahead lets the engine skip to candidate characters (2.5x faster than without).
_BRANCH_RE = re.compile(
    r"(?=[iefwcm&|ao])(?:\b(?:if|elif|for|while|case|catch|except|match|and|or)\b|&&|\|\|)"
)
_COMMON_METHODS = frozenset(
    {
        m
        for t in (list, str, dict, set, frozenset, bytes, bytearray, int, float, tuple, object)
        for m in dir(t)
        if not m.startswith("_")
    }
    | set(
        [
            "get",
            "set",
            "add",
            "update",
            "items",
            "keys",
            "values",
            "append",
            "extend",
            "pop",
            "remove",
            "clear",
            "copy",
            "join",
            "split",
            "strip",
            "format",
            "read",
            "write",
            "close",
            "open",
            "run",
            "start",
            "stop",
            "send",
            "resolve",
            "exists",
            "load",
            "dump",
            "dumps",
            "loads",
            "parse",
            "encode",
            "decode",
            "lower",
            "upper",
            "replace",
            "find",
            "sort",
            "filter",
            "map",
            "then",
            "catch",
            "push",
            "slice",
            "forEach",
            "toString",
            "equals",
            "hashCode",
            "len",
            "size",
            "String",
            "Error",
            "apply",
            "call",
            "bind",
            "next",
            "emit",
            "on",
            "info",
            "debug",
            "warning",
            "error",
            "exception",
            "log",
            "commit",
            "execute",
            "fetchall",
            "fetchone",
            "query",
            "delete",
            "insert",
            "save",
            "flush",
            "wait",
            "cancel",
            "result",
            "done",
            "list",
            "dict",
            "str",
            "int",
            "concat",
            "every",
            "some",
            "reduce",
            "reduceRight",
            "reverse",
            "shift",
            "unshift",
            "splice",
            "includes",
            "indexOf",
            "lastIndexOf",
            "flat",
            "flatMap",
            "fill",
            "findIndex",
            "findLast",
            "entries",
            "from",
            "of",
            "isArray",
            "at",
            "charAt",
            "charCodeAt",
            "codePointAt",
            "endsWith",
            "startsWith",
            "match",
            "matchAll",
            "padEnd",
            "padStart",
            "repeat",
            "search",
            "substring",
            "substr",
            "trim",
            "trimStart",
            "trimEnd",
            "toLowerCase",
            "toUpperCase",
            "localeCompare",
            "normalize",
            "assign",
            "freeze",
            "hasOwnProperty",
            "fromEntries",
            "getOwnPropertyNames",
            "create",
            "defineProperty",
            "is",
            "has",
            "valueOf",
            "toJSON",
            "stringify",
            "all",
            "allSettled",
            "race",
            "reject",
            "finally",
            "length",
            "compare",
            "contains",
            "containsKey",
            "put",
            "putAll",
            "isEmpty",
            "stream",
            "collect",
            "getKey",
            "getValue",
            "entrySet",
            "keySet",
            "iterator",
            "hasNext",
            "addAll",
            "subList",
            "toArray",
            "getClass",
            "notify",
            "notifyAll",
            "compareTo",
            "getOrDefault",
            "computeIfAbsent",
            "putIfAbsent",
        ]
    )
)
# What follows `var` in `var = Name(` / `var := Name(` / `var = new Name(`.
_CTOR_RE = re.compile(r"\s*:?=\s*(?:new\s+)?([A-Z]\w*)\s*\(")


def _after_word(source: str, name: str, tail: re.Pattern[str]) -> re.Match[str] | None:
    """First match of `tail` right after a whole-word occurrence of `name`."""
    at = source.find(name)
    while at >= 0:
        end = at + len(name)
        before = source[at - 1 : at]
        if not (before.isalnum() or before == "_") and (m := tail.match(source, end)):
            return m
        at = source.find(name, end)
    return None


_SELF_RECV = frozenset({"self", "this", "cls", "super", "super()", "Self"})
# Request/response objects of web frameworks: `res.redirect()` is not a project function.
_FRAMEWORK_RECV = frozenset({"res", "req", "request", "response", "ctx", "app"})


@dataclass
class GraphNode:
    id: str
    label: str
    language: str
    file_path: str
    start_line: int = 0
    end_line: int = 0
    risk_score: float = 0.0
    features: dict[str, Any] = field(default_factory=dict)


CALLS = "CALLS"
# A function handed around by name (`submit(fn)`, `key=fn`, dict dispatch): the holder depends on
# it like a caller does, but it is not a call, so cycle and hotspot analyses leave it out.
REF = "REF"
# How an edge was resolved: same file/class or a known receiver type; through an import; or a
# guess (unique method name on an unknown receiver, several candidates).
EXACT, IMPORT, GUESS = "exact", "import", "guess"
_CONFIDENCE_RANK = {GUESS: 0, IMPORT: 1, EXACT: 2}
# Relation types beyond calls; the call-graph analyses ignore them (see IntentGraph.call_edges).
SEMANTICALLY_SIMILAR = "SEMANTICALLY_SIMILAR"
TOUCHES_SAME_FILE = "TOUCHES_SAME_FILE"
SHARES_SYSCALL_PATTERN = "SHARES_SYSCALL_PATTERN"
DATA_FLOWS_TO = "DATA_FLOWS_TO"
EDGE_TYPES = (
    CALLS,
    REF,
    SEMANTICALLY_SIMILAR,
    TOUCHES_SAME_FILE,
    SHARES_SYSCALL_PATTERN,
    DATA_FLOWS_TO,
)


@dataclass
class GraphEdge:
    source: str
    target: str
    type: str
    weight: float = 1.0
    confidence: str = EXACT


class _Index:
    """CSR adjacency over node positions; edge s->t means "s calls t"."""

    __slots__ = ("ids", "nodes", "pos", "out_ptr", "out_idx", "out_w", "in_ptr", "in_idx", "in_w")

    def __init__(self, nodes: dict[str, GraphNode], edges: list[GraphEdge]) -> None:
        self.ids = list(nodes)
        self.nodes = list(nodes.values())
        self.pos = {nid: i for i, nid in enumerate(self.ids)}
        n = len(self.ids)
        pos = self.pos
        keep = [
            (pos[e.source], pos[e.target], e.weight)
            for e in edges
            if e.source in pos and e.target in pos
        ]
        src = np.fromiter((k[0] for k in keep), np.int64, len(keep))
        dst = np.fromiter((k[1] for k in keep), np.int64, len(keep))
        w = np.fromiter((k[2] for k in keep), np.float64, len(keep))
        self.out_ptr, self.out_idx, self.out_w = self._csr(src, dst, w, n)
        self.in_ptr, self.in_idx, self.in_w = self._csr(dst, src, w, n)

    @staticmethod
    def _csr(
        key: np.ndarray, other: np.ndarray, w: np.ndarray, n: int
    ) -> tuple[list[int], list[int], list[float]]:
        order = np.argsort(key, kind="stable")
        ptr = np.zeros(n + 1, np.int64)
        np.cumsum(np.bincount(key, minlength=n), out=ptr[1:])
        return ptr.tolist(), other[order].tolist(), w[order].tolist()


_uid = itertools.count(1)


@dataclass
class IntentGraph:
    """Function call graph; in-place edits are detected by size, else call `touch()`."""

    nodes: dict[str, GraphNode] = field(default_factory=dict)
    edges: list[GraphEdge] = field(default_factory=list)
    version: int = 0
    uid: int = field(default_factory=lambda: next(_uid), init=False, repr=False, compare=False)
    _rev: int = field(default=0, init=False, repr=False, compare=False)
    _idx: dict[bool, _Index] = field(default_factory=dict, init=False, repr=False, compare=False)
    _idx_key: tuple[int, int, int] = field(
        default=(-1, -1, -1), init=False, repr=False, compare=False
    )

    def touch(self) -> None:
        """Invalidate cached indexes/predictions after in-place mutation."""
        self._rev += 1

    @property
    def version_key(self) -> tuple[int, int, int, int]:
        """Changes whenever the graph is mutated (size change or touch())."""
        return (self.uid, len(self.nodes), len(self.edges), self._rev)

    def call_edges(self, *, include_guessed: bool = True, refs: bool = True) -> list[GraphEdge]:
        """Edges where the source depends on the target: CALLS, plus REF unless `refs` is False.

        `include_guessed=False` drops guess-confidence edges (blast radius, cycles, hotspots
        and dead code do; test impact keeps them, running a test too many is the safe side).
        """
        types = (CALLS, REF) if refs else (CALLS,)
        return [
            e for e in self.edges if e.type in types and (include_guessed or e.confidence != GUESS)
        ]

    def index(self, include_guessed: bool = False) -> _Index:
        """Lazily built adjacency index over `call_edges`."""
        key = self.version_key[1:]
        if self._idx_key != key:
            self._idx, self._idx_key = {}, key
        if include_guessed not in self._idx:
            edges = self.call_edges(include_guessed=include_guessed)
            self._idx[include_guessed] = _Index(self.nodes, edges)
        return self._idx[include_guessed]

    def neighbors(self, node_id: str) -> list[tuple[str, float]]:
        """Outgoing (callee id, weight) pairs in O(out-degree)."""
        idx = self.index()
        i = idx.pos.get(node_id)
        if i is None:
            return []
        a, b = idx.out_ptr[i], idx.out_ptr[i + 1]
        return [(idx.ids[j], w) for j, w in zip(idx.out_idx[a:b], idx.out_w[a:b], strict=False)]

    def callees(self, node_id: str) -> list[str]:
        """Ids of functions called by `node_id`."""
        return [n for n, _ in self.neighbors(node_id)]

    def callers(self, node_id: str) -> list[str]:
        """Ids of functions that call `node_id`."""
        idx = self.index()
        i = idx.pos.get(node_id)
        if i is None:
            return []
        return [idx.ids[j] for j in idx.in_idx[idx.in_ptr[i] : idx.in_ptr[i + 1]]]

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe representation."""
        return {
            "version": self.version,
            "nodes": [
                {
                    "id": n.id,
                    "label": n.label,
                    "language": n.language,
                    "file_path": n.file_path,
                    "start_line": n.start_line,
                    "end_line": n.end_line,
                    "risk_score": n.risk_score,
                    "features": n.features,
                }
                for n in self.nodes.values()
            ],
            "edges": [
                {
                    "source": e.source,
                    "target": e.target,
                    "type": e.type,
                    "weight": e.weight,
                    "confidence": e.confidence,
                }
                for e in self.edges
            ],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> IntentGraph:
        """Inverse of `to_dict`."""
        g = cls(version=int(d.get("version", 0)))
        for n in d.get("nodes", []):
            g.nodes[n["id"]] = GraphNode(
                id=n["id"],
                label=n.get("label", ""),
                language=n.get("language", ""),
                file_path=n.get("file_path", ""),
                start_line=int(n.get("start_line", 0)),
                end_line=int(n.get("end_line", 0)),
                risk_score=float(n.get("risk_score", 0.0)),
                features=dict(n.get("features", {})),
            )
        for e in d.get("edges", []):
            weight = float(e.get("weight", 1.0))
            # snapshots from before edge confidence: a fractional call weight was a guess
            kind = e.get("type", CALLS)
            confidence = e.get("confidence") or (GUESS if kind == CALLS and weight < 1 else EXACT)
            g.edges.append(GraphEdge(e["source"], e["target"], kind, weight, confidence))
        return g


def semantic_edges(
    ids: list[str], vecs: np.ndarray, threshold: float = 0.9, top_k: int = 3
) -> list[GraphEdge]:
    """SEMANTICALLY_SIMILAR edges: each node keeps its ``top_k`` neighbours with cosine
    similarity >= ``threshold``; a pair is stored once (smaller id first). Row-blocked, so
    memory stays bounded for large graphs."""
    n = len(ids)
    if n < 2:
        return []
    x = np.asarray(vecs, dtype=np.float32)
    norm = np.linalg.norm(x, axis=1, keepdims=True)
    x = x / np.where(norm == 0, 1.0, norm)
    pairs: dict[tuple[str, str], float] = {}
    step = 512
    for a in range(0, n, step):
        sim = x[a : a + step] @ x.T
        sim[np.arange(sim.shape[0]), np.arange(a, a + sim.shape[0])] = -1.0  # no self-links
        k = min(top_k, n - 1)
        top = np.argpartition(-sim, k - 1, axis=1)[:, :k]
        for r in range(sim.shape[0]):
            for j in top[r]:
                if sim[r, j] >= threshold:
                    u, v = sorted((ids[a + r], ids[int(j)]))
                    pairs[(u, v)] = round(float(sim[r, j]), 4)
    return [GraphEdge(u, v, SEMANTICALLY_SIMILAR, w) for (u, v), w in sorted(pairs.items())]


def _module_match(file_segs: list[str], module: str) -> bool:
    """True if the dotted `module` plausibly names a file/dir with these path segments."""
    m = module.split(".")
    k = min(len(m), len(file_segs), 2)
    return k > 0 and file_segs[-k:] == m[-k:]


# File stems that stand for their directory, per extension (a Python `mod.py` is just a module).
_PACKAGE_FILES = {
    "py": ("__init__",),
    "pyi": ("__init__",),
    "rs": ("mod",),
    **{ext: ("index",) for ext in ("js", "jsx", "mjs", "cjs", "ts", "tsx")},
}


def _written_bare(source: str, name: str) -> bool:
    """`name` occurs as a whole word that is neither called nor an attribute."""
    at = source.find(name)
    while at >= 0:
        end = at + len(name)
        before, after = source[at - 1 : at], source[end : end + 1]
        if not (before.isalnum() or before in "_.$" and before) and not (
            after.isalnum() or after in "_($" and after
        ):
            return True
        at = source.find(name, end)
    return False


# What follows `x` in `x: T` / `x?: T`; the type starts on the same line (`as x:` ends it).
_ANNOTATION_RE = re.compile(r"[ \t]*\??:(?![:=])[ \t]*[\w\"'\[({]")


def _file_segs(path: str) -> tuple[list[str], list[str]]:
    """Dotted segments of a file stem and of its directory ('a/b/c.py' -> [a,b,c], [a,b])."""
    parts = [p for p in re.split(r"[/\\]", path) if p]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]
    ext = path.rsplit(".", 1)[-1]
    stem = parts[:-1] if parts and parts[-1] in _PACKAGE_FILES.get(ext, ()) else parts
    return stem, parts[:-1]


# A value-position identifier: `(fn`, `, self.fn)`, `key=fn`, `"k": fn`, `return fn`.
_VALUE_RE = re.compile(r"[(,\[{:=?|&]\s*((?:[\w$]+\.)?[\w$]+)(?=\s*(?:[,)\]}:;?|&\n]|$))")


def _values(source: str) -> list[str]:
    """Names (`x`, `a.x`) written where a value goes."""
    # `return x` reads like `= x`: one delimiter class is much faster than an alternation
    return _VALUE_RE.findall(source.replace("return ", "= "))


_CONSTRUCTED_RE = re.compile(r"(?:new\s+)?([A-Z]\w*)\([^()]*\)")
# Comments, strings and imports: names written there are not values being passed around.
_PROSE_PY = (
    r'#[^\n]*|"""[\s\S]*?"""|' + r"'{3}[\s\S]*?'{3}"
    r"|^[ \t]*(?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+(?:\([^)]*\)|[^\n]*)"
)
_PROSE_C = r"//[^\n]*|/\*[\s\S]*?\*/|`(?:\\.|[^`\\])*`"
_QUOTED = r'|"(?:\\.|[^"\\\n])*"' + r"|'(?:\\.|[^'\\\n])*'"
_PROSE = {True: re.compile(_PROSE_PY + _QUOTED, re.M), False: re.compile(_PROSE_C + _QUOTED)}
_INITIALISER = {"python": "__init__", "javascript": "constructor", "typescript": "constructor"}
# Languages where a type name must be imported (or be local) before it means a project class.
_IMPORTED_TYPES = frozenset({"python", "javascript", "typescript"})
_Cands = tuple[list[int], str]  # candidate callee indexes and how they were found


class _Resolver:
    """Resolves call and function references to (caller, callee) edges. Never crosses languages."""

    def __init__(self, functions: list[ParsedFunction]) -> None:
        self.functions = functions
        self.by_name: dict[tuple[str, str], list[int]] = {}
        self.by_file_name: dict[tuple[str, str], list[int]] = {}
        self.by_qname: dict[tuple[str, str], list[int]] = {}
        self.segs: dict[str, tuple[list[str], list[str]]] = {}
        self.bases_file: dict[tuple[str, str, str], list[str]] = {}
        self.bases_all: dict[tuple[str, str], list[str]] = {}
        self.methods: dict[tuple[str, str, str], list[int]] = {}  # (language, class, name)
        self.class_names: set[tuple[str, str]] = set()  # (language, class)
        self.classes: set[tuple[str, str]] = set()  # (file, class) with a method there
        by_file: dict[str, list[int]] = {}
        for i, f in enumerate(functions):
            self.by_name.setdefault((f.language, f.function_name), []).append(i)
            self.by_file_name.setdefault((f.file_path, f.function_name), []).append(i)
            self.by_qname.setdefault((f.language, f.qualified_name), []).append(i)
            by_file.setdefault(f.file_path, []).append(i)
            if f.class_name:
                self.class_names.add((f.language, f.class_name))
                key = (f.language, f.class_name, f.function_name)
                self.methods.setdefault(key, []).append(i)
                self.classes.add((f.file_path, f.class_name))
            if f.class_bases:
                self.bases_file[(f.file_path, f.language, f.class_name)] = f.class_bases
                self.bases_all.setdefault((f.language, f.class_name), f.class_bases)
        # last one / last two dotted segments of each file and directory -> files
        self.modules: dict[tuple[str, ...], set[str]] = {}
        self.parent: dict[int, int] = {}  # innermost function lexically enclosing another
        self.children: dict[int, list[tuple[int, int]]] = {}
        for path, idxs in by_file.items():
            self.segs[path] = _file_segs(path)
            for parts in self.segs[path]:
                if parts:
                    self.modules.setdefault(tuple(parts[-2:]), set()).add(path)
                    if len(parts) > 1:  # `parts[-1:]` alone matches a one-segment module
                        self.modules.setdefault(("", parts[-1]), set()).add(path)
            stack: list[int] = []
            for i in sorted(idxs, key=lambda i: (functions[i].start_line, -functions[i].end_line)):
                f = functions[i]
                while stack and not (
                    functions[stack[-1]].start_line <= f.start_line
                    and f.end_line <= functions[stack[-1]].end_line
                ):
                    stack.pop()
                if stack and (functions[stack[-1]].start_line, functions[stack[-1]].end_line) != (
                    f.start_line,
                    f.end_line,
                ):  # one-liners sharing a line are siblings, not parent and child
                    self.parent[i] = stack[-1]
                    self.children.setdefault(stack[-1], []).append((f.start_line, f.end_line))
                stack.append(i)
        self.matching: dict[str, set[str]] = {}
        self.scopes: dict[int, Scope] = {}
        self.edges: dict[tuple[int, int], tuple[str, float, str]] = {}

    # ── lookups ─────────────────────────────────────────
    def scope(self, i: int) -> Scope:
        if i not in self.scopes:
            self.scopes[i] = scan_scope(self.functions[i], self.children.get(i, ()))
        return self.scopes[i]

    def binds(self, i: int, name: str) -> bool:
        """`name` is a parameter or local variable of function `i`."""
        # A name only ever written as `name(` or `.name` cannot be bound: don't parse for those.
        if not _written_bare(self.functions[i].source_text, name):
            return False
        return name in self.scope(i).bound

    def nearest(self, i: int, idxs: list[int]) -> list[int]:
        """Of same-named candidates, those sharing the longest directory prefix with caller `i`
        (`svc1/app/main.py` importing `app.utils` means svc1's, not svc2's)."""
        if len(idxs) < 2:
            return idxs
        here = self.segs[self.functions[i].file_path][1]

        def shared(j: int) -> int:
            n = 0
            for a, b in zip(here, self.segs[self.functions[j].file_path][1], strict=False):
                if a != b:
                    break
                n += 1
            return n

        best = max(map(shared, idxs))
        return [j for j in idxs if shared(j) == best]

    def in_module(self, i: int, idxs: list[int], module: str) -> list[int]:
        """Top-level candidates whose file or directory is the dotted `module`."""
        if not idxs:
            return []
        files = self.files_of(module)
        return self.nearest(
            i, [j for j in idxs if self.functions[j].file_path in files and j not in self.parent]
        )

    def files_of(self, module: str) -> set[str]:
        """Files `_module_match` accepts for the dotted `module` (same rule, indexed)."""
        if module not in self.matching:
            m = tuple(module.split("."))
            if len(m) == 1:
                found = self.modules.get(m, set()) | self.modules.get(("", m[0]), set())
            else:  # both segments, or a single-segment path equal to the last one
                found = self.modules.get(m[-2:], set()) | self.modules.get(m[-1:], set())
            self.matching[module] = found
        return self.matching[module]

    def inherited(self, i: int, name: str, start: list[str], own: str) -> list[int]:
        """Methods called `name` in the nearest base class (BFS, depth<=5, cycle-safe)."""
        f = self.functions[i]
        seen = {own}
        level = list(start)
        for _ in range(5):
            nxt: list[str] = []
            for b in level:
                if b in seen:
                    continue
                seen.add(b)
                hit = self.methods.get((f.language, b, name), [])
                local = [j for j in hit if self.functions[j].file_path == f.file_path]
                if hit:
                    return local or self.nearest(i, hit)
                nxt += self.bases_file.get((f.file_path, f.language, b)) or self.bases_all.get(
                    (f.language, b), []
                )
            level = nxt
        return []

    def method(self, i: int, cls: str, name: str) -> _Cands:
        """`cls.name` as seen from caller `i`, where `cls` names a class (maybe `mod.Cls`)."""
        f = self.functions[i]
        lang = f.language
        module, _, short = cls.rpartition(".")
        cands = self.by_qname.get((lang, f"{short}.{name}"), [])
        local = [j for j in cands if self.functions[j].file_path == f.file_path]
        if local and not module:
            return local, EXACT
        conf = IMPORT
        target = f.imports.get(module or short)
        if target is not None:
            mod, _, real = target.rpartition(".")
            if module:
                mod, real = target, short
            found = self.by_qname.get((lang, f"{real}.{name}"), [])
            hit = self.in_module(i, found, mod) if mod else []
            if hit:
                return hit, IMPORT
            short = real
            cands = []  # imported from a module that does not define it: maybe inherited
        elif (f.file_path, short) in self.classes:
            conf = EXACT
            cands = []  # the class is local and lacks the method
        elif lang in _IMPORTED_TYPES and not any(k[:1] == "*" for k in f.imports):
            return [], conf  # neither local nor imported: not a project class
        if cands:
            return self.nearest(i, cands), conf
        bases = self.bases_file.get((f.file_path, lang, short)) or self.bases_all.get((lang, short))
        if not bases:
            return [], conf
        return self.inherited(i, name, bases, short), conf

    def annotated(self, i: int, recv: str) -> str:
        """Annotated class of the parameter or local `recv`, looking through closures."""
        at: int | None = i
        while at is not None:
            if _after_word(self.functions[at].source_text, recv, _ANNOTATION_RE):
                break
            at = self.parent.get(at)
        if at is None:  # nothing reads `recv:` anywhere: no need to parse
            return ""
        at = i
        while at is not None and recv not in self.scope(at).bound:
            at = self.parent.get(at)
        return "" if at is None else self.scope(at).types.get(recv, "")

    def receiver_type(self, i: int, recv: str) -> str:
        """Class of the variable `recv`: its annotation, else the constructor assigned to it."""
        if cls := self.annotated(i, recv):
            return cls
        made = _after_word(self.functions[i].source_text, recv, _CTOR_RE)
        return made.group(1) if made else ""

    # ── resolution ──────────────────────────────────────
    def on_self(self, i: int, name: str, recv: str) -> _Cands:
        """`self.name` / `super().name`: same class, else a base. Never an unrelated class."""
        f = self.functions[i]
        same_cls = self.methods.get((f.language, f.class_name, name), [])
        local = [j for j in same_cls if self.functions[j].file_path == f.file_path]
        if f.language in _IMPORTED_TYPES:
            same_cls = local  # a same-named class in another file is a different class
        if recv.startswith("super"):
            same_cls = local = []
        if found := local or self.nearest(i, same_cls):
            return found, EXACT
        if f.class_name:
            return self.inherited(i, name, f.class_bases, f.class_name), EXACT
        return [], EXACT

    def bare(self, i: int, name: str, elsewhere: bool = False) -> tuple[list[int], str] | None:
        """A plain `name` in caller `i` resolved by lexical scope: nested defs of the enclosing
        functions, then the module. None when nothing there binds it (look at imports);
        `elsewhere` says a target outside the file exists, which a local variable would hide."""
        f = self.functions[i]
        same = self.by_file_name.get((f.file_path, name), [])
        method_lang = f.language in ("java", "cpp", "rust")
        if method_lang:  # an unqualified call is a method of the same class first
            own = [j for j in same if f.class_name and self.functions[j].class_name == f.class_name]
            if own:
                return own, EXACT
        if not same and not elsewhere:
            return None  # nothing to find or to hide: skip the scope walk
        at: int | None = i
        while at is not None:
            if nested := [j for j in same if self.parent.get(j) == at]:
                return nested, EXACT
            if self.binds(at, name):
                return [], EXACT  # a parameter or local variable shadows everything outside
            at = self.parent.get(at)
        top = [j for j in same if j not in self.parent]
        free = [j for j in top if not self.functions[j].class_name]
        pick = free or (top if method_lang else [])
        return (pick, EXACT) if pick else None

    def imported(self, i: int, name: str) -> _Cands:
        """`name` bound by `from mod import name` / `import x from mod`."""
        f = self.functions[i]
        target = f.imports[name]
        mod, _, real = target.rpartition(".")
        hit = self.in_module(i, self.by_name.get((f.language, real), []), mod) if mod else []
        return hit or self.in_module(i, self.by_name.get((f.language, name), []), target), IMPORT

    def plain(self, i: int, name: str) -> _Cands:
        """Callee(s) of a call without receiver."""
        f = self.functions[i]
        outside = self.imported(i, name) if name in f.imports else self.global_pool(i, name)
        local = self.bare(i, name, elsewhere=bool(outside[0]))
        return outside if local is None else local

    def global_pool(self, i: int, name: str) -> _Cands:
        """Project-wide candidates for a bare name that is neither local nor imported."""
        f = self.functions[i]
        lang = f.language
        cands_all = self.by_name.get((lang, name), [])
        pool = [j for j in cands_all if j not in self.parent]
        if lang not in ("java", "cpp", "rust"):
            pool = [j for j in pool if not self.functions[j].class_name]
        if lang == "python":  # builtins/stdlib names must not match project-wide: only
            # modules pulled in by `from mod import *` can supply a bare name
            pool = [
                j for k, m in f.imports.items() if k[:1] == "*" for j in self.in_module(i, pool, m)
            ]
        pool = self.nearest(i, pool)
        if lang == "python":
            return pool, IMPORT
        if lang in ("javascript", "typescript"):
            return pool, GUESS  # no import and not in this file: a browser global at best
        if lang == "go":
            here = self.segs[f.file_path][1]
            same_pkg = all(self.segs[self.functions[j].file_path][1] == here for j in pool)
            return pool, IMPORT if same_pkg else GUESS
        return pool, IMPORT  # java/cpp/rust: visible through package, header or `use`

    def qualified(self, i: int, name: str, recv: str) -> _Cands | None:
        """`recv.name` when `recv` is a class, module or imported symbol; else None."""
        f = self.functions[i]
        lang = f.language
        head = recv.split(".")[0]
        if q := self.by_qname.get((lang, f"{recv}.{name}")):  # Foo.bar, Foo a project class
            if local := [j for j in q if self.functions[j].file_path == f.file_path]:
                return local, EXACT
            found = self.method(i, recv, name)
            if found[0] or lang in _IMPORTED_TYPES:
                return found
            return self.nearest(i, q), IMPORT
        target = f.imports.get(recv) or f.imports.get(head)
        if target is None:
            return None
        cands_all = self.by_name.get((lang, name), [])  # module alias or imported symbol
        mod = f.imports.get(recv) or target
        hit = self.in_module(i, cands_all, mod) or self.in_module(
            i, cands_all, mod.rsplit(".", 1)[0]
        )
        return hit, IMPORT  # external module: nothing to link

    def on_receiver(self, i: int, name: str, recv: str) -> tuple[list[int], str, float]:
        """(callees, confidence, weight) for `recv.name()`."""
        lang = self.functions[i].language
        if found := self.qualified(i, name, recv):
            return *found, 1.0
        if made := _CONSTRUCTED_RE.fullmatch(recv):  # Foo().bar()
            cls = made.group(1)
        else:
            cls = self.receiver_type(i, recv) if recv.isidentifier() else ""
        if cls:
            return *self.method(i, cls, name), 1.0  # a known type never falls back to a guess
        cands_all = self.by_name.get((lang, name), [])
        if name in _COMMON_METHODS or len(cands_all) != 1:
            return [], GUESS, 0.0
        j = cands_all[0]
        if recv.split(".")[0] in _FRAMEWORK_RECV and not self.functions[j].class_name:
            return [], GUESS, 0.0  # res.redirect() is not our exported redirect()
        return [j], GUESS, 0.5

    def link(
        self, i: int, cands: list[int], conf: str, kind: str = CALLS, weight: float = 1.0
    ) -> None:
        cands = [j for j in cands if j != i]
        if not cands or len(cands) > MAX_AMBIGUOUS:
            return
        if len(cands) > 1:
            conf, weight = GUESS, weight / len(cands)
        rank = (_CONFIDENCE_RANK[conf], kind == CALLS, weight)
        for j in cands:
            old = self.edges.get((i, j))
            if old is None or rank > (_CONFIDENCE_RANK[old[2]], old[0] == CALLS, old[1]):
                self.edges[(i, j)] = (kind, weight, conf)

    def constructs(self, i: int, name: str, recv: str) -> None:
        """`Foo()` / `mod.Foo()` / `new Foo()` runs Foo's initialiser, when Foo is surely it."""
        f = self.functions[i]
        init = _INITIALISER.get(f.language)
        if not init:
            return
        if f.language == "python":  # `Foo()` or `module.Foo()`
            if recv and recv not in f.imports:
                return
        elif recv != "new":
            return
        cls = f"{recv}.{name}" if recv and recv != "new" else name
        if (f.language, f.imports.get(name, name).rsplit(".", 1)[-1]) not in self.class_names:
            return
        cands, conf = self.method(i, cls, init)
        if len(cands) == 1 and not (recv == "" and self.binds(i, name)):
            self.link(i, cands, conf)

    def calls(self, i: int) -> None:
        f = self.functions[i]
        for name, recv in f.call_refs or [[c, ""] for c in f.calls]:
            self.constructs(i, name, recv)
            cands_all = self.by_name.get((f.language, name), [])
            if not cands_all and (recv or name not in f.imports):
                continue
            if recv in _SELF_RECV:
                self.link(i, *self.on_self(i, name, recv))
            elif recv == "new":
                made = [j for j in cands_all if self.functions[j].class_name == name]
                local = [j for j in made if self.functions[j].file_path == f.file_path]
                self.link(i, local or self.nearest(i, made), EXACT if local else IMPORT)
            elif recv:
                cands, conf, weight = self.on_receiver(i, name, recv)
                self.link(i, cands, conf, weight=weight)
            else:
                self.link(i, *self.plain(i, name))

    def references(self, i: int) -> None:
        """REF edges for functions used as values. Only names that resolve through scope,
        imports, the own class or a known type: a reference is never guessed."""
        f = self.functions[i]
        lang = f.language
        wanted: dict[tuple[str, str], _Cands] = {}
        for ref in dict.fromkeys(_values(f.source_text or "")):
            base, _, name = ref.rpartition(".")
            if (lang, name) not in self.by_name:
                continue
            if base in _SELF_RECV:
                found: _Cands | None = self.on_self(i, name, base)
            elif base:
                found = self.qualified(i, name, base)
                if found is None and (cls := self.receiver_type(i, base)):
                    found = self.method(i, cls, name)
            elif name in f.imports and (f.file_path, name) not in self.by_file_name:
                found = self.imported(i, name)
            else:
                found = self.bare(i, name)
            if found and found[0]:
                wanted[(base, name)] = found
        if not wanted:
            return
        code = _PROSE[lang == "python"].sub(" ", f.source_text)
        values = set(_values(code))
        for (base, name), (cands, conf) in wanted.items():
            ref = f"{base}.{name}" if base else name
            if ref not in values or (not base and self.binds(i, name)):
                continue
            self.link(i, cands, conf, kind=REF)

    def resolve(self) -> dict[tuple[int, int], tuple[str, float, str]]:
        """(caller index, callee index) -> (edge type, weight, confidence)."""
        for i, f in enumerate(self.functions):
            self.calls(i)
            if f.source_text:
                self.references(i)
        return self.edges


class GNNEngine:
    """Constructs intent graphs and produces node risk scores."""

    def __init__(self) -> None:
        self._model_ready = True  # transparent rule-based scorer is always available

    # ── graph construction ──────────────────────────────
    def build_graph(
        self,
        functions: list[ParsedFunction],
        runtime: dict[str, dict[str, Any]] | None = None,
        is_test: Callable[[str], bool] | None = None,
    ) -> IntentGraph:
        """Build nodes + resolved CALLS edges, fill `called_by`, and score risk.

        ``is_test(file_path)`` marks test/fixture files: their credential literals are fixtures,
        not secrets, so `hardcoded_secret` is dropped there.
        """
        runtime = runtime or {}
        n = len(functions)
        graph = IntentGraph()
        sev_lists: list[list[float]] = []
        loc = np.zeros(n, np.float32)
        branches = np.zeros(n, np.float32)
        rt = np.zeros((n, 4), np.float32)
        rt_keys = ("file_access_count", "net_connect_count", "spawn_count", "priv_esc_count")
        signal_names: list[list[str]] = []
        dropped: list[list[str]] = []
        taints: list[dict[str, str]] = []
        for i, fn in enumerate(functions):
            names, sevs, taint, gone = self._signals(fn)
            dropped.append(gone)
            taints.append(taint)
            in_test = bool(is_test and is_test(fn.file_path))
            if in_test and "hardcoded_secret" in names:
                k = names.index("hardcoded_secret")
                del names[k], sevs[k]
            signal_names.append(names)
            sev_lists.append(sevs)
            loc[i] = fn.end_line - fn.start_line + 1
            branches[i] = len(_BRANCH_RE.findall(fn.source_text)) if fn.source_text else 0
            extra = runtime.get(fn.id) or {}
            for c, key in enumerate(rt_keys):
                rt[i, c] = float(extra.get(key, 0) or 0)
            graph.nodes[fn.id] = GraphNode(
                id=fn.id,
                label=fn.function_name,
                language=fn.language,
                file_path=fn.file_path,
                start_line=fn.start_line,
                end_line=fn.end_line,
                features={
                    "loc": int(loc[i]),
                    "branches": int(branches[i]),
                    "signals": names,
                    **({"taint": taint} if taint else {}),
                    **({"test": True} if in_test else {}),
                    **extra,
                },
            )

        flows = self._wrapper_sinks(
            functions,
            graph,
            signal_names,
            sev_lists,
            taints,
            dropped,
            get_settings().cross_file_taint,
        )
        resolved = _Resolver(functions).resolve()
        ids = [f.id for f in functions]
        graph.edges = [
            GraphEdge(ids[s], ids[t], kind, w, conf) for (s, t), (kind, w, conf) in resolved.items()
        ]
        graph.edges += flows
        callers: list[list[str]] = [[] for _ in range(n)]
        fan_in = np.zeros(n, np.int64)
        fan_out = np.zeros(n, np.int64)
        for (s, t), (_, _, conf) in resolved.items():
            if conf != GUESS:
                callers[t].append(ids[s])
                fan_in[t] += 1
                fan_out[s] += 1
        for i, fn in enumerate(functions):
            fn.called_by = sorted(callers[i])
        for i, fn in enumerate(functions):
            f = graph.nodes[fn.id].features
            f["fan_in"] = int(fan_in[i])
            f["fan_out"] = int(fan_out[i])

        cx, rtm = self._extras(loc, branches, rt)
        for i, fn in enumerate(functions):
            node = graph.nodes[fn.id]
            keep, contribs = 1.0, {}
            for name, sv in zip(signal_names[i], sev_lists[i], strict=False):
                contribs[name] = round(keep * sv, 4)
                keep *= 1.0 - sv
            contribs["complexity"] = round(float(cx[i]), 4)
            contribs["runtime"] = round(float(rtm[i]), 4)
            node.features["risk_breakdown"] = contribs
            node.risk_score = round(min(1.0, (1.0 - keep) + float(cx[i]) + float(rtm[i])), 4)
        self._attach_gnn(graph)
        return graph

    @staticmethod
    def _attach_gnn(graph: IntentGraph) -> None:
        """Experimental: store features["gnn_risk"] when a checkpoint is configured. Scores stay."""
        path = get_settings().gnn_weights
        if not path:
            return
        try:
            from axiom.ml.infer import predict

            scores = predict(graph, path)
            for nid, v in (scores or {}).items():
                graph.nodes[nid].features["gnn_risk"] = round(v, 4)
        except Exception as exc:  # a broken model must never break analysis
            logger.warning("GNN scoring skipped: %s", exc)

    @staticmethod
    def _const_sql_hits(
        names: list[str],
        code: str,
        nocomment: str,
        seen: dict[str, float],
        hits: dict[str, tuple[str, re.Match[str]]],
    ) -> None:
        """`execute(Q % x)` / `Q.format(x)` where module constant Q holds a SQL literal."""
        alt = "|".join(map(re.escape, names))
        for name, rx in (
            ("sql_format", rf"\.execute(?:many)?\s*\(\s*(?:{alt})\s*(?:%|\.format\s*\()"),
            ("sql_concat", rf"(?<![\w.])(?:{alt})\s*(?:%\s*[\w(]|\.format\s*\()"),
        ):
            if name not in seen and (m := re.search(rx, nocomment)) and code[m.start()] != " ":
                seen[name] = _SEV[name]
                hits[name] = (nocomment, m)

    @staticmethod
    def _signals(
        fn: ParsedFunction,
    ) -> tuple[list[str], list[float], dict[str, str], list[str]]:
        """Matched signals, severities (constant-argument sinks scaled down), sink taint, and the
        request sinks dropped as safe (their data isn't from a request, e.g. a helper's parameter).
        """
        rules = _SIGNALS.get(fn.language)
        text = fn.source_text
        if not rules or not text:
            return [], [], {}, []
        # Masking only blanks characters, so a literal absent from the raw text is absent from both
        # masked views: rules failing the check there can be dropped before masking at all.
        low = text.lower()
        live = [r for r in rules if not r[4] or _passes(r[4], text, low)]
        if not live:
            return [], [], {}, []
        code, nocomment = mask_source(text, fn.language)
        seen: dict[str, float] = {}
        hits: dict[str, tuple[str, re.Match[str]]] = {}
        for name, sev, pat, needs_str, _ in live:
            if name in seen:
                continue
            if not needs_str:
                if m := pat.search(code):
                    seen[name] = sev
                    hits[name] = (code, m)  # type: ignore[arg-type]
                continue
            for m in pat.finditer(nocomment):  # must start in code, not inside a literal
                if code[m.start()] == nocomment[m.start()] != " ":
                    seen[name] = sev
                    hits[name] = (nocomment, m)  # type: ignore[arg-type]
                    break
        if fn.sql_consts:
            GNNEngine._const_sql_hits(fn.sql_consts, code, nocomment, seen, hits)
        sinks = [n for n in seen if n in SINKS]
        taint = (
            analyze(fn.language, text, sinks, hits, fn.decorators, fn.sql_consts) if sinks else {}
        )  # lazy: sinks only
        dropped = [n for n, v in taint.items() if v == "safe"]
        for n in dropped:
            del seen[n], taint[n]  # request-flow sink without attacker-controlled data
        for n, verdict in taint.items():
            if verdict == "constant":
                seen[n] *= CONSTANT_FACTOR
        if "dom_xss" in seen:  # same sink, now proven to carry browser input
            seen.pop("js_inner_html", None)
        return list(seen), list(seen.values()), taint, dropped

    @staticmethod
    def _wrapper_sinks(
        functions: list[ParsedFunction],
        graph: IntentGraph,
        signal_names: list[list[str]],
        sev_lists: list[list[float]],
        taints: list[dict[str, str]],
        dropped: list[list[str]],
        cross_file: bool = False,
    ) -> list[GraphEdge]:
        """One-level interprocedural sinks (Python): a function that hands request data
        to a helper which passes its parameter into a sink (`FETCH(params["u"])` with
        `FETCH = lambda u: urlopen(u)`) gets that sink's signal, as tainted.

        Helpers are looked up in the caller's file; with ``cross_file`` also in the file an
        explicit `from pkg.mod import helper` names (one hop). Cross-file flows are returned
        as DATA_FLOWS_TO edges caller -> helper."""
        sev = {r[0]: r[1] for r in _SIGNALS.get("python", [])}
        by_file: dict[str, list[int]] = {}
        for i, fn in enumerate(functions):
            if fn.language == "python":
                by_file.setdefault(fn.file_path, []).append(i)
        file_helpers: dict[str, dict[str, Helper]] = {}
        helper_id: dict[tuple[str, str], str] = {}
        for path, idxs in by_file.items():
            helpers: dict[str, Helper] = {}
            for i in idxs:
                fn = functions[i]
                if dropped[i] and fn.source_text and fn.qualified_name == fn.function_name:
                    helpers |= wrapper_sinks(fn.source_text, dropped[i], fn.function_name)
                    helper_id[(path, fn.function_name)] = fn.id
            if helpers:
                file_helpers[path] = helpers

        def apply(i: int, kinds: set[str]) -> None:
            for kind in sorted(kinds):
                if kind not in signal_names[i]:
                    signal_names[i].append(kind)
                    sev_lists[i].append(sev[kind])
                taints[i][kind] = "tainted"
            graph.nodes[functions[i].id].features["taint"] = taints[i]

        segs: dict[str, list[str]] = {}

        def visible(fn: ParsedFunction) -> dict[str, tuple[Helper, str, str]]:
            """Helpers ``fn`` calls: local name -> (helper, home file, real name). Same file
            always; with ``cross_file`` also one explicit `from pkg.mod import helper`."""
            path = fn.file_path
            vis = {k: (h, path, k) for k, h in file_helpers.get(path, {}).items() if k in fn.calls}
            if not cross_file:
                return vis
            for local, target in sorted(fn.imports.items()):
                mod, _, real = target.rpartition(".")
                if not mod or local not in fn.calls or local in vis:
                    continue
                homes = [
                    p
                    for p, h in file_helpers.items()
                    if p != path
                    and real in h
                    and _module_match(segs.setdefault(p, _file_segs(p)[0]), mod)
                ]
                if len(homes) == 1:  # ambiguous module: no guess
                    vis[local] = (file_helpers[homes[0]][real], homes[0], real)
            return vis

        top = [
            i
            for idxs in by_file.values()
            for i in idxs
            if functions[i].source_text
            and functions[i].qualified_name == functions[i].function_name
        ]
        for _ in range(3):  # shortcut: helper chains up to 4 calls deep, enough for real code
            grew = False
            for i in top:
                fn = functions[i]
                callees = {
                    k: v[0]
                    for k, v in visible(fn).items()
                    if v[1:] != (fn.file_path, fn.function_name)
                }
                if not callees or not (h := wrapper_helper(fn.source_text, callees)):
                    continue
                own = file_helpers.setdefault(fn.file_path, {})
                order, reach = own.get(fn.function_name, (h[0], {}))
                merged = {k: reach.get(k, set()) | h[1].get(k, set()) for k in {*reach, *h[1]}}
                if merged != reach:  # a helper also gains kinds its callees reach
                    own[fn.function_name] = (order, merged)
                    helper_id[(fn.file_path, fn.function_name)] = fn.id
                    grew = True
            if not grew:
                break

        flows: list[GraphEdge] = []
        for idxs in by_file.values():
            for i in idxs:
                fn = functions[i]
                vis = visible(fn) if fn.source_text else {}
                if not vis:
                    continue
                if kinds := wrapper_calls(
                    fn.source_text, fn.decorators, {k: v[0] for k, v in vis.items()}
                ):
                    apply(i, kinds)
                for local, (hp, home, real) in vis.items():
                    if home != fn.file_path and (
                        wrapper_calls(fn.source_text, fn.decorators, {local: hp})
                        or wrapper_helper(fn.source_text, {local: hp})  # chain: wrapper -> helper
                    ):
                        flows.append(GraphEdge(fn.id, helper_id[(home, real)], DATA_FLOWS_TO))
        return flows

    # ── scoring ─────────────────────────────────────────
    @staticmethod
    def _extras(
        loc: np.ndarray, branches: np.ndarray, rt: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Complexity (<=0.15) and runtime (<=0.1) risk terms. Fan-in/out never feed risk."""
        n = len(loc)
        if n == 0:
            return np.zeros(0), np.zeros(0)
        size = np.maximum(branches / 20.0, loc / 150.0)
        pct = np.searchsorted(np.sort(size), size, side="left") / n  # ties rank lowest
        cx = 0.15 * np.minimum(np.minimum(size, 1.0), pct)
        scale = np.array([10.0, 10.0, 5.0, 3.0], np.float32)  # file, net, spawn, priv
        rtm = 0.1 * np.minimum(rt / scale, 1.0).max(axis=1)
        return cx, rtm

    @staticmethod
    def codebase_health(graph: IntentGraph) -> float:
        """Overall health = 1 - mean(risk) over production code (test/fixture nodes are left out
        unless they are all there is). Higher is healthier."""
        nodes = prod_nodes(graph)
        if not nodes:
            return 1.0
        return round(1 - sum(n.risk_score for n in nodes) / len(nodes), 4)


def prod_nodes(graph: IntentGraph, include_tests: bool = False) -> list[GraphNode]:
    """Nodes outside test/fixture files (all nodes with ``include_tests`` or when none are prod)."""
    nodes = list(graph.nodes.values())
    if include_tests:
        return nodes
    return [n for n in nodes if not (n.features or {}).get("test")] or nodes


_engine: GNNEngine | None = None


def get_gnn() -> GNNEngine:
    """Process-wide engine instance."""
    global _engine
    if _engine is None:
        _engine = GNNEngine()
    return _engine
