static int
canonicalize_path (const char *path, char *out)
{
  int i;
  for (i = 0; path[i]; ++i)
    {
      if ((path[i] != '/')
#if defined LT_DIRSEP_CHAR
	    && (path[i] != LT_DIRSEP_CHAR)
#endif
	    )
	  {
	    keep(out, i);
	  }
    }
  return 0;
}
