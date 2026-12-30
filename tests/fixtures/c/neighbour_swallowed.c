static bool get_flag(Die *die)
{
	return one(die);
}

DEFINE_GET_STRING_ATTR(name)
DEFINE_GET_STRING_ATTR(linkage_name)

static const char *get_symbol_name(Die *die)
{
	return two(die);
}

static bool match_export_symbol(Die *die)
{
	return three(die);
}
