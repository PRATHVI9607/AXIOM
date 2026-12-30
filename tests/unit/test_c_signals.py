"""C files get the C security rules and link to C++-parsed headers."""

from pathlib import Path

from axiom.services.ast_service import get_parser
from axiom.services.gnn_service import GNNEngine


def test_c_signals_masking_and_header_linking(tmp_path: Path) -> None:
    (tmp_path / "run.c").write_text(
        "void run(char *cmd) {\n"
        "    char b[8];\n"
        "    strcpy(b, cmd);\n"
        "    system(cmd);\n"
        "    helper(b);\n"
        "}\n"
        "void quiet(void) {\n"
        '    /* system(x); */ puts("strcpy(a, b)");\n'
        "}\n"
    )
    (tmp_path / "h.h").write_text("static inline void helper(char *s) { (void)s; }\n")
    parser = get_parser()
    fns = [f for n in ("run.c", "h.h") for f in parser.parse_file(str(tmp_path / n))]
    graph = GNNEngine().build_graph(fns)
    nodes = {f.function_name: graph.nodes[f.id] for f in fns}
    assert {"c_system", "c_unsafe_string"} <= set(nodes["run"].features["signals"])
    assert not nodes["quiet"].features["signals"]
    assert [(e.source, e.target) for e in graph.call_edges()] == [
        (nodes["run"].id, nodes["helper"].id)
    ]
