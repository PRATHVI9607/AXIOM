#ifdef A
int f(int x)
#else
int f(long x)
#endif
{
  return g(x);
}
int k(void) { return h(); }
