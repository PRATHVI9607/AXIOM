"""GNN intent-graph engine (PRD §7.4).

Builds a call graph of functions with accurate call resolution and scores per-node
risk with calibrated rules: the noisy-OR of the matched signals' severities, plus capped
complexity and runtime terms. There is no learned model. All passes are O(V+E).
"""

from __future__ import annotations

import io
import itertools
import logging
import os
import re
import tokenize
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from enum import Enum
from operator import is_
from pathlib import Path
from typing import Any

import numpy as np

from axiom.core.config import get_settings
from axiom.services.ast_service import ParsedFunction, c3_merge, is_stub
from axiom.services.credentials import SECRET_MATCHER, SecretMatcher
from axiom.services.js_flow import JSFlow
from axiom.services.js_modules import program_stamp
from axiom.services.module_paths import (
    ModuleIndex,
    file_segs,
    module_match,
    split_target,
)
from axiom.services.resolve_cache import Keys, ResolveCache, Tracked, TrackedSet
from axiom.services.scope_scan import Scope, scan_scope
from axiom.services.sink_models import EXTRA_RULES, Matcher, unalias
from axiom.services.taint import (
    CONSTANT_FACTOR,
    DOM_XSS_RX,
    INNER_HTML_RX,
    SINKS,
    UNPINNED_FACTOR,
    Helper,
    JsCaller,
    JsHelper,
    analyze,
    constant_html_writes,
    js_wrapper_sinks,
    may_hold_request,
    wrapper_calls,
    wrapper_helper,
    wrapper_sinks,
)
from axiom.services.type_flow import TypeFlow
from axiom.services.value_flow import Extractor, Facts, inert, solve, update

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
# sinks followed through `self.method(x)`: a parameter is an address or a path there, while
# `.format` or markup on a parameter (ssti, xss) says nothing about who supplied it
_METHOD_SINKS = frozenset({"ssrf", "open_redirect", "file_inclusion"})
_STRING_SIGNALS = frozenset(
    {"sql_format", "sql_concat", "hardcoded_secret", "path_traversal", "weak_hash_js", "xss",
     "shell_c", "open_redirect_js"}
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
        r"(?<![\w.])open\s*\(|\b(?:send_file|send_from_directory|FileResponse)\s*\(",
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
        r"\b(?:requests|httpx)\.(?:get|post|put|delete|patch|head|options|request)\s*\(|(?<![\w.])urlopen\s*\(|\burllib\.request\.urlopen\s*\(|\bHTTPS?Connection\s*\(",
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
        r"\b(?:redirect|HttpResponseRedirect|RedirectResponse|HTTP(?:Found|MovedPermanently|SeeOther|TemporaryRedirect))\s*\(|\.send_header\s*\(",
    ),
    (  # server redirects, a hand-written Location header, and browser navigation
        "open_redirect_js",  # reads the string prefix of the target
        0.60,
        _JS,
        r"\b(?:res|ctx|reply|response)\.redirect\s*\(|\bwriteHead\s*\(\s*30\d\s*,"
        r"|\blocation(?:\.href)?\s*=(?!=)|\blocation\.(?:assign|replace)\s*\(|\bwindow\.open\s*\(",
    ),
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
        r"(?:\breturn|\+=|\bMarkup\s*\(|\bmark_safe\s*\(|\bwrite\s*\()(?s:.){0,300}?<[A-Za-z/!]",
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
        INNER_HTML_RX,
    ),
    (  # browser data (location, referrer, window.name) written as HTML: DOM XSS
        "dom_xss",
        0.75,
        _JS,
        DOM_XSS_RX,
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
    ("file_inclusion", "python"): (
        (False, ("open", "send_file", "send_from_directory", "FileResponse")),
    ),
    ("file_inclusion", "javascript"): (
        (False, ("readFile", "createReadStream", "readdir", "sendFile", "sendfile", "download")),
    ),
    ("ssrf", "python"): (
        (False, ("requests.", "httpx.", "urlopen", "HTTPConnection", "HTTPSConnection")),
    ),
    ("ssrf", "javascript"): (
        (False, ("fetch", "axios", "needle", "got", "request", "superagent", "http")),
    ),
    ("open_redirect", "python"): (
        (False, ("redirect", "Redirect", "HTTPFound", "HTTPMoved", "HTTPSeeOther", ".send_header")),
    ),
    ("open_redirect_js", "javascript"): (
        (False, (".redirect", "writeHead", "location", "window.open")),
    ),
    ("ssti", "python"): (
        (False, ("render_template_string", ".format", "Template", "from_string")),
    ),
    ("xss", "python"): ((False, ("return", "+=", "Markup", "mark_safe", "write")), (False, ("<",))),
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
_Rule = tuple[str, float, "Matcher | SecretMatcher", bool, _Req]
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
for _name, _w, _langs, _matcher, _needs_str, _req in EXTRA_RULES:
    for _lang in _langs:
        _SIGNALS[_lang].append((_name, _w, _matcher, _needs_str, _req))
    _SEV[_name] = _w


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


# The leading lookahead lets the engine skip to candidate characters (2.5x faster than without).
_BRANCH_RE = re.compile(
    r"(?=[iefwcm&|ao])(?:\b(?:if|elif|for|while|case|catch|except|match|and|or)\b|&&|\|\|)"
)
# Methods of builtin types: `x.get()` on an unknown `x` says nothing about project code.
_COMMON_METHODS = frozenset(
    m
    for t in (list, str, dict, set, frozenset, bytes, bytearray, int, float, tuple, object)
    for m in dir(t)
    if not m.startswith("_")
)
# What follows `x` when the source may give it a type: `x: T`, `x = [new] mod.Foo(`.
_TYPED_RE = re.compile(
    r"[ \t]*(?:\??:(?![:=])[ \t]*[\w\"'\[({]|:?=[ \t]*(?:new[ \t]+)?(?:\w+\.)*[A-Z]\w*[ \t]*\()"
)
# Go/Java/Rust/C++ (no scope scan): any `x =` / `x :=`, with the class when it is a constructor.
_ASSIGN_RE = re.compile(r"[ \t]*:?=(?![=>])[ \t]*(?:(?:new[ \t]+)?([A-Z]\w*)[ \t]*[({])?")


# What follows a binding of a name, for every class `scope_scan` could read off it.
_CLASS_TEXT_RE = re.compile(r"""\s*\??(?::=|:|=)((?:\s*new\b)?[\w$.\[\]"'|\s\\]*)""")
_DOTTED_RE = re.compile(r"[\w$]+(?:\.[\w$]+)*")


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
# `flow`: a function value was followed from where it is made to this call site
# `may`: the same, but the site may run any of several: its weight is 1/how many
EXACT, IMPORT, FLOW, MAY, GUESS = "exact", "import", "flow", "may", "guess"
_CONFIDENCE_RANK = {GUESS: 0, MAY: 1, FLOW: 2, IMPORT: 3, EXACT: 4}
# Relation types beyond calls; the call-graph analyses ignore them (see IntentGraph.call_edges).
TOUCHES_SAME_FILE = "TOUCHES_SAME_FILE"
SHARES_SYSCALL_PATTERN = "SHARES_SYSCALL_PATTERN"
DATA_FLOWS_TO = "DATA_FLOWS_TO"
# Removed relation (embedding similarity); stored snapshots may still hold such edges.
_DROPPED_EDGES = frozenset({"SEMANTICALLY_SIMILAR"})
EDGE_TYPES = (
    CALLS,
    REF,
    TOUCHES_SAME_FILE,
    SHARES_SYSCALL_PATTERN,
    DATA_FLOWS_TO,
)


class Use(Enum):
    """Who reads the edges. One inferred from function values, overrides or a library's
    callbacks (`flow`, `may`) is less precise than a proven one, so risk, taint and metrics do
    not read it. Blast radius does: without them it missed most of what really breaks
    (eval/blast)."""

    TESTS = "test selection"
    DEAD = "dead-code liveness"
    VIEW = "graph view, which marks it inferred"
    RISK = "risk scoring"
    BLAST = "blast radius"
    TAINT = "taint and sink paths"
    METRICS = "hotspots, cycles and module metrics"


_TAKES_INFERRED = frozenset({Use.TESTS, Use.DEAD, Use.VIEW, Use.BLAST})


_INFERRED = (FLOW, MAY)


def takes(use: Use, confidence: str) -> bool:
    """Whether `use` reads an edge of this confidence: the one place that decides it."""
    return confidence not in _INFERRED or use in _TAKES_INFERRED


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

    # results computed from this graph (`insight_cache.GraphInsights`); freed with it
    insights: Any = field(default=None, init=False, repr=False, compare=False)
    # calls seen while the tests ran (`recorded_calls.Observed`), if the project has a recording
    observed: Any = field(default=None, init=False, repr=False, compare=False)

    def touch(self) -> None:
        """Invalidate cached indexes/predictions after in-place mutation."""
        self._rev += 1

    @property
    def version_key(self) -> tuple[int, int, int, int]:
        """Changes whenever the graph is mutated (size change or touch())."""
        return (self.uid, len(self.nodes), len(self.edges), self._rev)

    def edges_for(self, use: Use) -> list[GraphEdge]:
        """Every edge `use` may read. A pair holds a second, inferred edge when that says more
        than the proven one (a call, not a reference or a guess): readers of both get it alone."""
        if use not in _TAKES_INFERRED:
            return [e for e in self.edges if takes(use, e.confidence)]
        said = {(e.source, e.target) for e in self.edges if e.confidence in _INFERRED}
        return [
            e for e in self.edges if e.confidence in _INFERRED or (e.source, e.target) not in said
        ]

    def call_edges(
        self, use: Use = Use.BLAST, *, include_guessed: bool = True, refs: bool = True
    ) -> list[GraphEdge]:
        """Edges where the source depends on the target: CALLS, plus REF unless `refs` is False.

        `include_guessed=False` drops guess-confidence edges (blast radius, cycles, hotspots
        and dead code do; test impact keeps them, running a test too many is the safe side).
        A failure travels along calls: where value flow finds the call a handed-around function
        ends in (Python), the blast radius does not read the mere reference as well.
        """
        types = (CALLS, REF) if refs else (CALLS,)
        return [
            e
            for e in self.edges_for(use)
            if e.type in types
            and (include_guessed or e.confidence != GUESS)
            and not (use is Use.BLAST and e.type == REF and self._python(e.source))
        ]

    def _python(self, node_id: str) -> bool:
        node = self.nodes.get(node_id)
        return node is not None and node.file_path.endswith((".py", ".pyi"))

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
            if kind not in _DROPPED_EDGES:
                g.edges.append(GraphEdge(e["source"], e["target"], kind, weight, confidence))
        return g


def _written_bare(source: str, name: str) -> bool:
    """`name` occurs as a whole word written where it could be bound: not called, and not the
    object of an attribute or subscript (`name.x`, `name[0]`) outside an import statement."""
    at = source.find(name)
    while at >= 0:
        end = at + len(name)
        before, after = source[at - 1 : at], source[end : end + 1]
        attribute = before == "." and source[at - 3 : at] != "..."  # `...rest` is a binding
        if not (before.isalnum() or before in ("_", "$") or attribute) and not (
            after.isalnum()
            or after in ("_", "(", "$")
            or (after in (".", "[") and "import" not in source[source.rfind("\n", 0, at) + 1 : at])
        ):
            return True
        at = source.find(name, end)
    return False


# Cheap preselection of value uses; the parse tree (`Scope.values`) decides which are real.
# Possessive (++, ?+) where backtracking can never help: half the time of the plain pattern.
_VALUE_RE = re.compile(r"[(,\[{:=?|&]\s*+((?:[\w$]++\.)?+[\w$]++)(?=\s*(?:[,)\]}:;?|&\n]|$))")


def _values(source: str) -> list[str]:
    """Names (`x`, `a.x`) written where a value goes."""
    # `return x` reads like `= x`: one delimiter class is much faster than an alternation
    return _VALUE_RE.findall(source.replace("return ", "= "))


MAX_POLYMORPHIC = 3  # more targets than this at one name is a guess
_CONSTRUCTED_RE = re.compile(r"(?:new\s+)?([A-Z]\w*)\([^()]*\)")
_INITIALISER = {"python": "__init__", "javascript": "constructor", "typescript": "constructor"}
# Languages where a type name must be imported (or be local) before it means a project class.
_IMPORTED_TYPES = frozenset({"python", "javascript", "typescript"})
_Cands = tuple[list[int], str]  # candidate callee indexes and how they were found
_Ancestor = tuple[str, str, str]  # (file, class, confidence)


class _Resolver:
    """Resolves call and function references to (caller, callee) edges. Never crosses languages."""

    def __init__(self, functions: list[ParsedFunction], tested: Collection[str] = ()) -> None:
        self.functions = functions
        self.tested = tested  # files of the test suite
        self.lang = [_link_lang(f.language) for f in functions]  # C and C++ link as one
        self.by_name: dict[tuple[str, str], list[int]] = {}
        self.by_file_name: dict[tuple[str, str], list[int]] = {}
        self.by_qname: dict[tuple[str, str], list[int]] = {}
        self.bases_file: dict[tuple[str, str, str], list[str]] = {}
        self.methods: dict[tuple[str, str, str], list[int]] = {}  # (language, class, name)
        self.class_names: set[tuple[str, str]] = set()  # (language, class)
        self.classes: set[tuple[str, str]] = set()  # (file, class) with a method there
        self.class_files: dict[tuple[str, str], set[str]] = {}  # (language, class) -> files
        by_file: dict[str, list[int]] = {}
        for i, (f, lang) in enumerate(zip(functions, self.lang, strict=True)):
            self.by_name.setdefault((lang, f.function_name), []).append(i)
            self.by_file_name.setdefault((f.file_path, f.function_name), []).append(i)
            self.by_qname.setdefault((lang, f.qualified_name), []).append(i)
            by_file.setdefault(f.file_path, []).append(i)
            if f.class_name:
                self.class_names.add((lang, f.class_name))
                self.methods.setdefault((lang, f.class_name, f.function_name), []).append(i)
                self.classes.add((f.file_path, f.class_name))
                self.class_files.setdefault((lang, f.class_name), set()).add(f.file_path)
            if f.class_bases:
                self.bases_file[(f.file_path, lang, f.class_name)] = f.class_bases
        self.modules = ModuleIndex(by_file)
        self.segs = self.modules.segs
        self.parent: dict[int, int] = {}  # innermost function lexically enclosing another
        self.children: dict[int, list[tuple[int, int]]] = {}
        for idxs in by_file.values():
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
        self.imports = {f.file_path: f.imports for f in functions}
        self.mros: dict[tuple[str, str, str], list[_Ancestor]] = {}
        self.scopes: dict[int, Scope] = {}
        self._shared: dict[tuple[str, str], int] = {}
        self.edges: dict[tuple[int, int], tuple[str, float, str]] = {}
        self.out: dict[int, dict[int, tuple[str, float, str]]] = {}  # the same, by caller
        # kept apart: an inferred link never displaces a proven one, which more consumers read
        self.inferred: dict[tuple[int, int], tuple[str, float, str]] = {}
        self._overrides: dict[int, tuple[list[int], set[str]]] = {}  # + files read for them
        self.reads: dict[str, set[str]] = {}  # dependency graph for `ResolveCache.save`
        self.tracking = False  # record dependencies, for `ResolveCache`
        self.seen: set[str] = set()  # what the node being worked for depends on
        self.log: list[list[Any]] | None = None  # link calls of the function being resolved
        self._subclasses: dict[tuple[str, str], list[tuple[str, str]]] = {}
        self.js: JSFlow | None = None  # built on the first JS/TS function resolved
        self._extends: dict[str, list[tuple[str, str]]] | None = None  # base name -> classes
        self.module_vars = {f.file_path: f.module_vars for f in functions}
        self.value_refs = {f.file_path: f.value_refs for f in functions}
        # classes without methods still take part in every MRO; file level, so once a file
        for f in {f.file_path: f for f in functions}.values():
            lang = _link_lang(f.language)
            for cls, bases in f.bare_classes.items():
                self.class_names.add((lang, cls))
                self.classes.add((f.file_path, cls))
                self.class_files.setdefault((lang, cls), set()).add(f.file_path)
                if bases:
                    self.bases_file[(f.file_path, lang, cls)] = bases

    # ── dependencies (only with a cache) ────────────────
    def note(self, key: str) -> None:
        self.seen.add(key)

    def reading(self, node: str) -> set[str]:
        """Note that the current node depends on `node` (the name of a memoised fact), then
        work on its behalf; returns what to restore `seen` to. Callers enter before looking
        at the memo, so a hit records the dependency too."""
        previous = self.seen
        previous.add(node)  # a self-loop is harmless to `ResolveCache.dependants`
        seen = self.reads.get(node)
        if seen is None:
            seen = self.reads[node] = set()
        self.seen = seen
        return previous

    def track(self) -> None:
        """Record from here on which names every lookup asks for."""
        self.tracking = True
        names, files = Keys("?N "), Keys("?F ")  # (language or file, [class,] name); a path
        self.by_name = Tracked(self.by_name, self, names)
        self.by_file_name = Tracked(self.by_file_name, self, names)
        self.by_qname = Tracked(self.by_qname, self, names)
        self.methods = Tracked(self.methods, self, names)
        self.class_files = Tracked(self.class_files, self, names)
        self.bases_file = Tracked(self.bases_file, self, names)
        self.class_names = TrackedSet(self.class_names, self, names)
        self.classes = TrackedSet(self.classes, self, names)
        self.imports = Tracked(self.imports, self, files)
        self.module_vars = Tracked(self.module_vars, self, files)
        self.value_refs = Tracked(self.value_refs, self, files)
        find, parts = self.modules.files, re.compile(r"[./:\\]+")
        modules: dict[str, list[str]] = {}

        def tracked_files(spec: str, lang: str, origin: str) -> set[str]:
            keys = modules.get(spec)
            if keys is None:
                keys = modules[spec] = [f"?M {part}" for part in parts.split(spec)]
            self.seen.update(keys)
            return find(spec, lang, origin)

        self.modules.files = tracked_files  # type: ignore[assignment,method-assign]

    # ── lookups ─────────────────────────────────────────
    def scope(self, i: int) -> Scope:
        if i not in self.scopes:
            self.scopes[i] = scan_scope(self.functions[i], self.children.get(i, ()))
        return self.scopes[i]

    def names(self, i: int, name: str) -> Scope | None:
        """Scope of `i` if `name` could be bound there (written other than `name(` / `.name`)."""
        return self.scope(i) if _written_bare(self.functions[i].source_text, name) else None

    def binds(self, i: int, name: str) -> bool:
        """`name` is a parameter or local variable of function `i`."""
        scope = self.names(i, name)
        return scope is not None and name in scope.bound

    def shared(self, origin: str, path: str) -> int:
        """Leading directories `path` shares with the file `origin`."""
        key = (origin, path)
        if (n := self._shared.get(key)) is None:
            n = 0
            for a, b in zip(self.segs[origin][1], self.segs[path][1], strict=False):
                if a != b:
                    break
                n += 1
            self._shared[key] = n
        return n

    def nearest(self, i: int, idxs: list[int]) -> list[int]:
        """Of same-named candidates, those sharing the longest directory prefix with caller `i`
        (`svc1/app/main.py` importing `app.utils` means svc1's, not svc2's)."""
        if len(idxs) < 2:
            return idxs
        here = self.functions[i].file_path
        score = {j: self.shared(here, self.functions[j].file_path) for j in idxs}
        best = max(score.values())
        return [j for j in idxs if score[j] == best]

    def in_module(self, i: int, idxs: list[int], module: str) -> list[int]:
        """Top-level candidates whose file or directory is the dotted `module`."""
        if not idxs:
            return []
        files = self.modules.files(module, self.lang[i], self.functions[i].file_path)
        return self.nearest(
            i, [j for j in idxs if self.functions[j].file_path in files and j not in self.parent]
        )

    def attributes(self, i: int, idxs: list[int], module: str) -> list[int]:
        """Candidates that `module.name` can mean. A module's attribute is never a method in
        Python or Go; elsewhere (a default-exported instance) only if it has no free function."""
        hit = self.in_module(i, idxs, module)
        free = [j for j in hit if not self.functions[j].class_name]
        return free if free or self.lang[i] in ("python", "go") else hit

    def resolve_class(
        self, lang: str, path: str, cls: str, base: bool = False
    ) -> tuple[str, list[str], str]:
        """The class `cls` (maybe `mod.Cls`) as written in file `path`: (name, files, confidence).
        Imports decide; a choice made only by directory distance is a guess. A `base` class
        nothing imports is still looked up project-wide, as a guess."""
        module, _, short = cls.rpartition(".")
        if not module and (path, short) in self.classes:
            return short, [path], EXACT
        imports = self.imports[path]
        target = imports.get(module) or imports.get(module.split(".")[0] if module else short)
        if target is not None:
            mod, real = target, short
            if module and module not in imports:  # `import pkg`, `pkg.sub.Cls`
                mod = target + module[len(module.split(".")[0]) :]
            if not module and "." in target:
                mod, real = split_target(target)
            found = self.class_files.get((lang, real), set())
            home = self.modules.files(mod, lang, path)
            if inside := found & home:
                return real, *self.closest(path, inside)
            # a project module that only re-exports it; an external module matches nothing
            return (real, *self.closest(path, found)) if home else (real, [], IMPORT)
        found = self.class_files.get((lang, short), set())
        if lang in _IMPORTED_TYPES:  # otherwise only `from mod import *` can bring it in
            stars = [m for k, m in imports.items() if k[:1] == "*"]
            starred = {
                p for p in found if any(p in self.modules.files(m, lang, path) for m in stars)
            }
            if base and not starred:
                files = self.closest(path, found)[0]
                # `import pkg` and a base inside pkg: `pkg.Base`, which parsers may shorten
                packages = [
                    p.rsplit("/", 1)[0] + "/"
                    for m in imports.values()
                    for p in self.modules.files(m, lang, path)
                    if p.endswith("/__init__.py")
                ]
                named = len(found) == 1 and any(files[0].startswith(p) for p in packages)
                return short, files, IMPORT if named else GUESS
            found = starred
        return short, *self.closest(path, found)

    def closest(self, origin: str, paths: set[str]) -> tuple[list[str], str]:
        """The files nearest to `origin`, a guess when distance had to choose."""
        if not paths:
            return [], IMPORT
        best = max(self.shared(origin, p) for p in paths)
        picked = sorted(p for p in paths if self.shared(origin, p) == best)
        return picked, IMPORT if len(paths) == 1 else GUESS

    def members(self, lang: str, cls: str, name: str, files: list[str]) -> list[int]:
        """Methods `cls.name` defined in `files`."""
        return [
            j
            for j in self.methods.get((lang, cls, name), [])
            if self.functions[j].file_path in files
        ]

    def mro(self, lang: str, path: str, cls: str) -> list[_Ancestor]:
        """Ancestors of class `cls` of file `path` in method resolution order (C3 over the
        bases that resolve). After a base that does not resolve, or a guessed one, nothing
        is certain any more: the confidence of everything inherited drops accordingly."""
        key = (lang, path, cls)
        previous = self.reading(f"m{key}") if self.tracking else self.seen
        if key not in self.mros:
            worst = [EXACT]
            memo: dict[tuple[str, str], list[tuple[str, str]]] = {}

            def linear(node: tuple[str, str], active: frozenset[tuple[str, str]]) -> list[Any]:
                if node in memo:
                    return memo[node]
                where, name = node
                parents = []
                for written in self.bases_file.get((where, lang, name), []):
                    written = written.split("[")[0].split("<")[0].split("(")[0].strip()
                    if written == "object":
                        continue
                    real, files, conf = self.resolve_class(lang, where, written, base=True)
                    if not files:
                        conf = IMPORT  # could define anything: what follows is not exact
                    worst[0] = min(worst[0], conf, key=_CONFIDENCE_RANK.__getitem__)
                    parents += [(p, real) for p in files if (p, real) not in active | {node}]
                orders = [linear(p, active | {node}) for p in parents]
                memo[node] = [node, *c3_merge(orders, parents)]
                return memo[node]

            order = linear((path, cls), frozenset())[1:]
            self.mros[key] = [(p, name, worst[0]) for p, name in order]
        if self.tracking:
            self.seen = previous
        return self.mros[key]

    def inherited(self, lang: str, name: str, path: str, cls: str) -> _Cands:
        """The first `name` up the method resolution order of class `cls` of file `path`."""
        for where, ancestor, conf in self.mro(lang, path, cls):
            if found := self.members(lang, ancestor, name, [where]):
                return found, conf
        return [], EXACT

    def method(self, i: int, cls: str, name: str) -> _Cands:
        """`cls.name` as seen from caller `i`, where `cls` names a class (maybe `mod.Cls`)."""
        lang = self.lang[i]
        real, files, conf = self.resolve_class(lang, self.functions[i].file_path, cls)
        if found := self.visible(i, self.members(lang, real, name, files)):
            return found, conf
        for path in files:
            found, up = self.inherited(lang, name, path, real)
            if found := self.visible(i, found):
                return found, min(conf, up, key=_CONFIDENCE_RANK.__getitem__)
        return [], conf

    def visible(self, i: int, cands: list[int]) -> list[int]:
        """Drop methods of classes defined inside a function that `i` is not part of."""
        around = {i}
        at = i
        while (up := self.parent.get(at)) is not None:
            around.add(up)
            at = up
        return [
            j
            for j in cands
            if not self.functions[j].class_name
            or self.parent.get(j) is None
            or self.parent[j] in around
        ]

    def could_supply(self, i: int, recv: str, name: str) -> bool:
        """Some class written after `recv :` / `recv =` (in `i` or a function around it) has a
        method `name`. A superset of what the parse tree can call `recv`'s type: if not, typing
        `recv` cannot produce an edge, so the parse is skipped."""
        at: int | None = i
        while at is not None:
            source = self.functions[at].source_text
            start = source.find(recv)
            while start >= 0:
                if m := _CLASS_TEXT_RE.match(source, start + len(recv)):
                    for cls in _DOTTED_RE.findall(m.group(1)):
                        if self.method(i, cls, name)[0]:
                            return True
                start = source.find(recv, start + len(recv))
            at = self.parent.get(at)
        return False

    def receiver_type(self, i: int, recv: str, wanted: str | None = None) -> str:
        """Class of the variable `recv`, only when all its bindings agree on one. With `wanted`
        the caller only cares about a class that has that method."""
        f = self.functions[i]
        if f.language not in _IMPORTED_TYPES:
            kinds: set[str] = set()
            at = f.source_text.find(recv)
            while at >= 0:
                before = f.source_text[at - 1 : at]
                word = not (before.isalnum() or before in ("_", "."))
                if word and (m := _ASSIGN_RE.match(f.source_text, at + len(recv))):
                    kinds.add(m.group(1) or "")
                at = f.source_text.find(recv, at + len(recv))
            return kinds.pop() if len(kinds) == 1 else ""
        scope_of: int | None = i
        while scope_of is not None:
            if _after_word(self.functions[scope_of].source_text, recv, _TYPED_RE):
                break
            scope_of = self.parent.get(scope_of)
        if scope_of is None:  # nothing reads like `recv: T` or `recv = Foo(`: no need to parse
            return ""
        if wanted is not None and not self.could_supply(i, recv, wanted):
            return ""
        at_fn: int | None = i
        while at_fn is not None and recv not in self.scope(at_fn).bound:
            at_fn = self.parent.get(at_fn)  # closure variable
        return "" if at_fn is None else self.scope(at_fn).type_of(recv)

    def exactly(self, i: int, recv: str) -> bool:
        """`recv` is `Foo()` or only ever bound to one: exactly a Foo, never a subclass."""
        if _CONSTRUCTED_RE.fullmatch(recv):
            return True
        if not recv.isidentifier() or self.functions[i].language != "python":
            return False
        at: int | None = i
        while at is not None:
            if _after_word(self.functions[at].source_text, recv, _TYPED_RE):
                return self.scope(at).constructed(recv)
            at = self.parent.get(at)
        return False

    # ── resolution ──────────────────────────────────────
    def on_self(self, i: int, name: str, recv: str) -> _Cands:
        """`self.name` / `super().name`: same class, else a base. Never an unrelated class."""
        f = self.functions[i]
        lang = self.lang[i]
        same_cls = self.methods.get((lang, f.class_name, name), [])
        local = [j for j in same_cls if self.functions[j].file_path == f.file_path]
        if f.language in _IMPORTED_TYPES:
            same_cls = local  # a same-named class in another file is a different class
        if recv.startswith("super"):
            same_cls = local = []
        if found := local or self.nearest(i, same_cls):
            return found, EXACT
        if f.class_name:
            return self.inherited(lang, name, f.file_path, f.class_name)
        return [], EXACT

    def bare(self, i: int, name: str, elsewhere: bool = False) -> tuple[list[int], str] | None:
        """A plain `name` in caller `i` resolved by lexical scope: nested defs of the enclosing
        functions, then the module. None when nothing there binds it (look at imports);
        `elsewhere` says a target outside the file exists, which a local variable would hide."""
        f = self.functions[i]
        same = self.by_file_name.get((f.file_path, name), [])
        method_lang = self.lang[i] in ("java", "cpp", "rust")
        # an unqualified call is a method of the class first
        own = self.on_self(i, name, "this") if method_lang and f.class_name else None
        if own and own[0]:
            return own
        if not same and not elsewhere:
            return None  # nothing to find or to hide: skip the scope walk
        at: int | None = i
        while at is not None:
            if nested := [j for j in same if self.parent.get(j) == at]:
                return nested, EXACT
            if scope := self.names(at, name):
                if name in scope.imported:
                    return None  # a function-local import: resolve it like any import
                if name in scope.bound:
                    return [], EXACT  # a parameter or local shadows everything outside
            at = self.parent.get(at)
        free = [j for j in same if j not in self.parent and not self.functions[j].class_name]
        return (free, EXACT) if free else None

    def imported(self, i: int, name: str) -> _Cands:
        """`name` bound by `from mod import name` / `import x from mod`."""
        f = self.functions[i]
        target = f.imports[name]
        mod, real = split_target(target)
        hit = self.attributes(i, self.by_name.get((self.lang[i], real), []), mod) if mod else []
        return hit or self.attributes(i, self.by_name.get((self.lang[i], name), []), target), IMPORT

    def plain(self, i: int, name: str) -> _Cands:
        """Callee(s) of a call without receiver."""
        f = self.functions[i]
        outside = self.imported(i, name) if name in f.imports else self.global_pool(i, name)
        local = self.bare(i, name, elsewhere=bool(outside[0]))
        return outside if local is None else local

    def global_pool(self, i: int, name: str) -> _Cands:
        """Project-wide candidates for a bare name that is neither local nor imported."""
        f = self.functions[i]
        lang = self.lang[i]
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
        # java/cpp/rust: a free function is visible through a header or `use`; a method of a
        # class that is neither ours nor a base of ours is not
        free = all(not self.functions[j].class_name for j in pool)
        return pool, IMPORT if free else GUESS

    def qualified(self, i: int, name: str, recv: str) -> _Cands | None:
        """`recv.name` when `recv` is a class, module or imported symbol; else None."""
        f = self.functions[i]
        lang = self.lang[i]
        head = recv.split(".")[0]
        if q := self.by_qname.get((lang, f"{recv}.{name}")):  # Foo.bar, Foo a project class
            if local := [j for j in q if self.functions[j].file_path == f.file_path]:
                return local, EXACT
            found = self.method(i, recv, name)
            if found[0] or lang in _IMPORTED_TYPES:
                return found
            return self.nearest(i, q), IMPORT if len(q) == 1 else GUESS
        target = f.imports.get(recv) or f.imports.get(head)
        if target is None:
            return None
        cands_all = self.by_name.get((lang, name), [])  # module alias or imported symbol
        python = lang == "python"
        mod = f.imports.get(recv) or target
        if python and recv not in f.imports:
            mod = target + recv[len(head) :]  # `pkg.sub`, not just `pkg`
        if self.in_module(i, cands_all, mod):  # `recv` names a module
            hit = self.attributes(i, cands_all, mod)
        elif python and recv not in f.imports:
            hit = []  # some object reached from a module: its type decides, never its name
        else:  # a symbol of one: an instance or a class, whose methods are fair
            hit = self.in_module(i, cands_all, split_target(f.imports.get(recv) or target)[0])
            if python:  # an object's attribute is never its module's function
                hit = [j for j in hit if self.functions[j].class_name]
        return hit, IMPORT  # external module: nothing to link

    def on_receiver(self, i: int, name: str, recv: str) -> tuple[list[int], str, float]:
        """(callees, confidence, weight) for `recv.name()`."""
        lang = self.lang[i]
        if found := self.qualified(i, name, recv):
            return *found, 1.0
        cands_all = self.by_name.get((lang, name), [])
        guessable = len(cands_all) == 1 and name not in _COMMON_METHODS
        if made := _CONSTRUCTED_RE.fullmatch(recv):  # Foo().bar()
            cls = made.group(1)
        elif recv.isidentifier():  # any known type blocks a guess; else only one with `name` counts
            cls = self.receiver_type(i, recv, None if guessable else name)
        else:
            cls = ""
        if cls:
            return *self.method(i, cls, name), 1.0  # a known type never falls back to a guess
        if not guessable:
            return [], GUESS, 0.0
        return cands_all, GUESS, 0.5

    def link(
        self, i: int, cands: list[int], conf: str, kind: str = CALLS, weight: float = 1.0
    ) -> None:
        cands = [j for j in cands if j != i]
        if not cands or len(cands) > MAX_AMBIGUOUS:
            return
        if self.log is not None:
            self.log.append([[self.functions[j].id for j in cands], conf, kind, weight])
        if len(cands) > 1:
            fns = [self.functions[j] for j in cands]
            same = len({(f.file_path, f.qualified_name) for f in fns}) == 1
            accessor = any(d.endswith((".setter", ".deleter")) for f in fns for d in f.decorators)
            if fns[0].language == "python" and same and not accessor and conf not in _INFERRED:
                # `if a: def f(): .. else: def f(): ..` runs one of them, which is no guess
                for j in cands:
                    self.link(i, [j], MAY, kind, weight / len(cands))
            conf, weight = GUESS, weight / len(cands)

        def rank(kind: str, conf: str, weight: float) -> tuple[bool, bool, int, float]:
            # a proven call beats a mere reference, however sure the reference is
            return conf != GUESS, kind == CALLS, _CONFIDENCE_RANK[conf], weight

        new = rank(kind, conf, weight)
        for j in cands:
            held = self.inferred if conf in _INFERRED else self.edges
            old = held.get((i, j))
            if old is None or new > rank(old[0], old[2], old[1]):
                held[(i, j)] = (kind, weight, conf)
                if held is self.edges:
                    self.out.setdefault(i, {})[j] = (kind, weight, conf)

    def overrides(self, j: int) -> tuple[list[int], set[str]]:
        """Subclass methods that run when abstract method `j` is called (`j` itself has no
        body), and the files whose bodies say so."""
        previous = self.reading(f"o{self.functions[j].id}") if self.tracking else self.seen
        if j not in self._overrides:
            f = self.functions[j]
            found: list[int] = []
            read = {f.id}
            if f.language == "python" and f.class_name and is_stub(f):
                lang = self.lang[j]
                if self.tracking:  # a subclass that overrides it defines this name
                    self.note(f"?N {f.function_name}")
                    self.note(f"?N {f.class_name}")
                for path, cls in sorted(self.subclasses(f.file_path, f.class_name)):
                    methods = self.members(lang, cls, f.function_name, [path])
                    read |= {self.functions[k].id for k in methods}
                    found += [k for k in methods if not is_stub(self.functions[k])]
            self._overrides[j] = (found, read)
        if self.tracking:
            self.seen = previous
        return self._overrides[j]

    def subclasses(self, path: str, cls: str) -> list[tuple[str, str]]:
        """(file, class) of every Python class that has `cls` of `path` as a certain ancestor."""
        if (path, cls) in self._subclasses:
            return self._subclasses[(path, cls)]
        previous, self.seen = self.seen, set()  # no one function's lookups
        if self._extends is None:
            self._extends = {}
            for (where, lang, name), bases in self.bases_file.items():
                if lang != "python" or (where, name) not in self.classes:
                    continue
                imports = self.imports[where]
                for written in bases:
                    short = written.split("[")[0].split("(")[0].strip().rpartition(".")[2]
                    # as written, and under its own name when imported `as` another
                    for base in {short, split_target(imports.get(short, short))[1]}:
                        self._extends.setdefault(base, []).append((where, name))
        # whatever extends a class of this name, directly or not; its real ancestors decide
        todo, named = [cls], {cls}
        reached: dict[tuple[str, str], None] = {}
        while todo:
            for sub in self._extends.get(todo.pop(), ()):
                reached[sub] = None
                if sub[1] not in named:
                    named.add(sub[1])
                    todo.append(sub[1])
        found = self._subclasses[(path, cls)] = [
            sub
            for sub in reached
            if any(
                (where, name) == (path, cls) and conf != GUESS
                for where, name, conf in self.mro("python", *sub)
            )
        ]
        self.seen = previous
        return found

    def dispatch(self, i: int, cands: list[int], kind: str = CALLS) -> None:
        """Link what calling an abstract candidate really runs: every override of it."""
        for j in cands:
            found, read = self.overrides(j)
            self.reads.setdefault(f"L{self.functions[i].id}", set()).update(read)
            for k in self.visible(i, found):
                self.link(i, [k], IMPORT, kind=kind)

    def typed_link(
        self,
        i: int,
        cands: list[int],
        kind: str,
        declared: bool = True,
        virtual: bool = True,
        flow: bool = False,
    ) -> None:
        """An edge type propagation proved: the receiver's class is inferred, so never exact."""
        cands = self.visible(i, cands)
        self.reads.setdefault(f"L{self.functions[i].id}", set()).update(
            self.functions[j].id for j in cands
        )
        linked = cands if declared else [j for j in cands if not is_stub(self.functions[j])]
        if flow:
            for j in linked:
                self.link(i, [j], MAY, kind=kind, weight=1 / max(len(linked), 2))
        else:
            self.link(i, linked, IMPORT, kind=kind)
        if virtual:  # not for `Foo()`, which is exactly a Foo
            self.dispatch(i, cands, kind)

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
        if (self.lang[i], f.imports.get(name, name).rsplit(".", 1)[-1]) not in self.class_names:
            return
        cands, conf = self.method(i, cls, init)
        if len(cands) != 1:
            return
        # a local name hides the class, unless it is this very class defined here
        if self.parent.get(cands[0]) == i or not (recv == "" and self.binds(i, name)):
            self.link(i, cands, conf)

    def js_calls(self, i: int) -> set[str]:
        """Link what JS/TS value flow proves unit `i` runs; returns the names it settles."""
        if self.js is None:
            indexes = [k for k, f in enumerate(self.functions) if f.language in _JS]
            self.js = JSFlow(self.functions, indexes)
        proven, loose = self.js.targets(i), self.js.by_name(i)
        for found in proven.values():
            if len(found) > MAX_POLYMORPHIC:
                self.link(i, sorted(found), GUESS)
                continue
            for j in sorted(found):  # each was seen to flow here: a polymorphic site, not a guess
                here = self.functions[j].file_path == self.functions[i].file_path
                self.link(i, [j], EXACT if here and len(found) == 1 else IMPORT)
        for found in loose.values():  # a member name only one project function is stored under
            self.link(i, sorted(found), IMPORT)
        return proven.keys() | loose.keys()

    def calls(self, i: int) -> None:
        f = self.functions[i]
        settled = self.js_calls(i) if f.language in _JS else ()
        for name, recv in f.call_refs or [[c, ""] for c in f.calls]:
            if name in settled:
                continue
            self.constructs(i, name, recv)
            cands_all = self.by_name.get((self.lang[i], name), [])
            if not cands_all and (recv or name not in f.imports):
                continue
            if recv in _SELF_RECV:
                found, conf = self.on_self(i, name, recv)
                self.link(i, found, conf)
                if not recv.startswith("super"):
                    self.dispatch(i, found)
            elif recv == "new":
                made = [j for j in cands_all if self.functions[j].class_name == name]
                local = [j for j in made if self.functions[j].file_path == f.file_path]
                self.link(i, local or self.nearest(i, made), EXACT if local else IMPORT)
            elif recv:
                cands, conf, weight = self.on_receiver(i, name, recv)
                self.link(i, cands, conf, weight=weight)
                if conf != GUESS and not self.exactly(i, recv):
                    self.dispatch(i, cands)
            else:
                self.link(i, *self.plain(i, name))

    def references(self, i: int) -> None:
        """REF edges for functions used as values. Only names that resolve through scope,
        imports, the own class or a known type: a reference is never guessed."""
        f = self.functions[i]
        lang = self.lang[i]
        wanted: dict[tuple[str, str], _Cands] = {}
        for ref in dict.fromkeys(_values(f.source_text or "")):
            base, _, name = ref.rpartition(".")
            if (lang, name) not in self.by_name:
                continue
            if base in _SELF_RECV:
                found: _Cands | None = self.on_self(i, name, base)
            elif base:
                found = self.qualified(i, name, base)
                if found is None and (cls := self.receiver_type(i, base, name)):
                    found = self.method(i, cls, name)
            elif name in f.imports and (f.file_path, name) not in self.by_file_name:
                found = self.imported(i, name)
            else:
                found = self.bare(i, name)
            if found and found[0]:
                wanted[(base, name)] = found
        if not wanted:
            return
        values = self.scope(i).values  # no comments, strings, object keys or nested bodies
        for (base, name), (cands, conf) in wanted.items():
            if (base, name) not in values or (not base and self.binds(i, name)):
                continue
            self.link(i, cands, conf, kind=REF)

    def resolve(
        self, cache_dir: Path | None = None, memory: dict[str, Any] | None = None
    ) -> dict[tuple[int, int], tuple[str, float, str]]:
        """(caller index, callee index) -> (edge type, weight, confidence). With `cache_dir` or
        `memory`, functions whose links cannot have changed are replayed instead of resolved."""
        cache = None
        if cache_dir or memory is not None:
            cache = ResolveCache(cache_dir, self.functions, memory)
        js = [i for i, f in enumerate(self.functions) if f.language in _JS]
        if cache and js:
            root = os.path.commonpath([os.path.dirname(self.functions[i].file_path) for i in js])
            if (stamp := program_stamp(root)) != cache.js_stamp:
                self.js = JSFlow(self.functions, js)
                cache.refresh_js(stamp, {self.functions[i].id: self.js.digest(i) for i in js})
        if cache and cache.stale:
            self.track()
        ids = {f.id: i for i, f in enumerate(self.functions)} if cache else {}

        def run(i: int, phase: int, work: Callable[[int], None]) -> None:
            if cache is None:
                work(i)
            elif (links := cache.get(self.functions[i], phase)) is not None:
                for cands, conf, kind, weight in links:
                    self.link(i, [ids[c] for c in cands], conf, kind=kind, weight=weight)
            else:
                self.log = []
                self.seen = self.reads.setdefault(f"L{self.functions[i].id}", set())
                work(i)
                cache.put(self.functions[i], phase, self.log)
                self.log = None

        def names(i: int) -> None:
            around: set[str] = set()
            at = i  # closure variables are read from the functions around
            while (up := self.parent.get(at)) is not None:
                around.add(self.functions[up].id)
                at = up
            if around:
                self.reads.setdefault(f"L{self.functions[i].id}", set()).update(around)
            self.calls(i)
            if self.functions[i].source_text:
                self.references(i)

        for i in range(len(self.functions)):
            run(i, 0, names)
        flow: TypeFlow | None = None  # after the name pass: it skips what that already settled

        def typing() -> TypeFlow:
            nonlocal flow
            flow = flow or TypeFlow(self)
            return flow

        def types(i: int) -> None:
            typing().run(i)

        python = [i for i, f in enumerate(self.functions) if f.language == "python"]
        for i in python:
            if self.functions[i].source_text:
                run(i, 1, types)
        self.value_flow(python, cache, typing)
        if cache:
            cache.save(self.reads)
        return self.edges

    def value_flow(
        self, python: list[int], cache: ResolveCache | None, typing: Callable[[], TypeFlow]
    ) -> None:
        """Link the calls of function values. Each function's facts are cached like its links;
        while none of them changes, neither does the solution, and it is replayed."""
        extractor: Extractor | None = None

        def extract(i: int) -> Facts:
            nonlocal extractor
            extractor = extractor or Extractor(typing())
            if cache:
                self.seen = self.reads.setdefault(f"L{self.functions[i].id}", set())
            return extractor.facts(i) if self.functions[i].source_text else []

        order = [self.functions[i].id for i in python]
        ids = {f.id: i for i, f in enumerate(self.functions)}
        if cache is None:
            found = solve({self.functions[i].id: extract(i) for i in python}, order)
        elif moved := cache.flow_facts(self.functions, python, extract, inert):
            load, changed, state = moved
            found, state = update(load, order, changed, state)
            cache.save_flow(state)
        else:
            found = {}  # nothing a value moves through changed
        for i in python:
            targets = found.get(self.functions[i].id)
            self.log = [] if cache else None
            if targets is None and cache:  # not solved again: its links stand
                for cands, conf, kind, weight in cache.flow_links.get(self.functions[i].id, []):
                    self.link(i, [ids[c] for c in cands], conf, kind=kind, weight=weight)
            for t, n, kind in targets or []:
                self.link(i, [ids[t]], FLOW if n == 1 else MAY, kind=kind, weight=1 / n)
            if cache:
                cache.put(self.functions[i], 2, self.log or [])
            self.log = None


@dataclass
class _FileMemo:
    """One file's per-function analysis, reusable while its function objects are the same."""

    functions: list[ParsedFunction]
    names: list[list[str]]
    sevs: list[list[float]]
    taints: list[dict[str, str]]
    dropped: list[list[str]]
    loc: list[int]
    branches: list[int]
    flows: list[GraphEdge]  # cross-function flows inside the file


@dataclass
class BuildMemo:
    """What one build of a project's graph leaves for the next, so that the next one redoes only
    the files whose functions changed and the call sites whose lookups did."""

    files: dict[str, _FileMemo] = field(default_factory=dict)
    links: dict[str, Any] = field(default_factory=dict)  # `ResolveCache` memory

    def clear(self) -> None:
        """Forget everything: the next build is a full one."""
        self.files.clear()
        self.links.clear()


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
        cache_dir: Path | None = None,
        memo: BuildMemo | None = None,
    ) -> IntentGraph:
        """Build nodes + resolved CALLS edges, fill `called_by`, and score risk.

        ``is_test(file_path)`` marks test/fixture files: their credential literals are fixtures,
        not secrets, so `hardcoded_secret` is dropped there. `memo` carries the last build of the
        same project over: the result is that of a build without it.
        """
        try:
            return self._build(functions, runtime, is_test, cache_dir, memo)
        except BaseException:
            if memo:  # half updated
                memo.clear()
            raise

    def _file_memo(
        self,
        functions: list[ParsedFunction],
        is_test: Callable[[str], bool] | None,
    ) -> _FileMemo:
        """Signals and sizes of one file's functions (all of them when wrappers cross files)."""
        m = _FileMemo(functions, [], [], [], [], [], [], [])
        for fn in functions:
            names, sevs, taint, gone = self._signals(fn)
            if "hardcoded_secret" in names and is_test and is_test(fn.file_path):
                k = names.index("hardcoded_secret")
                del names[k], sevs[k]
            m.names.append(names)
            m.sevs.append(sevs)
            m.taints.append(taint)
            m.dropped.append(gone)
            m.loc.append(fn.end_line - fn.start_line + 1)
            m.branches.append(len(_BRANCH_RE.findall(fn.source_text)) if fn.source_text else 0)
        return m

    def _scan(
        self,
        functions: list[ParsedFunction],
        is_test: Callable[[str], bool] | None,
        memo: BuildMemo | None,
    ) -> list[_FileMemo]:
        """Per-file signals, in the order of `functions`' files; unchanged files are reused."""
        by_file: dict[str, list[ParsedFunction]] = {}
        for fn in functions:
            by_file.setdefault(fn.file_path, []).append(fn)
        cross_file = get_settings().cross_file_taint
        old = memo.files if memo and not cross_file else {}
        out: list[_FileMemo] = []
        for path, fns in by_file.items():
            m = old.get(path)
            if m is None or len(m.functions) != len(fns) or not all(map(is_, m.functions, fns)):
                m = self._file_memo(fns, is_test)
                if not cross_file:
                    m.flows = self._wrapper_sinks(fns, m.names, m.sevs, m.taints, m.dropped)
            out.append(m)
        if memo:
            memo.files = dict(zip(by_file, out, strict=True))
        return out

    def _build(
        self,
        functions: list[ParsedFunction],
        runtime: dict[str, dict[str, Any]] | None,
        is_test: Callable[[str], bool] | None,
        cache_dir: Path | None,
        memo: BuildMemo | None,
    ) -> IntentGraph:
        """`build_graph` without the memo's failure handling."""
        runtime = runtime or {}
        parts = self._scan(functions, is_test, memo)
        # `functions` is grouped by file, so the parts concatenate back into its order
        functions = [fn for m in parts for fn in m.functions]
        n = len(functions)
        graph = IntentGraph()
        loc = np.array([v for m in parts for v in m.loc], np.float32)
        branches = np.array([v for m in parts for v in m.branches], np.float32)
        rt = np.zeros((n, 4), np.float32)
        rt_keys = ("file_access_count", "net_connect_count", "spawn_count", "priv_esc_count")
        # copies: the cross-file passes below add to them
        signal_names = [list(v) for m in parts for v in m.names]
        sev_lists = [list(v) for m in parts for v in m.sevs]
        taints = [dict(v) for m in parts for v in m.taints]
        dropped = [v for m in parts for v in m.dropped]
        if get_settings().cross_file_taint:
            flows = self._wrapper_sinks(functions, signal_names, sev_lists, taints, dropped, True)
        else:
            flows = [e for m in parts for e in m.flows]
        tested: dict[str, bool] = {}
        for i, fn in enumerate(functions):
            in_test = tested.get(fn.file_path)
            if in_test is None:
                in_test = tested[fn.file_path] = bool(is_test and is_test(fn.file_path))
            extra = runtime.get(fn.id) or {}
            if extra:
                rt[i] = [float(extra.get(key, 0) or 0) for key in rt_keys]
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
                    "signals": signal_names[i],
                    **({"taint": taints[i]} if taints[i] else {}),
                    **({"test": True} if in_test else {}),
                    **extra,
                },
            )

        links = memo.links if memo else None
        suite = {p for p in {f.file_path for f in functions} if is_test and is_test(p)}
        resolver = _Resolver(functions, suite)
        resolved = resolver.resolve(cache_dir, links)
        ids = [f.id for f in functions]
        graph.edges = [
            GraphEdge(ids[s], ids[t], kind, w, conf) for (s, t), (kind, w, conf) in resolved.items()
        ]
        for (s, t), (kind, w, conf) in resolver.inferred.items():
            old = resolved.get((s, t))
            if old is None or old[2] == GUESS or (old[0], kind) == (REF, CALLS):
                graph.edges.append(GraphEdge(ids[s], ids[t], kind, w, conf))
        graph.edges += flows
        self._js_wrapper_sinks(functions, graph, resolved, signal_names, sev_lists, taints, dropped)
        callers: list[list[str]] = [[] for _ in range(n)]
        fan_in = np.zeros(n, np.int64)
        fan_out = np.zeros(n, np.int64)
        for (s, t), (_, _, conf) in resolved.items():
            if conf != GUESS:  # proven links only: `resolved` holds no inferred one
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
        return graph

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
        if fn.language == "python" and fn.imports:
            text = unalias(text, fn.imports)
        if not rules or not text:
            return [], [], {}, []
        # Masking only blanks characters, so a literal absent from the raw text is absent from both
        # masked views: rules failing the check there can be dropped before masking at all.
        low = text.lower()
        live = []
        for rule in rules:  # inline: a function call per rule and function is measurable
            for ci, lits in rule[4]:  # every literal group needs a member in the text
                hay = low if ci else text
                for lit in lits:
                    if lit in hay:
                        break
                else:
                    break
            else:
                live.append(rule)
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
        if "js_inner_html" in hits and constant_html_writes(code, nocomment):
            del seen["js_inner_html"]  # fixed markup: no data reaches the DOM
        sinks = [n for n in seen if n in SINKS]
        taint = (
            analyze(fn.language, text, sinks, hits, fn.decorators, fn.sql_consts, fn.imports)
            if sinks
            else {}
        )  # lazy: sinks only
        dropped = [n for n, v in taint.items() if v == "safe"]
        for n in dropped:
            del seen[n], taint[n]  # request-flow sink without attacker-controlled data
        for n, verdict in taint.items():
            if verdict == "constant":
                seen[n] *= CONSTANT_FACTOR
            elif verdict == "unpinned":
                seen[n] *= UNPINNED_FACTOR
        if "dom_xss" in seen:  # same sink, now proven to carry browser input
            seen.pop("js_inner_html", None)
        return list(seen), list(seen.values()), taint, dropped

    @staticmethod
    def _wrapper_sinks(
        functions: list[ParsedFunction],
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
        methods: dict[tuple[str, str], dict[str, Helper]] = defaultdict(dict)
        method_id: dict[tuple[str, str, str], str] = {}
        helper_id: dict[tuple[str, str], str] = {}
        # a method is only worth analysing as a helper when something calls it by that name
        called: set[tuple[str, str, str]] = {
            (path, functions[i].class_name, callee)
            for path, idxs in by_file.items()
            for i in idxs
            if may_hold_request(functions[i].source_text, functions[i].decorators)
            for callee, receiver in functions[i].call_refs
            if receiver in ("self", "cls")
        }
        for path, idxs in by_file.items():
            helpers: dict[str, Helper] = {}
            for i in idxs:
                fn = functions[i]
                if not (dropped[i] and fn.source_text):
                    continue
                if fn.qualified_name == fn.function_name:
                    helpers |= wrapper_sinks(fn.source_text, dropped[i], fn.function_name)
                    helper_id[(path, fn.function_name)] = fn.id
                elif (path, fn.class_name, fn.function_name) in called:  # `self.name(..)`
                    kinds_in = [k for k in dropped[i] if k in _METHOD_SINKS]
                    if not kinds_in:
                        continue
                    found = wrapper_sinks(fn.source_text, kinds_in, fn.function_name)
                    for name, helper in found.items():
                        methods[(path, fn.class_name)][f"self.{name}"] = helper
                        method_id[(path, fn.class_name, f"self.{name}")] = fn.id
            if helpers:
                file_helpers[path] = helpers

        def apply(i: int, kinds: set[str]) -> None:
            for kind in sorted(kinds):
                if kind not in signal_names[i]:
                    signal_names[i].append(kind)
                    sev_lists[i].append(sev[kind])
                taints[i][kind] = "tainted"

        segs: dict[str, list[str]] = {}
        index = ModuleIndex(by_file if cross_file else ())  # only cross-file lookups use it

        def visible(fn: ParsedFunction) -> dict[str, tuple[Helper, str, str]]:
            """Helpers ``fn`` calls: local name -> (helper, home file, real name). Same file
            always; with ``cross_file`` also one explicit `from pkg.mod import helper`."""
            path = fn.file_path
            vis = {k: (h, path, k) for k, h in file_helpers.get(path, {}).items() if k in fn.calls}
            if not cross_file:
                return vis
            for local, target in sorted(fn.imports.items()):
                mod, real = split_target(target)
                if not mod or local not in fn.calls or local in vis:
                    continue
                homes = [
                    p
                    for p, h in file_helpers.items()
                    if p != path
                    and real in h
                    and (
                        p in index.files(mod, "python", path)
                        if mod.startswith(".")
                        else module_match(segs.setdefault(p, file_segs(p)[0]), mod, "python")
                    )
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
                own_methods = {  # recursion is not a new flow, as for module-level helpers
                    n: h
                    for n, h in methods.get((fn.file_path, fn.class_name), {}).items()
                    if n != f"self.{fn.function_name}"
                }
                if (
                    own_methods
                    and any(f"self.{c}" in own_methods for c in fn.calls)
                    and (kinds := wrapper_calls(fn.source_text, fn.decorators, own_methods))
                ):
                    apply(i, kinds)
                    flows += [
                        GraphEdge(fn.id, method_id[(fn.file_path, fn.class_name, n)], DATA_FLOWS_TO)
                        for n, h in own_methods.items()
                        if wrapper_calls(fn.source_text, fn.decorators, {n: h})
                    ]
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

    @staticmethod
    def _js_wrapper_sinks(
        functions: list[ParsedFunction],
        graph: IntentGraph,
        resolved: dict[tuple[int, int], tuple[str, float, str]],
        signal_names: list[list[str]],
        sev_lists: list[list[float]],
        taints: list[dict[str, str]],
        dropped: list[list[str]],
    ) -> None:
        """JS/TS counterpart of `_wrapper_sinks`, over non-guessed call edges: a caller that
        hands request data to a callee whose parameter reaches a sink gets that sink."""
        calls = [
            (s, t)
            for (s, t), (_, _, conf) in resolved.items()
            if conf != GUESS and s != t and functions[s].language in _JS
        ]
        helpers: dict[int, JsHelper] = {}
        for t in {t for _, t in calls}:
            fn = functions[t]
            if not dropped[t] or fn.language not in _JS:
                continue
            code, nocomment = mask_source(fn.source_text, fn.language)
            hits: dict[str, tuple[str, re.Match[str]]] = {}
            for name, _, pat, needs_str, _ in _SIGNALS[fn.language]:
                view = nocomment if needs_str else code
                if name in dropped[t] and name not in hits and (m := pat.search(view)):
                    hits[name] = (view, m)
            if reach := js_wrapper_sinks(fn.source_text, hits):
                helpers[t] = reach
        callers_of: dict[int, list[int]] = defaultdict(list)
        for s, t in calls:
            callers_of[t].append(s)
        analysed: dict[int, JsCaller] = {}
        changed = sorted(helpers)
        for _ in range(3):  # shortcut: helper chains up to 4 calls deep, as for Python
            grown: set[int] = set()
            for t in changed:
                for s in callers_of[t]:
                    caller = analysed.get(s)
                    if caller is None:
                        caller = analysed[s] = JsCaller(functions[s].source_text)
                    fed, reach = caller.feed(functions[t].function_name, helpers[t])
                    for kind in sorted(fed - set(signal_names[s])):
                        signal_names[s].append(kind)
                        sev_lists[s].append(_SEV[kind])
                        taints[s][kind] = "tainted"
                        graph.nodes[functions[s].id].features["taint"] = taints[s]
                    own = helpers.get(s, {})
                    merged = {k: own.get(k, set()) | reach.get(k, set()) for k in {*own, *reach}}
                    if merged != own:
                        helpers[s] = merged
                        grown.add(s)
            if not grown:
                break
            changed = sorted(grown)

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
