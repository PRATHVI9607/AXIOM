# The call-graph benchmark must not silently drop the sites its jedi oracle fails on.
import sys
from pathlib import Path

import pytest

pytest.importorskip("jedi")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import eval_callgraph  # noqa: E402

from axiom.services.ast_service import get_parser  # noqa: E402


def test_oracle_counts_the_sites_jedi_raises_on(tmp_path, monkeypatch):
    path = tmp_path / "m.py"
    path.write_text("def a():\n    pass\n\ndef b():\n    a()\n    boom()\n")
    goto = eval_callgraph.jedi.Script.goto

    def flaky(self, line, column, **kwargs):
        if line == 6:
            raise KeyError("evicted")
        return goto(self, line, column, **kwargs)

    monkeypatch.setattr(eval_callgraph.jedi.Script, "goto", flaky)
    functions = get_parser().parse_file(str(path), source=path.read_text())
    calls, _, sites, errors = eval_callgraph.oracle(tmp_path, functions)
    assert (sites, errors, len(calls)) == (2, 1, 1)


@pytest.mark.parametrize(("errors", "code"), [(2, 0), (3, 1)])
def test_gate_fails_above_two_percent_errors(tmp_path, monkeypatch, capsys, errors, code):
    row = {"edges": 1, "tp": 1, "truth": 1, "precision": 1.0, "recall": 1.0}
    rows = dict.fromkeys(eval_callgraph.ROWS, row)
    monkeypatch.setattr(eval_callgraph, "checkout", lambda name, spec, cache: cache)
    monkeypatch.setattr(eval_callgraph, "measure", lambda root, trace: (rows, 100, errors))
    assert eval_callgraph.main(["--traces", str(tmp_path)]) == code
    assert f"jedi errors: {errors} of 100 sites" in capsys.readouterr().out


def test_runtime_trace_maps_code_objects_to_functions(tmp_path):
    path = tmp_path / "m.py"
    path.write_text("def a():\n    pass\n\n@a\ndef b():\n    a()\n")
    functions = get_parser().parse_file(str(path), source=path.read_text())
    ids = {f.function_name: f.id for f in functions}
    trace = tmp_path / "t.json.gz"
    data = {"calls": [[["m.py", 4, "b", 6], [["m.py", 1, "a"]]]],
            "direct": [["m.py", 2, "a", "m.py", 4, "b"]]}  # fmt: skip
    trace.write_bytes(eval_callgraph.gzip.compress(eval_callgraph.json.dumps(data).encode()))
    seen, ran = eval_callgraph.runtime(tmp_path, functions, trace)
    assert seen == {(ids["b"], ids["a"])}
    assert ran == seen | {(ids["a"], ids["b"])}
