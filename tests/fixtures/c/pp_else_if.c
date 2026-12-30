int g(int x, int y)
{
  while (x) {
    if (x > 1) {
      y++;
    }
#if defined(LC_COLLATE)
    else if (x & y)
    {
      x = 0;
    }
#endif
  }
  return y;
}
