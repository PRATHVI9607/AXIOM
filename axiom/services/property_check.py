# Differential property check of original vs patched code on benign inputs, in a sandbox.
from __future__ import annotations

import ast
import builtins
import importlib.util
import json
import logging
import math
import os
import secrets
import string
import subprocess
import symtable
import sys
import sysconfig
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from axiom.core import sandbox
from axiom.core.config import get_settings

logger = logging.getLogger(__name__)

TIMEOUT_S = 5.0
_warned_missing = False
EXAMPLES = 50
_NAMES = {
    "asyncio": "sleep",  # not gather: its future leads to the loop and its sockets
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
_REFLECTION = frozenset(
    ["__import__", "breakpoint", "globals", "locals", "vars", "getattr", "setattr", "delattr"]
)
# Public builtins only: dunder builtins (__loader__ etc.) reach the import machinery.
SAFE_BUILTINS = frozenset(n for n in dir(builtins) if not n.startswith("_") and n not in _FORBIDDEN)
# Non-dunder attributes of generators, coroutines and tracebacks that reach the runner's frames,
# and through them the real builtins.
_FRAME_ATTRS = ("gi_", "cr_", "ag_", "f_", "tb_", "co_")
_MIN_ABI = 6  # the first that restricts TCP (4) and scopes UNIX sockets and signals (6)
_Function = ast.FunctionDef | ast.AsyncFunctionDef
_MODULE_NAMES = {"__name__", "__file__", "__doc__", "__package__", "__spec__", "__builtins__"}
_SIMPLE = {"int": "int", "str": "str", "bool": "bool", "float": "float"}
_LIST_STR = {"list[str]", "List[str]"}

# Defence in depth for Landlock ABIs that leave UNIX sockets, UDP or signals open.
_GUARD = r"""
import sys
_NO = frozenset(("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg", "os.kill",
    "os.killpg", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "subprocess.Popen",
    "signal.pidfd_send_signal"))
def _refuse(event, args, no=_NO):
    if event in no:
        raise PermissionError(event + " is not allowed here")
sys.addaudithook(_refuse)
"""

# Runs inside `python -I -S -B`: reads a JSON job on stdin, prints "passed", "failed: <why>" or
# "skipped: <why>". Everything outside SAFE_MODULES is a recording stub: nothing real is called.
_RUNNER = r"""
import ast, asyncio, copy, inspect, json, re, sys, zlib
job = json.load(sys.stdin)
sys.path[:0] = job["path"]  # -S drops site-packages
from hypothesis import example, given, settings, strategies as st
#GUARD
import builtins as _b
_real_import = _b.__import__
SINK = re.compile(
    r"(^|\.)(execute|executemany|executescript|raw|system|popen|Popen|eval|exec|open|urlopen"
    r"|send_file|render_template_string|unsafe_load)$"
    r"|(^|\.)subprocess\.\w+$|(^|\.)(pickle|cPickle|marshal|yaml)\.(load|loads|load_all)$")
READS = re.compile(r"\.(get|getlist|get_json|read|getvalue|recv)\(")
SQL_SINKS = ("execute", "executemany", "executescript", "raw")
TOKEN = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|%\(\w+\)s|%s|:\w+|\$\d+|<>|<=|>=|!=|\w+|\S")
def shape(sql, marks):  # the statement with each input, and each bound parameter, as "?"
    for mark in marks:
        sql = sql.replace(f"'{mark}'", "?").replace(f'"{mark}"', "?").replace(mark, "?")
    tokens = [t if t[0] in "'\"" else "?" if t[0] in "%:$" and len(t) > 1 else t.lower()
              for t in TOKEN.findall(sql)]
    return " ".join(tokens).rstrip(" ;")
ENVELOPES = ("args", "form", "values", "cookies", "headers", "files", "json", "GET", "POST")
class Sink(BaseException):  # not an Exception: the analysed code's handlers do not swallow it
    pass  # args: (sink name, its arguments, the statement of a SQL sink if it is text)
errors = {}
world = {"pool": [""], "trace": [], "reached": False, "keys": {}, "marks": {}}
def pick(key):
    key = re.sub(r"\.get\(('[^']*')(?:, [^()]*)?\)$", r"[\1]", key)  # .get("a") reads ["a"]
    world["keys"][key] = None
    if key in world["marks"]:
        return world["marks"][key]
    pool = world["pool"]
    return pool[zlib.crc32(key.encode()) % len(pool)]
def show(args, kwargs):
    return ", ".join([repr(a) for a in args] + [f"{k}={v!r}" for k, v in sorted(kwargs.items())])
class Stub:
    # An external object: records calls, and stands for whatever value the input pool gives it.
    def __init__(self, name, path=None):
        self.__dict__.update(_n=name, _p=path or name)
    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        if attr.endswith(("Error", "Exception", "Warning")):  # must work in `except`
            return errors.setdefault(self._p + "." + attr, type(attr, (Exception,), {}))
        child = Stub(self._n + "." + attr, self._p + "." + attr)
        return pick(child._p) if attr == "method" else child
    def __call__(self, *args, **kwargs):
        path = f"{self._p}({show(args, kwargs)})"
        world["trace"].append(path)
        if SINK.search(self._n):
            world["reached"] = True
            leaf = self._n.rpartition(".")[2]
            sql = args[0] if leaf in SQL_SINKS and args and isinstance(args[0], str) else None
            raise Sink(leaf, show(args, kwargs), sql)
        leaf = self._n.rpartition(".")[2]
        if leaf in ("get", "getlist", "get_json", "read", "getvalue", "input", "recv"):
            kind = self._n.split(".")[-2:-1]
            if leaf == "get_json":
                return Stub(self._n, path)
            value = pick(path)
            return value if value or len(args) < 2 or kind == [] else args[1]
        return Stub(self._n + "()", path)
    def __getitem__(self, key):
        path = f"{self._p}[{key!r}]"
        parent = self._n.rpartition(".")[2]
        return pick(path) if parent in ENVELOPES or parent.endswith("()") else Stub(self._n, path)
    def __setitem__(self, key, value):
        world["trace"].append(f"{self._p}[{key!r}] = {value!r}")
    def __setattr__(self, attr, value):
        world["trace"].append(f"{self._p}.{attr} = {value!r}")
    def __repr__(self):
        return f"<stub {self._p}>"
    def __str__(self):
        return pick(self._p)
    def __format__(self, spec):
        return format(pick(self._p), spec)
    def __bool__(self):
        return bool(pick(self._p))
    def __eq__(self, other):
        return repr(self) == repr(other) if isinstance(other, Stub) else pick(self._p) == other
    def __hash__(self):
        return hash(self._p)
    def __add__(self, other):
        return pick(self._p) + other
    def __radd__(self, other):
        return other + pick(self._p)
    def __contains__(self, item):
        return str(item) in pick(self._p)
    def __iter__(self):
        return iter([pick(self._p)] if pick(self._p) else [])
    def __len__(self):
        return len(pick(self._p))
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    async def __aenter__(self):
        return self
    async def __aexit__(self, *exc):
        return False
    def __await__(self):
        yield from ()
        return self
def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    # exact names only: a submodule would bind the real parent package, unchecked
    if not level and name in job["modules"]:
        return _real_import(name, globals, locals, fromlist, level)
    return Stub(name if fromlist else name.split(".")[0])
def _env(stubbed):  # the analysed code sees only allowlisted builtins, stubs and a guarded import
    env = {k: getattr(_b, k) for k in job["builtins"] if hasattr(_b, k)}
    env.update({k: Stub(k) for k in ("open", "eval", "exec", "compile", "input", "print")})
    env["__import__"] = _guarded_import
    env["__build_class__"] = _b.__build_class__  # for the class statement; the code cannot name it
    scope = {"__builtins__": env, "__name__": "axiom_property_check"}
    scope.update({n: Stub(n) for n in stubbed})
    return scope
S = {"int": st.integers(-1000, 1000), "str": st.text(max_size=20), "bool": st.booleans(),
     "float": st.floats(allow_nan=False, allow_infinity=False, width=32),
     "list[str]": st.lists(st.text(max_size=10), max_size=5), "object": st.just(None)}
WORDS = st.sampled_from(job["words"]) | st.text(max_size=20)
owner, _, name = job["name"].rpartition(".")
def load(v):
    env = _env(job[v]["stubbed"])
    exec(job[v]["source"], env)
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
def run(v, args, pool, marks={}):
    world.update(pool=pool, trace=[], reached=False, keys={}, marks=marks)
    args = copy.deepcopy(args)  # one version's mutations must not reach the other
    args = [Stub(n) if t == "object" else a for n, t, a in zip(job["params"], job["types"], args)]
    obj = cls = sink = None
    try:
        f, obj, cls = target(load(v))
        r = f(*args)
        out = ("ok", asyncio.run(r) if inspect.iscoroutine(r) else r)
    except Sink as e:
        out, sink = ("sink",), e.args
    except Exception as e:
        out = ("err", type(e).__name__)
    text = repr((out, args, state(obj, cls), world["trace"]))
    return sink if sink else world["reached"], out, text, world["trace"]
def does_something(reached, out, trace):  # beyond reading its input
    return bool(reached) or out != ("ok", None) or any(not READS.search(t) for t in trace)
called, fed = {"orig": set(), "patched": set()}, {"orig": set(), "patched": set()}
sql = {"seen": False, "compared": False, "changed": None}
def follow(args, pool):
    # Mark one input at a time and see whether it still arrives in the sink's arguments; then
    # mark all that did at once and compare the SQL text around them.
    run("orig", args, pool)
    inputs = [i for i, t in enumerate(job["types"]) if t in ("str", "int", "list[str]")]
    marked, marks, values = list(args), {}, []
    for n, source in enumerate(inputs + list(world["keys"])[:20]):
        a, mark, value = list(args), {}, f"zq{n}qz"
        if isinstance(source, str):  # a value read from an outside object
            mark = {source: value}
        elif job["types"][source] == "int":
            a[source], value = 7351900 + source, str(7351900 + source)
        else:
            a[source] = [value] if job["types"][source] == "list[str]" else value
        for v in ("orig", "patched"):
            sink = run(v, tuple(a), pool, mark)[0]
            if isinstance(sink, tuple):
                called[v].add(sink[0])
                if value in sink[1]:
                    fed[v].add((sink[0], source))
                    if v == "orig":
                        values.append(value)
                        marks.update(mark)
                        if not mark:
                            marked[source] = a[source]
    a, b = (run(v, tuple(marked), pool, marks)[0] for v in ("orig", "patched"))
    if not values or not isinstance(a, tuple) or a[0] not in SQL_SINKS:
        return
    sql["seen"] = True
    if a[2] is not None and isinstance(b, tuple) and b[2] is not None:
        sql["compared"] = True
        if shape(a[2], values) != shape(b[2], values):
            sql["changed"] = f"{shape(a[2], values)!r} became {shape(b[2], values)!r}"
seen = {"returned": 0, "benign": 0, "sunk": 0, "alive": 0, "unstable": 0}
@settings(max_examples=job["n"], deadline=None, database=None, derandomize=True)
@given(st.tuples(*[S[t] for t in job["types"]]), st.lists(WORDS, min_size=8, max_size=8))
def check(args, pool):
    sunk, out, a, _ = run("orig", args, pool)
    reached, pout, b, trace = run("patched", args, pool)
    if sunk:  # not a benign input: the patch is meant to change what happens here
        seen["sunk"] += 1
        seen["alive"] += does_something(reached, pout, trace)
        called["orig"].add(sunk[0])
        if isinstance(reached, tuple):
            called["patched"].add(reached[0])
        if seen["sunk"] <= 5:  # a few paths are enough; each one costs a run per input
            follow(args, pool)
        return
    seen["benign"] += 1
    if re.search(r" at 0x[0-9a-fA-F]+>", a + b):
        seen["unstable"] += 1
        return
    assert not reached and a == b, f"{args!r} {pool[:3]!r}: {a} != {b}"
    if out[0] == "ok":
        seen["returned"] += 1
# every constant of the code in every slot, so that `request.method == "POST"` is taken
PLAIN = {"int": 0, "bool": True, "float": 0.0, "object": None}
for word in job["words"][:30]:
    args = tuple(PLAIN[t] if t in PLAIN else [word] if t == "list[str]" else word
                 for t in job["types"])
    check = example(args, [word] * 8)(check)
has_sink = any(isinstance(n, ast.Call) and SINK.search(ast.unparse(n.func))
               for n in ast.walk(ast.parse(job["orig"]["source"])))
def say(verdict):
    print(job["token"] + " " + verdict)
try:
    for v in ("orig", "patched"):
        target(load(v))
except (Exception, Sink) as e:
    say("skipped: loading or constructing raises " + type(e).__name__)
    sys.exit()
try:
    check()
    gone = sorted(called["orig"] - called["patched"])
    lost = [f[0] for f in fed["orig"] - fed["patched"] if f[0] not in gone]
    if seen["sunk"] and not seen["alive"]:
        say("failed: patched code does nothing where the original reached a sink")
    elif lost:
        say(f"failed: an input no longer reaches {min(lost)}")
    elif sql["changed"]:
        say("failed: the SQL statement changed: " + sql["changed"][:300])
    elif gone:
        say(f"skipped: the patch no longer calls the sink {gone[0]}, its input is not followed")
    elif not seen["benign"]:
        say("skipped: every generated input reaches a sink")
    elif seen["unstable"]:
        say("skipped: result has no stable value (object address)")
    elif not seen["returned"]:
        say("skipped: every benign input raised")
    elif has_sink and not seen["sunk"]:
        say("skipped: no generated input reaches the sink")
    elif seen["sunk"] and not fed["orig"]:
        say("skipped: no input is seen reaching the sink")
    elif sql["seen"] and not sql["compared"]:
        say("skipped: the SQL text could not be compared")
    else:
        say("passed")
except (AssertionError, ExceptionGroup) as e:  # several distinct counterexamples -> a group
    first = e.exceptions[0] if isinstance(e, ExceptionGroup) else e
    say("failed: " + " ".join(str(first).split())[:600])
""".replace("#GUARD", _GUARD)


def param_types(fn: _Function, skip: int = 0) -> list[str] | None:
    """Generator key per parameter after the first ``skip``: annotation, else default type, else
    "object" (a stub) for one the body uses as an object, else "str"."""
    a = fn.args
    if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs:
        return None
    defaults: list[ast.expr | None] = [None] * (len(a.args) - len(a.defaults)) + list(a.defaults)
    objects = {
        n.value.id
        for n in ast.walk(fn)
        if isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Name)
        and not hasattr(str, n.attr)
    }
    out: list[str] = []
    for arg, dflt in list(zip(a.args, defaults, strict=True))[skip:]:
        ann = ast.unparse(arg.annotation) if arg.annotation else ""
        if ann in _LIST_STR:
            out.append("list[str]")
        elif ann in _SIMPLE:
            out.append(_SIMPLE[ann])
        elif ann:
            return None
        elif dflt is None:
            out.append("object" if arg.arg in objects else "str")
        elif isinstance(dflt, ast.Constant) and type(dflt.value).__name__ in _SIMPLE:
            out.append(type(dflt.value).__name__)
        else:
            return None
    return out


def _plain_fields(template: object) -> bool:
    """True when no replacement field of ``template`` reads an attribute or an item."""
    if not isinstance(template, str):
        return False
    try:
        return all(
            not set(".[") & set(name or "") and _plain_fields(spec or "")
            for _, name, spec, _ in string.Formatter().parse(template)
        )
    except ValueError:
        return False


def is_safe(fn: _Function, imports: Sequence[ast.Import | ast.ImportFrom]) -> bool:
    """Conservative: nothing in ``fn`` can reach a real object outside the allowlist. Other
    imports and module globals are stubs at run time, so they need no check here."""
    modules: dict[str, str] = {}  # local alias -> dotted name of a really imported module
    local = [n for n in ast.walk(fn) if isinstance(n, ast.Import | ast.ImportFrom)]
    for imp in [*imports, *local]:
        if isinstance(imp, ast.ImportFrom):
            if (
                not imp.level
                and imp.module in SAFE_MODULES
                and any(f"{imp.module}.{a.name}" not in ALLOWED for a in imp.names)
            ):
                return False
            continue
        for a in imp.names:  # any other module, submodules included, is a stub
            alias = a.asname or a.name
            if a.name in SAFE_MODULES and modules.setdefault(alias, a.name) != a.name:
                return False
    bases = {id(n.value) for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    for node in ast.walk(fn):
        # MatchClass reads attributes by keyword, without an Attribute node
        if isinstance(node, ast.Global | ast.Nonlocal | ast.Yield | ast.YieldFrom | ast.MatchClass):
            return False
        if isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in _REFLECTION:
                return False  # __loader__, __spec__, __builtins__, getattr ...
            if node.id in modules and id(node) not in bases:
                return False  # a bare module object could be walked or passed around
        if isinstance(node, ast.Attribute):
            if node.attr.startswith(("_", *_FRAME_ATTRS)):
                return False
            if node.attr in ("format", "format_map") and not (
                isinstance(node.value, ast.Constant) and _plain_fields(node.value.value)
            ):
                return False  # a format string can walk attributes: "{0.gi_frame}"
            chain = _dotted(node)
            if (
                chain
                and chain[0] in modules
                and ".".join([modules[chain[0]], *chain[1:]]) not in ALLOWED
            ):
                return False  # e.g. shlex.os.system, json.codecs.open
    return True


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
            if not is_safe(node, imports):
                return f"method {node.name} uses reflection the sandbox does not allow"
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


def _stubbed(tree: ast.Module, unit: ast.stmt) -> tuple[list[ast.stmt], list[str]]:
    """Module-level literal constants to keep, and the other module names ``unit`` may use.
    A name the module never binds is not stubbed, so a patch that forgets an import fails."""
    constants: list[ast.stmt] = []
    bound: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.add(node.name)
            continue
        if isinstance(node, ast.Assign):
            try:
                ast.literal_eval(node.value)
                constants.append(node)
                continue
            except ValueError:
                pass
        if not isinstance(node, ast.Import | ast.ImportFrom):  # imports run in the sandbox
            bound |= {
                n.id
                for n in ast.walk(node)
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
            }
    used = {n.id for n in ast.walk(unit) if isinstance(n, ast.Name)}
    return constants, sorted((bound & used) - {getattr(unit, "name", "")})


class _Unit(NamedTuple):
    source: str
    stubbed: list[str]
    params: list[str]
    types: list[str]
    kind: str
    words: set[str]


def unbound_names(source: str, name: str) -> set[str]:
    """Globals that ``name`` ("f" or "Class.method") reads but neither the module nor the
    builtins bind. Static, because a broad ``except`` can swallow the NameError at run time."""
    top = symtable.symtable(source, "<module>", "exec")
    bound = set(dir(builtins)) | _MODULE_NAMES
    bound |= {
        s.get_name()
        for s in top.get_symbols()
        if s.is_assigned() or s.is_imported() or s.is_namespace()
    }
    tables, scope = [top], top
    while tables:  # `global x` inside any function binds a module name
        table = tables.pop()
        tables.extend(table.get_children())
        bound |= {
            s.get_name() for s in table.get_symbols() if s.is_declared_global() and s.is_assigned()
        }
    for part in name.split("."):
        scope = [c for c in scope.get_children() if c.get_name() == part][-1]
    used: set[str] = set()
    tables = [scope]
    while tables:  # nested functions and comprehensions belong to the function
        table = tables.pop()
        tables.extend(table.get_children())
        used |= {s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced()}
    return used - bound


def module_source(tree: ast.Module, name: str) -> _Unit | str:
    """What is needed to run ``name`` ("f" or "Class.method") in the sandbox, or why not."""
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
    elif not is_safe(fn, imports):
        return "function uses reflection or a module attribute the sandbox does not allow"
    static = decorators == ["staticmethod"]
    skip = 1 if owner and not static else 0
    types = param_types(fn, skip)
    if types is None:
        return "unsupported parameter (needs int, str, bool, float or list[str])"
    kind = f"{type(fn).__name__} {decorators}"
    if owner and not static and decorators != ["classmethod"]:
        kind += " instance"
    unit: ast.stmt = cls if cls is not None else fn
    words = {
        n.value
        for n in ast.walk(unit)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) <= 40
    }
    constants, stubbed = _stubbed(tree, unit)
    params = [a.arg for a in fn.args.args[skip:]]
    if cls is None:  # a route decorator wraps the function; it is not part of its behaviour
        fn.decorator_list = []
    body = "\n".join(ast.unparse(n) for n in [*imports, *constants, unit])
    return _Unit(body, stubbed, params, types, kind, words)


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
    """``code`` in a fresh interpreter under Landlock; SandboxError (an OSError) without it."""
    with tempfile.TemporaryDirectory() as tmp:
        cwd = str(Path(tmp).resolve())
        argv = [sys.executable, "-I", "-S", "-B", "-c", code]
        read = [Path(cwd), *{Path(p).resolve() for p in _site_packages()}]
        return sandbox.run_sandboxed(lambda: _spawn(argv, stdin, cwd), read=read)


def _site_packages() -> list[str]:
    return [sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"]]


def check(orig_code: str, patched_code: str, name: str) -> str:
    """Compare ``name`` ("f" or "Class.method", sync or async) in original and patched source,
    on the inputs for which the original reaches no sink.

    Returns "passed", "failed: <why>" or "skipped: <reason>"; only "passed" means behaviour
    was compared.
    This EXECUTES analysed repository code (with every outside object stubbed, in a limited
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
    if (o.types, o.kind) != (p.types, p.kind):
        return "skipped: the patch changes the signature"
    if new := unbound_names(patched_code, name) - unbound_names(orig_code, name):
        return f"failed: patched code uses undefined name {', '.join(sorted(new))}"
    # resource limits alone do not stop sockets, file reads or signals
    if not (abi := sandbox.abi()):
        return "skipped: no Landlock"
    if abi < _MIN_ABI:
        return f"skipped: Landlock ABI {abi} too old"
    token = secrets.token_hex(16)  # a payload that escapes cannot forge this job's result line
    job = json.dumps(
        {
            "orig": {"source": o.source, "stubbed": o.stubbed},
            "patched": {"source": p.source, "stubbed": p.stubbed},
            "name": name,
            "types": o.types,
            "params": o.params,
            "words": sorted({"", *o.words, *p.words}),
            "instance": o.kind.endswith(" instance"),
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
    return out
