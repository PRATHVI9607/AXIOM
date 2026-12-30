static void destroy(int kind)
{
  MAYBE_UNINITIALIZED_BEGIN
  switch (kind)
    {
    case 1:
      {
	release(kind);
}
      finish(kind);
      break;
    }
  MAYBE_UNINITIALIZED_END
}
