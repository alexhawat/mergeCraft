def apply_charge(currency, amount):
    if amount <= 0:
        raise ValueError('amount must be positive')
    return (currency, amount)
