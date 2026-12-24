from pkg.billing.charge import apply_charge

def post_charge(currency, cents):
    posted = apply_charge(currency, cents)
    return posted[0].upper()
