"""Fixture module."""

import os

import utils.helpers as uh
from pkg.mod import bar as baz
from pkg.mod import foo


def top(x):
    return helper(x) + len(x)


def helper(x):
    if x:
        return baz(x)
    return foo(x)


class Service:
    def __init__(self):
        self.db = None

    def run(self, x):
        self.step(x)
        uh.clean(x)
        os.path.join("a", "b")
        return top(x)

    def step(self, x):
        def inner():
            return x

        return inner()


def dup():
    return 1


def dup():
    return 2
