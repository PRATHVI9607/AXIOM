# fixture: base class + registry
import os
class Base:
    def run(self):
        raise NotImplementedError


def register(handler=None):
    return handler


def _private_unused():
    return 1


def public_unused_thing():
    return 2


def _used_helper():
    return 3


def uses_helper():
    return _used_helper()
