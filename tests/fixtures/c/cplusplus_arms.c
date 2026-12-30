#ifdef __cplusplus
int yyinput (void)
#else
int input (void)
#endif

{
	int c = next(0);
	return c;
}
