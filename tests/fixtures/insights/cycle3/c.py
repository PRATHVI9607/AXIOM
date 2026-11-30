# fixture: c calls back into a (the weak link)
from a import a1


def c1():
    return 1


def c2():
    return 2


def c3():
    return a1()
