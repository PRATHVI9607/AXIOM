# fixture: original function
def compute_totals(items, tax):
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
    log = "total=" + str(result)
    print(log)
    return average
