"""Test selection reads only inside the project, also when a file becomes a link mid-request."""

from __future__ import annotations

from pathlib import Path

import pytest

from axiom.services import coverage_select, insights_view
from axiom.services.ast_service import get_parser

SOURCE = "LIMIT = 1\n\n\ndef f():\n    return LIMIT\n"


@pytest.fixture
def roots(tmp_path):
    root, outside = tmp_path / "proj", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    return root, outside


def _swap(path: Path, outside: Path, text: str) -> None:
    """Replace `path` by a link to a file outside the project."""
    target = outside / path.name
    target.write_text(text)
    path.unlink(missing_ok=True)
    path.symlink_to(target)


def test_module_code_is_not_read_through_a_link(roots):
    root, outside = roots
    path = root / "m.py"
    path.write_text(SOURCE)
    now = get_parser().parse_file(str(path), SOURCE)
    args = (SOURCE, now, True, lambda p: False, str(root))
    assert not insights_view._changed_beyond_functions(*args)
    _swap(path, outside, SOURCE)
    assert insights_view._changed_beyond_functions(*args)  # unreadable: assume it changed


def test_windows_line_ends_are_not_a_change(roots):
    root, _ = roots
    path = root / "m.py"
    path.write_bytes(SOURCE.replace("\n", "\r\n").encode())
    now = get_parser().parse_file(str(path), SOURCE)
    assert not insights_view._changed_beyond_functions(
        SOURCE, now, True, lambda p: False, str(root)
    )


def test_importers_are_not_read_through_a_link(roots, monkeypatch):
    root, outside = roots
    (root / "m.py").write_text(SOURCE)
    other = root / "other.py"
    other.write_text("x = 1\n")
    files = [str(root / "m.py"), str(other)]
    monkeypatch.setattr(insights_view, "collect_source_files", lambda r: files)
    assert not insights_view._may_be_imported(files[0], str(root))
    _swap(other, outside, "x = 1\n")
    assert insights_view._may_be_imported(files[0], str(root))  # unreadable: assume it does


def test_pytest_config_is_not_read_through_a_link(roots):
    root, outside = roots
    (root / "tox.ini").write_text("[pytest]\naddopts = --doctest-glob=*.md\n")
    _swap(root / "pytest.ini", outside, "[pytest]\naddopts = --doctest-glob=*.secret\n")
    assert insights_view._doctest_globs(str(root)) == {"test*.txt", "*.md"}


def test_broken_collection_is_not_read_through_a_link(roots):
    root, outside = roots
    test = root / "test_m.py"
    test_source = "from m import LIMIT\n\n\ndef test_f():\n    assert LIMIT\n"
    test.write_text(test_source)
    (root / "m.py").write_text("OTHER = 1\n")
    functions = get_parser().parse_file(str(test), test_source)

    def broken():
        return [
            f.function_name
            for f in coverage_select._broken_collection(
                functions, {"m.py": SOURCE}, str(root), lambda p: "test_" in p
            )
        ]

    assert broken() == ["test_f"]
    _swap(root / "m.py", outside, "OTHER = 1\n")
    assert broken() == []
    (root / "m.py").unlink()  # deleted: everything it defined is gone
    assert broken() == ["test_f"]
    _swap(test, outside, test_source)
    assert broken() == []
