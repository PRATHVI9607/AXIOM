static void reject(PyObject *kwds)
{
    #if AVOID_BORROWED
    while (next_ref(kwds))
    #else
    (void) &next_ref;
    while (dict_next(kwds))
    #endif
    {
        check(kwds);
    }
    assert(failed());
}
