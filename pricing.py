"""JPY-to-IDR estimates for the admin calculator."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def parse_rate(value: str, maximum: int = 1000000) -> Decimal:
    try:
        rate = Decimal(value.strip())
        if not rate.is_finite() or rate <= 0 or rate > maximum or rate.as_tuple().exponent < -4:
            raise ValueError
        return rate
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError("Enter a valid rate greater than zero, with up to four decimal places.") from exc


def calculate(price: str, quantity: str, rate: str, shop_type: str = "non_mercari"):
    if not price.isascii() or not price.isdigit() or len(price) > 9:
        raise ValueError("Enter a whole-yen item price of zero or more.")
    if not quantity.isascii() or not quantity.isdigit() or not 1 <= int(quantity) <= 10000:
        raise ValueError("Enter a quantity between 1 and 10,000.")
    amount = Decimal(int(price)) * parse_rate(rate) * int(quantity)
    items = int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if shop_type not in ("mercari", "non_mercari"):
        raise ValueError("Choose Mercari or non-Mercari.")
    fee = (8000 if shop_type == "mercari" else 15000) * int(quantity)
    return items, fee, items + fee


def calculate_handcarry(price: str, quantity: str, rate: str, weight: str, account_rate: str, currency: str):
    items, _, _ = calculate(price, quantity, rate)
    try:
        grams = Decimal(weight.strip())
        if not grams.is_finite() or grams <= 0 or grams > 10000000 or grams.as_tuple().exponent < -4:
            raise ValueError
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError("Enter a valid weight in grams greater than zero.") from exc
    if currency not in ("IDR", "JPY"):
        raise ValueError("Choose IDR or JPY for the account rate.")
    charge = grams / Decimal(1000) * parse_rate(account_rate, maximum=1000000000)
    if currency == "JPY":
        charge *= parse_rate(rate)
    fee = int(charge.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    return items, fee, items + fee
