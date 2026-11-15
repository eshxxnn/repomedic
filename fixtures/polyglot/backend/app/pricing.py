def discount(total: float, pct: float) -> float:
    """Return total reduced by pct percent."""
    return total - total * pct / 100

def checkout(total):
    return discount(total, 10)
