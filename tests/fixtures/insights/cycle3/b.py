# fixture: b depends on c
from c import c1, c2, c3


def b1():
    return c1()


def b2():
    return c2()


def b3():
    return c3()
