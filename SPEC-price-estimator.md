# Spec: Price Estimator

Status: approved.

## Objective

Provide a public warehouse price estimate and an admin calculator for warehouse and handcarry orders. All totals are displayed in IDR.

## Scope and behavior

- The admin maintains the existing JPY-to-IDR rate. Both calculators use the saved rate and explain when it has not been set.
- Customers can use the warehouse calculator without an account. Handcarry calculations are available only to the admin.
- A warehouse estimate uses the JPY price, quantity, saved exchange rate, and shop type. The fee is Rp8,000 per item for Mercari and Rp15,000 per item for non-Mercari orders. Display the item cost, fee, and total. Shipping is not included.
- A handcarry estimate uses the JPY item price, quantity, exact weight in grams, a handcarry account's rate per kilogram, and the saved exchange rate. The account rate may be entered in IDR or JPY. Convert a JPY account charge to IDR using the saved exchange rate. There is no per-item jastip fee for handcarry.
- Show the item cost, weight-based charge, and total separately. Do not round weight up to a weight increment.
- Keep the existing saved exchange rate and existing order records intact.

## Agreed assumptions

- The weight entered represents the total weight of all items in the calculation, rather than the weight of one item multiplied by quantity.
- Admins can save named handcarry accounts and their current rate and currency in the existing database, select an account, or enter a rate manually for a one-off estimate. Updating an account affects future estimates; estimates are not stored as order prices.
- Calculate with decimal arithmetic and round the final IDR amounts to the nearest rupiah.

## Boundaries

- Estimates are informational and do not modify orders or initiate payment.
- Account-rate management and handcarry calculations require admin access.
- Customer order lookup and payment verification are outside this scope.

## Acceptance criteria

1. At Rp110 per ¥1, two ¥1,000 Mercari items produce Rp220,000 item cost, Rp16,000 fees, and Rp236,000 total. Non-Mercari fees for the same quantity are Rp30,000.
2. At Rp110 per ¥1, a ¥1,000 item weighing 500 g with a handcarry rate of Rp200,000/kg totals Rp210,000. With a rate of ¥2,000/kg, it totals Rp220,000.
3. An unauthenticated visitor can calculate warehouse estimates but cannot manage account rates or use the admin calculator.
4. Missing or invalid inputs produce a clear error; a missing exchange rate is not treated as zero.
5. Rates persist across restarts, and existing orders and settings remain available.

## Verification

Run `.venv/bin/python -m pytest -q` and `.venv/bin/python -m ruff check .`; check public and admin calculation flows in the browser.
