int g(int l)
{
#ifdef A
  if (l) {
#else
  if (!l) {
#endif
    x();
  }
  return 0;
}
