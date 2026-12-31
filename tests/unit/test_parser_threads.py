"""Regression: the analysis worker parses on a thread pool; parsers must not be shared."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from axiom.services.ast_service import get_parser


def test_parsing_from_many_threads_loses_no_file() -> None:
    source = "".join(f"def f{i}(a):\n    return a + {i}\n\n" for i in range(2000))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: get_parser().parse_file(f"m{i}.py", source), range(32)))
    assert [len(r) for r in results] == [2000] * 32
