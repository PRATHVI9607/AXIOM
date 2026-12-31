"""Semantic-clone retrieve-then-verify: candidates, structural similarity and the verdict."""

from collections import Counter

import pytest

from axiom.services.clone_verify import (
    FEATURES,
    candidates,
    is_clone,
    overlapping,
    profile,
    similarity,
)

ORIGINAL = """def total(orders, rate):
    result = 0
    for order in orders:
        if order.paid:
            result += order.amount * rate
    log.info("total %s", result)
    audit.record(result, rate)
    return result
"""
# renamed, one statement added (a type-3 clone)
EDITED = """def revenue(orders, factor):
    acc = 0
    for order in orders:
        if order.paid:
            acc += order.amount * factor
    log.info("total %s", acc)
    audit.record(acc, factor)
    metrics.count("revenue")
    return acc
"""
OTHER = """def total(orders, path):
    with open(path) as handle:
        while line := handle.readline():
            orders.append(json.loads(line))
    return sorted(orders, key=lambda order: order.amount)
"""


def test_an_edited_renamed_copy_is_a_clone_and_other_code_with_the_same_names_is_not():
    a, b, c = (profile(src, "python") for src in (ORIGINAL, EDITED, OTHER))
    assert is_clone(a, b)
    assert not is_clone(a, c)
    assert similarity(a, a) == (1.0,) * len(FEATURES)
    assert all(0.0 <= x <= 1.0 for x in similarity(a, c))


@pytest.mark.parametrize(
    "language, source",
    [
        ("java", "int f(int a) { return a + 1; }"),
        ("javascript", "function f(a) { return a + 1; }"),
        ("go", "func f(a int) int { return a + 1 }"),
        ("c", "int f(int a) { return a + 1; }"),
    ],
)
def test_a_snippet_of_any_language_profiles(language, source):
    p = profile(source, language)
    assert p.stream and p.bag["f"] and p.bag["1"]


def test_an_indented_method_and_pathological_nesting_still_profile():
    assert profile("    def f(self):\n        return 1\n", "python").stmts
    deep = "def f():\n    return " + "(" * 5000 + "1" + ")" * 5000
    profile(deep, "python")  # must not raise


def test_candidates_need_an_overlap_of_the_larger_bag():
    bags = [
        Counter({"order": 3, "paid": 2, "amount": 1}),
        Counter({"order": 3, "paid": 2, "total": 1}),
        Counter({"order": 1, "open": 3, "json": 3}),
        Counter(),
    ]
    assert overlapping(bags) == {(0, 1)}


def test_a_copy_with_every_name_changed_is_still_retrieved():
    renamed = ORIGINAL
    for old, new in zip(
        (
            "total",
            "orders",
            "rate",
            "result",
            "order",
            "paid",
            "amount",
            "log",
            "info",
            "audit",
            "record",
        ),
        ("a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k"),
        strict=True,
    ):
        renamed = renamed.replace(old, new)
    assert candidates([profile(ORIGINAL, "python"), profile(renamed, "python")]) == {(0, 1)}


def test_small_functions_are_never_candidates():
    """Regression: every one-line accessor paired with every other one."""
    tiny = "def get(self):\n    return self.value\n"
    profiles = [profile(src, "python") for src in (tiny, tiny, ORIGINAL, ORIGINAL)]
    assert candidates(profiles) == {(2, 3)}
