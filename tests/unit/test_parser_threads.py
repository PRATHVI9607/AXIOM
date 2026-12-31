"""Regression: the analysis worker parses on a thread pool; parsers must not be shared."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from axiom.services.ast_service import get_parser


def test_parsing_from_many_threads_matches_a_serial_parse() -> None:
    files = [
        (
            f"m{n}.py",
            "".join(f"def f{n}_{i}(a):\n    return g{n}(a) + {i}\n\n" for i in range(600 + n)),
        )
        for n in range(48)
    ]
    parser = get_parser()

    def parse(item: tuple[str, str]) -> list[dict[str, Any]]:
        functions = parser.parse_file(*item)
        return [{**f.to_dict(), "last_modified": None} for f in functions]

    serial = [parse(item) for item in files]
    with ThreadPoolExecutor(max_workers=8) as pool:
        threaded = list(pool.map(parse, files))
    assert threaded == serial
    assert [len(fns) for fns in serial] == [600 + n for n in range(48)]
