"""Which comments count as code when comparing two revisions of a file."""

from __future__ import annotations

import pytest

from axiom.services.ast_service import code_lines

BEHAVIOUR = {
    "py-coding-cookie": ("a.py", "# -*- coding: latin-1 -*-"),
    "py-shebang": ("a.py", "#!/usr/bin/env python3"),
    "py-noqa": ("a.py", "# noqa"),
    "py-pylint": ("a.py", "# pylint: disable=all"),
    "py-type-ignore": ("a.py", "# type: ignore"),
    "rust-doc": ("a.rs", "/// assert_eq!(mk(), 1);"),
    "rust-inner-doc": ("a.rs", "//! assert!(true);"),
    "rust-block-doc": ("a.rs", "/** assert!(true); */"),
    "ts-reference": ("a.ts", '/// <reference types="node" />'),
    "ts-ignore": ("a.ts", "// @ts-ignore"),
    "tsx-expect-error": ("a.tsx", "// @ts-expect-error"),
    "js-eslint": ("a.js", "/* eslint-disable */"),
    "js-test-environment": ("a.js", "/** @vitest-environment jsdom */"),
    "go-build": ("a.go", "//go:build linux"),
}
PROSE = {
    "py": ("a.py", "# the coding style: keep it short"),
    "rust": ("a.rs", "// plain"),
    "ts": ("a.ts", "// plain"),
    "js": ("a.js", "/* plain */"),
    "go": ("a.go", "// plain"),
    "cpp-doc": ("a.cpp", "/// plain"),
    "java-doc": ("A.java", "/** plain */"),
}


@pytest.mark.parametrize("case", BEHAVIOUR)
def test_behaviour_changing_comment_is_code(case):
    name, comment = BEHAVIOUR[case]
    assert code_lines(name, comment + "\n") == {1: comment}


@pytest.mark.parametrize("case", PROSE)
def test_prose_comment_is_not_code(case):
    name, comment = PROSE[case]
    # past line 2, where a Python coding cookie would have to be
    assert code_lines(name, "\n\n" + comment + "\n") == {}
