int g(int l)
{
  switch (l) {
#define CASE(x) \
  case x:
  CASE(1)
    if (l) {
      x();
    }
#undef CASE
  }
  return 0;
}
int h(void) { return 1; }
