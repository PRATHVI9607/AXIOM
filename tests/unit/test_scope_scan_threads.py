"""scope_scan's compiled query is shared by all threads, not one per short-lived thread."""

import threading

from axiom.services import scope_scan
from axiom.services.ast_service import ASTParser


def test_short_threads_share_one_compiled_query() -> None:
    fn = ASTParser().parse_file("x.py", "def f(a):\n    return a\n")[0]
    scope_scan._query.cache_clear()
    for _ in range(50):
        thread = threading.Thread(target=scope_scan.scan_scope, args=(fn,))
        thread.start()
        thread.join()
    assert scope_scan._query.cache_info().currsize == 1
