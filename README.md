# nitipyuq dashboard

A local dashboard for managing jastip orders from Japan. The admin can parse and review orders, import a CSV exported from Google Sheets, manage shops and shipping suggestions, track statuses, and calculate estimates. Customers can use the public warehouse estimator without an account. Customer order lookup and payment verification are not implemented yet.

## Run locally

Install Python dependencies once:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

Create your local settings once:

```sh
.venv/bin/python dashboard_setup.py --write-env
```

Choose an admin password and optionally enter your OpenRouter API key. The command creates a private `.env` file and does not overwrite an existing one. The dashboard automatically loads this file when it starts. See [.env.example](.env.example) for the available settings and [DASHBOARD-SETUP.md](DASHBOARD-SETUP.md) for more detail.

Start the dashboard:

```sh
.venv/bin/uvicorn dashboard:app_factory --factory --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> and choose Admin sign in to access the dashboard. Press Control+C in the terminal to stop it. Existing orders and settings are stored in `dashboard.sqlite3` by default; keep a backup of this file.

## Calculators

Set the JPY-to-IDR exchange rate using the control at the top of the admin dashboard. Warehouse estimates add Rp8,000 per Mercari item or Rp15,000 per non-Mercari item; shipping is excluded. The customer calculator is limited to warehouse estimates.

The admin handcarry calculator uses the exact total weight in grams and a rate per kilogram in IDR or JPY, without a per-item fee. Handcarry account rates can be saved and reused, or entered for one calculation.

## Orders and imports

Order parsing uses `openrouter/free` and requires `OPENROUTER_API_KEY` in `.env`. Review parsed details and enter missing JPY prices before saving. The Orders page supports search and filters; Needs review identifies imported records whose shop is unknown.

For existing spreadsheets, export the order list as CSV and use Import CSV. Review the rows before saving. Each CSV row remains a separate record, and original sheet values are preserved. Imports do not use AI. See [DASHBOARD-SETUP.md](DASHBOARD-SETUP.md) for date and duplicate-import behavior.

## Development checks

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
```

The dashboard is intended for local development. Before exposing it publicly, configure HTTPS, trusted proxy handling, persistent storage, and protection against repeated password attempts.
