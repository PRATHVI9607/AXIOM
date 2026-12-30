#ifdef A
int f(int x)
#else
int f(long x)
#endif
{
  FOO(x) y;
  return g(x);
}
int k(void) { return h(); }
