# fixture: same function, variables renamed
def calc(rows, vat):
    s = 0
    n = 0
    for r in rows:
        p = r["price"] * r["qty"]
        if p > 100:
            p = p * 0.9
        s = s + p
        n = n + 1
    out = s * (1 + vat)
    if n == 0:
        return 0
    mean = out / n
    msg = "total=" + str(out)
    print(msg)
    return mean
