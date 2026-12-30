static int set(config *c)
{
    long prev = 0;

    GET_NUMERIC_TYPE(prev)
    if (prev != c->value) {
        return apply(c);
    }

    return 2;
}

static sds get(config *c)
{
    long value = 0;
    GET_NUMERIC_TYPE(value)

    if (c->flags & PERCENT && value < 0) {
        format(value);
    }
    else if (c->flags & MEMORY) {
        memory(value);
    } else {
        plain(value);
    }
    return make(value);
}
