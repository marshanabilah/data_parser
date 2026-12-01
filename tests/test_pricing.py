import pytest

from pricing import calculate, calculate_handcarry, parse_rate


def test_warehouse_mercari_and_handcarry():
    assert calculate('1000', '2', '110', 'mercari') == (220000, 16000, 236000)
    assert calculate_handcarry('1000', '1', '110', '500', '200000', 'IDR') == (110000, 100000, 210000)
    assert calculate_handcarry('1000', '1', '110', '500', '2000', 'JPY') == (110000, 110000, 220000)
    assert calculate_handcarry('1000', '2', '110', '250.5', '2000000', 'IDR') == (220000, 501000, 721000)


@pytest.mark.parametrize('weight,rate,currency', [('0', '1000', 'IDR'), ('NaN', '1000', 'IDR'), ('500', '-1', 'IDR'), ('500', '1000', 'USD')])
def test_handcarry_rejects_invalid_inputs(weight, rate, currency):
    with pytest.raises(ValueError):
        calculate_handcarry('1000', '1', '110', weight, rate, currency)


def test_calculate_per_item_fee_and_quantity():
    assert calculate("1000", "2", "110") == (220000, 30000, 250000)


def test_fractional_rate_rounds_total_item_cost_to_nearest_rupiah():
    assert calculate("1", "1", "110.5") == (111, 15000, 15111)


@pytest.mark.parametrize("rate", ["", "0", "-1", "NaN", "Infinity", "1.12345"])
def test_reject_invalid_rate(rate):
    with pytest.raises(ValueError):
        parse_rate(rate)


@pytest.mark.parametrize("price,quantity", [("-1", "1"), ("1.5", "1"), ("100", "0"), ("100", "-1")])
def test_reject_invalid_estimate_inputs(price, quantity):
    with pytest.raises(ValueError):
        calculate(price, quantity, "110")
