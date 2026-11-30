# fixture: a -> b (3 calls), b -> c (3 calls), c -> a (1 call): weakest link c -> a
from b import b1, b2, b3


def a1():
    return b1() + b2() + b3()
