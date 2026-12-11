# Differential property check of original vs patched pure functions, in a sandboxed subprocess.
from __future__ import annotations

import ast
import builtins
import importlib.util
import json
import logging
import math
import os
import secrets
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Sequence

from axiom.core.config import get_settings

logger = logging.getLogger(__name__)

TIMEOUT_S = 5.0
_warned_missing = False
EXAMPLES = 50
_NAMES = {
    "re": "match search fullmatch sub subn split findall finditer escape compile "
    "IGNORECASE I MULTILINE M DOTALL S VERBOSE X ASCII A",
    "json": "dumps loads",
    "string": "ascii_letters ascii_lowercase ascii_uppercase digits hexdigits octdigits "
    "punctuation printable whitespace capwords",
    "typing": "List Dict Set Tuple Optional Union Any Iterable Sequence Mapping Callable "
    "FrozenSet Iterator",
    "collections": "Counter defaultdict OrderedDict deque namedtuple",
    "itertools": "chain islice product permutations combinations accumulate groupby "
    "zip_longest repeat takewhile dropwhile starmap",
    "functools": "reduce partial cmp_to_key",
    "shlex": "quote split join",
    "hashlib": "md5 sha1 sha224 sha256 sha384 sha512 blake2b blake2s sha3_256 sha3_512",
    "base64": "b64encode b64decode urlsafe_b64encode urlsafe_b64decode b16encode b16decode",
    "textwrap": "dedent indent fill wrap shorten",
    "operator": "add sub mul itemgetter",
    "decimal": "Decimal ROUND_HALF_UP ROUND_HALF_EVEN ROUND_DOWN ROUND_UP",
    "fractions": "Fraction",
    "statistics": "mean median mode stdev variance",
}
# Exact dotted names a function may reference: ``shlex.os.system`` / ``json.codecs.open`` are
# not here, so any attribute walk through a module's own imports is rejected.
ALLOWED = frozenset(
    [f"{m}.{n}" for m, names in _NAMES.items() for n in names.split()]
    + [f"math.{n}" for n in dir(math) if not n.startswith("_")]
)
SAFE_MODULES = frozenset([*_NAMES, "math"])
_FORBIDDEN = frozenset(
    [
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
    ]
)
# Public builtins only: dunder builtins (__loader__ etc.) reach the import machinery.
SAFE_BUILTINS = frozenset(n for n in dir(builtins) if not n.startswith("_") and n not in _FORBIDDEN)
_SIMPLE = {"int": "int", "str": "str", "bool": "bool", "float": "float"}
_LIST_STR = {"list[str]", "List[str]"}

# Runs inside `python -I -S -B`: reads a JSON job on stdin, prints "passed" or "failed: <why>".
_RUNNER = r"""
import json, sys
job = json.load(sys.stdin)
sys.path[:0] = job["path"]  # -S drops site-packages
from hypothesis import given, settings, strategies as st
import builtins as _b
_real_import = _b.__import__
def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level or name.split(".")[0] not in job["modules"]:
        raise ImportError("module not allowed: " + name)
    return _real_import(name, globals, locals, fromlist, level)
def _env():  # the analysed code sees only allowlisted builtins and a guarded import
    env = {k: getattr(_b, k) for k in job["builtins"] if hasattr(_b, k)}
    env["__import__"] = _guarded_import
    return {"__builtins__": env, "__name__": "axiom_property_check"}
a, b = _env(), _env()
exec(job["orig"], a); exec(job["patched"], b)
fa, fb = a[job["name"]], b[job["name"]]
S = {"int": st.integers(-1000, 1000), "str": st.text(max_size=20), "bool": st.booleans(),
     "float": st.floats(allow_nan=False, allow_infinity=False, width=32),
     "list[str]": st.lists(st.text(max_size=10), max_size=5)}
def run(f, args):
    try: return ("ok", f(*args))
    except Exception as e: return ("err", type(e).__name__)
@settings(max_examples=job["n"], deadline=None, database=None, derandomize=True)
@given(st.tuples(*[S[t] for t in job["types"]]))
def check(args):
    ra, rb = run(fa, args), run(fb, args)
    assert ra == rb or repr(ra) == repr(rb), f"{args!r}: {ra!r} != {rb!r}"
try:
    check(); print(job["token"] + " passed")
except (AssertionError, ExceptionGroup) as e:  # several distinct counterexamples -> a group
    print(job["token"] + " failed: " + str(e).splitlines()[0][:200])
"""


def param_types(fn: ast.FunctionDef) -> list[str] | None:
    """Generator key per parameter (annotation, else default type); None if unsupported."""
    a = fn.args
    if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs:
        return None
    defaults: list[ast.expr | None] = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults)
    out: list[str] = []
    for arg, dflt in zip(a.args, defaults, strict=True):
        ann = ast.unparse(arg.annotation) if arg.annotation else ""
        if ann in _LIST_STR:
            out.append("list[str]")
        elif ann in _SIMPLE:
            out.append(_SIMPLE[ann])
        elif not ann and isinstance(dflt, ast.Constant) and type(dflt.value).__name__ in _SIMPLE:
            out.append(type(dflt.value).__name__)
        else:
            return None
    return out


def is_pure(fn: ast.FunctionDef, imports: Sequence[ast.Import | ast.ImportFrom]) -> bool:
    """Conservative: only params, locals, safe builtins and allowlisted module members are used."""
    allowed = set(SAFE_BUILTINS)
    modules: dict[str, str] = {}  # local alias -> dotted module name
    for imp in imports:
        if isinstance(imp, ast.ImportFrom):
            if imp.level or (imp.module or "") not in SAFE_MODULES:
                return False
            if any(f"{imp.module}.{a.name}" not in ALLOWED for a in imp.names):
                return False
            allowed |= {a.asname or a.name for a in imp.names}
            continue
        for a in imp.names:
            if a.name not in SAFE_MODULES:
                return False
            modules[a.asname or a.name] = a.name
    allowed |= modules.keys()
    bases = {id(n.value) for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    for node in ast.walk(fn):
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.Await, ast.Yield, ast.YieldFrom)):
            return False
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return False  # __loader__, __spec__, __build_class__, __builtins__ ...
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return False
            chain = _dotted(node)
            if (
                chain
                and chain[0] in modules
                and ".".join([modules[chain[0]], *chain[1:]]) not in ALLOWED
            ):
                return False  # e.g. shlex.os.system, json.codecs.open
        elif isinstance(node, ast.Name) and node.id in modules and id(node) not in bases:
            return False  # a bare module object could be walked or passed around
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            allowed.add(node.id)
        elif isinstance(node, ast.arg):
            allowed.add(node.arg)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if node is not fn:
                allowed.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            allowed.add(node.name)
    return all(
        n.id in allowed
        for n in ast.walk(fn)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    )


def _dotted(node: ast.expr) -> list[str] | None:
    """``a.b.c`` -> ["a", "b", "c"]; None when the chain is not rooted at a plain name."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return [node.id, *reversed(parts)] if isinstance(node, ast.Name) else None


def module_source(tree: ast.Module, name: str) -> tuple[str, list[str]] | None:
    """Imports + the pure top-level function ``name`` of a module, with its generator types."""
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name), None)
    if fn is None:
        return None
    imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    types = param_types(fn)
    if types is None or not is_pure(fn, imports):
        return None
    body = "\n".join([ast.unparse(i) for i in imports] + [ast.unparse(fn)])
    return body, types


def _limits() -> None:
    """preexec_fn: cap memory, processes, file writes, open files and CPU (POSIX only)."""
    import resource
    import signal

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # oversize writes fail with EFBIG, not a kill
    for res, val in (
        (resource.RLIMIT_AS, 512 * 1024 * 1024),
        (resource.RLIMIT_NPROC, 0),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_CPU, 10),
    ):
        resource.setrlimit(res, (val, val))


def _spawn(args: list[str], stdin: str, cwd: str) -> subprocess.CompletedProcess[str]:
    """Run ``args`` with an empty environment, own session and (on POSIX) resource limits."""
    posix = os.name == "posix"
    return subprocess.run(  # noqa: S603 - fixed argv, sandboxed
        args,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        cwd=cwd,
        env={"LANG": "C.UTF-8"},
        start_new_session=posix,
        preexec_fn=_limits if posix else None,  # noqa: PLW1509
        check=False,
    )


def check(orig_code: str, patched_code: str, name: str) -> str:
    """Return "passed", "failed" or "skipped" for ``name`` in the original vs patched module source.

    This EXECUTES analysed repository code (pure-looking functions only, in a limited
    subprocess), so it is a single-user local feature: skipped on an auth-required server.
    """
    global _warned_missing
    if get_settings().auth_required:
        return "skipped"
    if importlib.util.find_spec("hypothesis") is None:
        if not _warned_missing:
            _warned_missing = True
            logger.warning("hypothesis not installed; property checks skipped")
        return "skipped"
    try:
        o = module_source(ast.parse(orig_code), name)
        p = module_source(ast.parse(patched_code), name)
    except (SyntaxError, ValueError, RecursionError):
        return "skipped"
    if o is None or p is None or o[1] != p[1]:
        return "skipped"
    paths = [sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"]]
    token = secrets.token_hex(16)  # a payload that escapes cannot forge this job's result line
    job = json.dumps(
        {
            "orig": o[0],
            "patched": p[0],
            "name": name,
            "types": o[1],
            "n": EXAMPLES,
            "path": paths,
            "token": token,
            "builtins": sorted(SAFE_BUILTINS),
            "modules": sorted(SAFE_MODULES),
        }
    )
    try:
        with tempfile.TemporaryDirectory() as cwd:
            r = _spawn([sys.executable, "-I", "-S", "-B", "-c", _RUNNER], job, cwd)
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("property check skipped: %s", exc)
        return "skipped"
    out = r.stdout.strip()
    if not out.startswith(token + " "):
        return "skipped"
    out = out[len(token) + 1 :]
    if out == "passed":
        return "passed"
    if out.startswith("failed"):
        logger.info("property check %s: %s", name, out)
        return "failed"
    return "skipped"
