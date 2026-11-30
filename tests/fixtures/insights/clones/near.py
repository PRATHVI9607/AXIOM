# fixture: same function plus one added line (near clone)
def compute_totals_v2(items, tax):
    total = 0
    count = 0
    for item in items:
        price = item["price"] * item["qty"]
        if price > 100:
            price = price * 0.9
        total = total + price
        count = count + 1
    result = total * (1 + tax)
    if count == 0:
        return 0
    average = result / count
    audit = round(average, 2)
    log = "total=" + str(result)
    print(log)
    return average
