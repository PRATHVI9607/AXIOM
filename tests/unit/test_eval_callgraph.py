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
def test_gate_fails_above_two_percent_errors(monkeypatch, capsys, errors, code):
    rows = {row: (1, 1, 1.0, 1.0) for row in eval_callgraph.ROWS}
    monkeypatch.setattr(eval_callgraph, "checkout", lambda name, spec, cache: cache)
    monkeypatch.setattr(eval_callgraph, "measure", lambda root: (rows, 100, errors))
    assert eval_callgraph.main([]) == code
    assert f"jedi errors: {errors} of 100 sites" in capsys.readouterr().out
