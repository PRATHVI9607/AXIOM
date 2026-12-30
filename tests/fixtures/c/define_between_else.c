int g(char *l)
{
  if (l) {
    x();
  }
#define S "s"
  else if (strncmp(l, S, 1) == 0)
  {
    y();
  }
  return 0;
}
