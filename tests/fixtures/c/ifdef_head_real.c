#ifdef A
static int f(int x)
#else
int f(long x)
#endif
{
  return g(x);
}
