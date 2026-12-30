static void PRINTF(5, 6) check_msg(int c, const char *fmt, ...)
{
  if (c) {
    puts(fmt);
  }
}
