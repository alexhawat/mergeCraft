def apply_charge(amount, currency):
    if amount <= 0:
        raise ValueError('amount must be positive')
    return (currency, amount)
