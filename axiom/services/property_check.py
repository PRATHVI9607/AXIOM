# Differential property check of original vs patched pure code, in a sandboxed subprocess.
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
from pathlib import Path

from axiom.core import sandbox
from axiom.core.config import get_settings

logger = logging.getLogger(__name__)

TIMEOUT_S = 5.0
_warned_missing = False
EXAMPLES = 50
_NAMES = {
    "asyncio": "sleep gather",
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
# Non-dunder attributes of generators, coroutines and tracebacks that reach the runner's frames,
# and through them the real builtins.
_FRAME_ATTRS = ("gi_", "cr_", "ag_", "f_", "tb_", "co_")
_Function = ast.FunctionDef | ast.AsyncFunctionDef
_SIMPLE = {"int": "int", "str": "str", "bool": "bool", "float": "float"}
_LIST_STR = {"list[str]", "List[str]"}

# Runs inside `python -I -S -B`: reads a JSON job on stdin, prints "passed", "failed: <why>" or
# "skipped: <why>".
_RUNNER = r"""
import asyncio, copy, inspect, json, re, sys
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
    env["__build_class__"] = _b.__build_class__  # for the class statement; the code cannot name it
    return {"__builtins__": env, "__name__": "axiom_property_check"}
S = {"int": st.integers(-1000, 1000), "str": st.text(max_size=20), "bool": st.booleans(),
     "float": st.floats(allow_nan=False, allow_infinity=False, width=32),
     "list[str]": st.lists(st.text(max_size=10), max_size=5)}
owner, _, name = job["name"].rpartition(".")
def load(source):
    env = _env()
    exec(source, env)
    return env
def target(env):  # a fresh instance per input: state must not leak between examples
    if not owner:
        return env[name], None, None
    cls = env[owner]
    obj = cls() if job["instance"] else None
    return getattr(cls if obj is None else obj, name), obj, cls
def state(obj, cls):  # what a method may leave behind besides its result
    if cls is None:
        return ""
    data = {k: v for k, v in vars(cls).items()
            if not k.startswith("__") and not callable(v)
            and not isinstance(v, (staticmethod, classmethod))}
    return repr((data, None if obj is None else vars(obj)))
def run(source, args):
    f, obj, cls = target(load(source))
    args = copy.deepcopy(args)  # one version's mutations must not reach the other
    try:
        r = f(*args)
        out = ("ok", asyncio.run(r) if inspect.iscoroutine(r) else r)
    except Exception as e:
        out = ("err", type(e).__name__)
    return repr((out, args, state(obj, cls)))
returned, unstable = [], []
@settings(max_examples=job["n"], deadline=None, database=None, derandomize=True)
@given(st.tuples(*[S[t] for t in job["types"]]))
def check(args):
    ra, rb = run(job["orig"], args), run(job["patched"], args)
    if re.search(r" at 0x[0-9a-fA-F]+>", ra + rb):
        unstable.append(1)
        return
    assert ra == rb, f"{args!r}: {ra} != {rb}"
    if ra.startswith("(('ok'"):
        returned.append(1)
def say(verdict):
    print(job["token"] + " " + verdict)
try:
    for source in (job["orig"], job["patched"]):
        target(load(source))
except Exception as e:
    say("skipped: loading or constructing raises " + type(e).__name__)
    sys.exit()
try:
    check()
    if unstable:
        say("skipped: result has no stable value (object address)")
    elif not returned:
        say("skipped: every generated input raised")
    else:
        say("passed")
except (AssertionError, ExceptionGroup) as e:  # several distinct counterexamples -> a group
    say("failed: " + str(e).splitlines()[0][:200])
"""


def param_types(fn: _Function, skip: int = 0) -> list[str] | None:
    """Generator key per parameter after the first ``skip`` (annotation, else default type)."""
    a = fn.args
    if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs:
        return None
    defaults: list[ast.expr | None] = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults)
    out: list[str] = []
    for arg, dflt in list(zip(a.args, defaults, strict=True))[skip:]:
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


def is_pure(fn: _Function, imports: Sequence[ast.Import | ast.ImportFrom], owner: str = "") -> bool:
    """Conservative: only params, locals, safe builtins and allowlisted module members are used."""
    allowed = set(SAFE_BUILTINS) | ({owner} - {""})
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
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.Yield, ast.YieldFrom)):
            return False
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            return False  # __loader__, __spec__, __build_class__, __builtins__ ...
        if isinstance(node, ast.Attribute):
            if node.attr.startswith(("__", *_FRAME_ATTRS)):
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


def _find(body: Sequence[ast.stmt], name: str) -> ast.stmt | None:
    """The last definition of ``name`` in ``body``: the one that is bound at run time."""
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return next((n for n in reversed(body) if isinstance(n, kinds) and n.name == name), None)


def _decorators(fn: _Function) -> list[str]:
    return [ast.unparse(d) for d in fn.decorator_list]


def _class_problem(cls: ast.ClassDef, imports: Sequence[ast.Import | ast.ImportFrom]) -> str:
    """Why ``cls`` cannot be defined and built with no arguments in the sandbox ("" if it can)."""
    if cls.decorator_list:
        return "class decorator"
    if cls.keywords or any(ast.unparse(b) != "object" for b in cls.bases):
        return "class has a base class or metaclass"
    for i, node in enumerate(cls.body):
        if isinstance(node, _Function):
            if node.name.startswith("__") and node.name != "__init__":
                return f"class defines the special method {node.name}"
            if _decorators(node) not in ([], ["staticmethod"], ["classmethod"]):
                return f"decorated method {node.name}"
            a = node.args
            if node.name == "__init__" and (
                len(a.args) + len(a.posonlyargs) - len(a.defaults) > 1
                or None in a.kw_defaults
                or not all(isinstance(d, ast.Constant) for d in [*a.defaults, *a.kw_defaults] if d)
            ):
                return "constructor needs arguments"
            if not is_pure(node, imports, cls.name):
                return f"method {node.name} is not pure"
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            try:
                if node.value is not None:
                    ast.literal_eval(node.value)
            except ValueError:
                return "class attribute is not a literal"
            if not all(isinstance(t, ast.Name) and not t.id.startswith("__") for t in targets):
                return "class attribute is not a plain name"
        elif not isinstance(node, ast.Pass) and not (
            i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        ):
            return "class body runs code"
    return ""


def module_source(tree: ast.Module, name: str) -> tuple[str, list[str], str] | str:
    """(source, generator types, kind) to run ``name`` ("f" or "Class.method"), or why not."""
    owner, _, leaf = name.rpartition(".")
    imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    cls = _find(tree.body, owner) if owner else None
    if "." in owner or (owner and not isinstance(cls, ast.ClassDef)):
        return "nested function or class"
    fn = _find(cls.body if isinstance(cls, ast.ClassDef) else tree.body, leaf)
    if not isinstance(fn, _Function):
        return "function not found at module or class level"
    decorators = _decorators(fn)
    if isinstance(cls, ast.ClassDef):
        if problem := _class_problem(cls, imports):
            return problem
    elif not is_pure(fn, imports):
        return "function is not pure (uses module globals, I/O or a non-allowlisted import)"
    static = decorators == ["staticmethod"]
    types = param_types(fn, skip=1 if owner and not static else 0)
    if types is None:
        return "unsupported parameter (needs int, str, bool, float or list[str])"
    kind = f"{type(fn).__name__} {decorators}"
    if owner and not static and decorators != ["classmethod"]:
        kind += " instance"
    unit = cls if cls is not None else fn
    body = "\n".join([ast.unparse(i) for i in imports] + [ast.unparse(unit)])
    return body, types, kind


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


def _run_confined(code: str, stdin: str) -> subprocess.CompletedProcess[str]:
    """``code`` in a fresh interpreter, under Landlock too (no file or network access) if able."""
    with tempfile.TemporaryDirectory() as tmp:
        cwd = str(Path(tmp).resolve())
        argv = [sys.executable, "-I", "-S", "-B", "-c", code]
        if not sandbox.available():
            return _spawn(argv, stdin, cwd)
        read = [Path(cwd), *{Path(p).resolve() for p in _site_packages()}]
        return sandbox.run_sandboxed(lambda: _spawn(argv, stdin, cwd), read=read)


def _site_packages() -> list[str]:
    return [sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"]]


def check(orig_code: str, patched_code: str, name: str) -> str:
    """Compare ``name`` ("f" or "Class.method", sync or async) in original and patched source.

    Returns "passed", "failed" or "skipped: <reason>"; only "passed" means behaviour was compared.
    This EXECUTES analysed repository code (pure-looking functions only, in a limited
    subprocess), so it is a single-user local feature: skipped on an auth-required server.
    """
    global _warned_missing
    if get_settings().auth_required:
        return "skipped: disabled on an auth-required server"
    if importlib.util.find_spec("hypothesis") is None:
        if not _warned_missing:
            _warned_missing = True
            logger.warning("hypothesis not installed; property checks skipped")
        return "skipped: hypothesis is not installed"
    try:
        o = module_source(ast.parse(orig_code), name)
        p = module_source(ast.parse(patched_code), name)
    except (SyntaxError, ValueError, RecursionError):
        return "skipped: source does not parse"
    if isinstance(o, str):
        return f"skipped: {o}"
    if isinstance(p, str):
        return f"skipped: patched code: {p}"
    if o[1:] != p[1:]:
        return "skipped: the patch changes the signature"
    token = secrets.token_hex(16)  # a payload that escapes cannot forge this job's result line
    job = json.dumps(
        {
            "orig": o[0],
            "patched": p[0],
            "name": name,
            "types": o[1],
            "instance": o[2].endswith(" instance"),
            "n": EXAMPLES,
            "path": _site_packages(),
            "token": token,
            "builtins": sorted(SAFE_BUILTINS),
            "modules": sorted(SAFE_MODULES),
        }
    )
    try:
        r = _run_confined(_RUNNER, job)
    except subprocess.TimeoutExpired:
        return f"skipped: timed out after {TIMEOUT_S:g}s"
    except OSError as exc:
        logger.warning("property check skipped: %s", exc)
        return "skipped: sandbox could not start"
    out = r.stdout.strip()
    if not out.startswith(token + " "):
        return "skipped: sandbox process failed"
    out = out[len(token) + 1 :]
    if out.startswith("failed"):
        logger.info("property check %s: %s", name, out)
        return "failed"
    return out
