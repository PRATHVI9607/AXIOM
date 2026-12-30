static void destroy(int kind)
{
  YY_IGNORE_MAYBE_UNINITIALIZED_BEGIN
  switch (kind)
    {
    case 1:
      release(kind);
      break;
    }
  YY_IGNORE_MAYBE_UNINITIALIZED_END
}
