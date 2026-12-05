"""Single-admin dashboard access."""

import hashlib
import hmac
import html
import os
import re
import secrets
import sqlite3
import time
import asyncio
from datetime import date, datetime
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
from csv_orders import parse_csv_orders

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from dashboard_store import DashboardStore, valid_jpy
from dashboard_env import load_dashboard_env
from dashboard_orders import OrderRecord, ProductLine, STATUSES
from dashboard_parser import parse_dashboard_order, quantities_from_message
from dashboard_ui import page as render_page
from link_extractor import PublicProductExtractor, ProductFetchError, UnsafeUrlError
from order_parser import OrderParseError
from order_filters import imported_date, within_dates
from pricing import calculate, calculate_handcarry
from product_urls import extract_product_urls, single_https_host

SESSION_SECONDS = 8 * 60 * 60
LEGACY_STATUSES = {"Arrived WH JP": "Arrived in Japan", "Arrived WH INA": "Arrived in Indonesia"}


def standard_status(status):
    return LEGACY_STATUSES.get(status, status)


def product_link(value: str) -> str:
    value = value.strip()
    try:
        parsed = urlsplit(value)
        if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            return html.escape(value) if value else "—"
        host = parsed.hostname
    except ValueError:
        return html.escape(value) if value else "—"
    return f"<a class='product-link' href='{html.escape(value, quote=True)}' target='_blank' rel='noopener noreferrer' aria-label='Open product at {html.escape(host, quote=True)} (opens in a new tab)'>{html.escape(host)} ↗</a>"


def product_links(value: str) -> str:
    links = extract_product_urls(value)
    return "".join(f"<div>{product_link(link)}</div>" for link in links) if links else product_link(value)


def password_hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000).hex()


def create_app(db_path: str, credential: str, secret: str, secure: bool = True) -> Starlette:
    if not credential or len(secret) < 32:
        raise ValueError("Admin password hash and a session secret of at least 32 characters are required")
    try:
        salt, digest = credential.split(":")
        if len(bytes.fromhex(salt)) < 16 or len(bytes.fromhex(digest)) != 32:
            raise ValueError
    except ValueError as exc:
        raise ValueError("Invalid admin password hash") from exc
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, expires REAL, credential TEXT)")
    store = DashboardStore(db_path)

    def page(content, **kwargs):
        return render_page(content, rate=store.exchange_rate(), **kwargs)

    def token_hash(token: str) -> str:
        return hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()

    def valid(request: Request) -> bool:
        token = request.cookies.get("admin_session", "")
        if not token or len(token) > 200:
            return False
        with sqlite3.connect(db_path) as db:
            row = db.execute("SELECT expires, credential FROM sessions WHERE id = ?", (token_hash(token),)).fetchone()
        return bool(row and row[0] > time.time() and hmac.compare_digest(row[1], token_hash(credential)))

    def csrf(request: Request) -> bool:
        origin = request.headers.get("origin")
        return bool(origin and origin == str(request.base_url).rstrip("/"))

    async def public(request: Request):
        return page("<h1>Something lovely is on its way.</h1><p>Estimate your warehouse order in rupiah.</p><p><a class='button' href='/calculator'>Calculate an estimate</a></p><a href='/login'>Admin sign in</a>", title="Welcome", public=True)

    async def login(request: Request):
        if request.method == "POST":
            if not csrf(request):
                return HTMLResponse("Invalid request", status_code=403)
            if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
                return HTMLResponse("Invalid request", status_code=400)
            body = await request.body()
            if len(body) > 4096:
                return HTMLResponse("Invalid request", status_code=400)
            password = parse_qs(body.decode("utf-8", errors="replace")).get("password", [""])[0]
            if len(password) <= 1024 and hmac.compare_digest(password_hash(password, salt), digest):
                token = secrets.token_urlsafe(32)
                with sqlite3.connect(db_path) as db:
                    db.execute("DELETE FROM sessions WHERE expires <= ? OR credential != ?", (time.time(), token_hash(credential)))
                    db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash(token), time.time() + SESSION_SECONDS, token_hash(credential)))
                response = RedirectResponse("/admin", status_code=303)
                response.set_cookie("admin_session", token, max_age=SESSION_SECONDS, httponly=True, secure=secure, samesite="strict")
                return response
            return page("<h1>Let's try that again.</h1><p>That password didn't match.</p><a href='/login'>Back to sign in</a>", title="Sign in", status_code=401, public=True)
        return page("<h1>Welcome back.</h1><p>Sign in to manage your jastip orders.</p><form method='post'><label>Password <input name='password' type='password' autocomplete='current-password' required></label><button>Sign in</button></form>", title="Sign in", public=True)

    async def admin(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        count = len(store.search()) + len(store.imported())
        content = f"<span class='eyebrow'>Your workspace</span><h1>Good to see you.</h1><p class='intro'>A little home for all your jastip orders, from purchase to delivery.</p><div class='banner'><div><span class='eyebrow'>Ready when you are</span><h2>Let's get your orders organised.</h2><p>Paste an order collection and check the details before saving.</p></div><a class='button' href='/admin/intake'>Parse an order</a></div><div class='section-title'><div><span class='eyebrow'>At a glance</span><h2>Your order desk</h2></div><span class='hint'>{count} saved {'record' if count == 1 else 'records'}</span></div><div class='actions'><a class='action-card' href='/admin/orders'><span class='tag'>Track &amp; update</span><h2>Orders</h2><p>Find an item and follow its journey from Japan to Indonesia.</p><span class='go'>View orders →</span></a><a class='action-card' href='/admin/shops'><span class='tag'>Your preferences</span><h2>Shop settings</h2><p>Set link rules and suggested shipping fees for each shop.</p><span class='go'>Manage shops →</span></a></div><form action='/logout' method='post'><button>Sign out</button></form>"
        return page(content, title="Overview", active="overview")

    async def get_form(request: Request, max_bytes=65536):
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise ValueError("Invalid form")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ValueError("Form too large. Split the CSV into smaller files and try again.")
        return parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)

    async def intake(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        if request.method == "GET":
            return page("<span class='eyebrow'>New order</span><h1>Let's add an order.</h1><p class='intro'>Paste one customer's order from one shop. We'll identify the shop and let you review it before saving.</p><form method='post'><label>LINE display name <input name='line_name' required></label><label>Order collection <textarea name='message' required></textarea></label><button>Parse and review</button></form>", title="Parse an order", active="intake")
        if not csrf(request):
            return HTMLResponse("Invalid request", status_code=403)
        try:
            form = await get_form(request)
            line_name, message = (form.get(key, [""])[0].strip() for key in ("line_name", "message"))
            key = os.environ.get("OPENROUTER_API_KEY", "").strip()
            if not line_name or not message or not key:
                raise ValueError("LINE name, order text, and OPENROUTER_API_KEY are required.")
            shop, parsed = await asyncio.to_thread(parse_dashboard_order, message, key, display_name=line_name)
            settings = next((row for row in store.shops() if shop and row[0].casefold() == shop.casefold()), None)
            if settings:
                shop = settings[0]
            if len(parsed) > 20:
                raise ValueError("A submission may contain at most 20 links.")
            async with httpx.AsyncClient(trust_env=False) as client:
                extractor = PublicProductExtractor(client)
                details = []
                quantities = quantities_from_message(message)
                for item, quantity in zip(parsed, quantities):
                    host = (urlsplit(item.link).hostname or "").lower()
                    if (shop or "").casefold() == "mercari" or host == "mercari.com" or host.endswith(".mercari.com"):
                        quantity = 1
                    override = item.items_override
                    if override and re.fullmatch(r"\s*\d+\s*(?:pcs?|pieces?)\s*", override, re.IGNORECASE):
                        override = None
                    try:
                        result = await extractor.extract(item.link)
                        name, price = override or result.items or "", item.nominal_override or result.nominal or ""
                    except UnsafeUrlError:
                        raise ValueError("A link is not a safe public HTTPS page")
                    except ProductFetchError:
                        name, price = override or "", item.nominal_override or ""
                    # Only unambiguous whole-yen amounts are suggested for confirmation.
                    match = re.fullmatch(r"\s*(?:¥|￥|JPY\s*)?([0-9,]+)(?:\s*円)?\s*", price, re.IGNORECASE)
                    yen = match.group(1).replace(",", "") if match else ""
                    details.append((item, name, yen, quantity))
            def esc(value):
                return html.escape(str(value), quote=True)
            fields = f"<input type='hidden' name='token' value='{secrets.token_urlsafe(32)}'><input type='hidden' name='suggested_shop' value='{esc(shop or '')}'><label>LINE name <input name='line_name' value='{esc(line_name)}' required></label><label>Shop (check the detected name) <input id='preview-shop' name='shop' value='{esc(shop or '')}' maxlength='100' required></label><label>For a new shop, links per order <select name='allows_multiple'><option value='0'>One link</option><option value='1'>Multiple links</option></select></label><p>Existing shops use their saved link rule. For a new shop, the selected rule will be saved with this order.</p><label>Order date <input type='date' name='order_date' value='{datetime.now(ZoneInfo('Asia/Jakarta')).date()}' required></label>"
            fee = "" if not settings or settings[2] is None else str(settings[2])
            fields += f"<input type='hidden' name='suggested_fee' value='{fee}'><label>Shipping per record (JPY) <input id='preview-shipping' name='shipping' type='number' min='0' value='{fee}'></label><label class='remember-domain'><input type='checkbox' name='shipping_verified' value='yes'> If I changed the shop, I have checked the shipping fee.</label>"
            for item, name, yen, quantity in details:
                warning = "<p>This link already exists in an order.</p>" if store.has_link(item.link) else ""
                host = (urlsplit(item.link).hostname or "").lower()
                price_note = "<p>CDJapan also shows a Japan tax-included price. Check which price applies to your order.</p>" if host in ("cdjapan.co.jp", "www.cdjapan.co.jp") and yen else ""
                quantity_note = "<p>Quantity is unclear. Please enter it.</p>" if quantity is None else ""
                fields += f"<fieldset><legend>Product</legend>{warning}<label>Link <input name='link' value='{esc(item.link)}' readonly></label><label>Name <input name='name' value='{esc(name)}' required></label><label>Price per item (JPY) <input name='price' type='number' min='0' value='{esc(yen)}' required></label>{price_note}<label>Quantity <input name='quantity' type='number' min='1' value='{esc(quantity if quantity is not None else '')}' required></label>{quantity_note}</fieldset>"
            script = "<script>const shop=document.getElementById('preview-shop'); const fee=document.getElementById('preview-shipping'); const initial=shop.value.trim().toLowerCase(); shop.addEventListener('input',()=>{if(shop.value.trim().toLowerCase()!==initial){fee.value='';}});</script>"
            return page("<span class='eyebrow'>Almost there</span><h1>Review your order.</h1><p class='intro'>Check the details before saving.</p><form method='post' action='/admin/confirm'>" + fields + "<button>Confirm and save</button></form><a href='/admin/intake'>Cancel</a>" + script, title="Review order", active="intake")
        except (ValueError, OrderParseError) as exc:
            return page("<h1>Could not parse this order.</h1><p>" + html.escape(str(exc)) + "</p><a href='/admin/intake'>Try again</a>", title="Parsing problem", active="intake", status_code=400)

    async def confirm(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        if not csrf(request):
            return HTMLResponse("Invalid request", status_code=403)
        try:
            form = await get_form(request)
            def one(key):
                return form[key][0].strip()
            shop = one("shop")
            setting = next((row for row in store.shops() if row[0].casefold() == shop.casefold()), None)
            rule = one("allows_multiple") if not setting else str(setting[1])
            if rule not in ("0", "1") or not shop or len(shop) > 100:
                raise ValueError("Invalid shop")
            if setting:
                shop = setting[0]
            multiple = rule == "1"
            names, links, prices, quantities = (form[key] for key in ("name", "link", "price", "quantity"))
            dns = [one("line_name")] * len(names)
            if not names or len(names) > 20 or len({len(names), len(links), len(prices), len(quantities)}) != 1:
                raise ValueError("Invalid product fields")
            products = [ProductLine(name, link, int(price), int(qty)) for name, link, price, qty in zip(names, links, prices, quantities)]
            if multiple and len(set(dns)) != 1:
                raise ValueError("Orders must have one DN Line")
            shipping = int(one("shipping")) if one("shipping") else None
            suggested_shop = form.get("suggested_shop", [""])[0].strip()
            suggested_fee = form.get("suggested_fee", [""])[0].strip()
            if suggested_shop and suggested_fee and shop.casefold() != suggested_shop.casefold() and one("shipping") == suggested_fee and form.get("shipping_verified", [""])[0] != "yes":
                raise ValueError("Check the shipping fee for the changed shop before saving.")
            groups = [(dns[0], tuple(products))] if multiple else [(dn, (product,)) for dn, product in zip(dns, products)]
            records = [OrderRecord(date.fromisoformat(one("order_date")), one("line_name"), dn, shop, multiple, shipping, lines) for dn, lines in groups]
            ids = store.save(one("token"), records, (shop, multiple) if not setting else None)
            return page("<span class='eyebrow'>All done</span><h1>Order saved.</h1><p>Item IDs: " + ", ".join(map(str, ids)) + "</p><a class='button' href='/admin/orders'>View orders</a>", title="Order saved", active="orders")
        except (ValueError, KeyError, StopIteration, OverflowError) as exc:
            message = str(exc) if str(exc) == "Check the shipping fee for the changed shop before saving." else "Invalid order. Return to the preview and check all fields."
            return page(f"<h1>Could not save this order</h1><p role='alert'>{html.escape(message)}</p><button type='button' onclick='history.back()'>Back to review</button>", title="Order problem", active="intake", status_code=400)

    async def estimate(request: Request, public: bool):
        if not public and not valid(request):
            return RedirectResponse("/login", status_code=303)
        error = result = ""
        values = {"price": "", "quantity": "1", "shop_type": "non_mercari", "weight": "", "account": "", "account_rate": "", "currency": "IDR"}
        mode = "warehouse" if public else request.query_params.get("mode", "warehouse")
        if request.method == "POST":
            if not csrf(request):
                return HTMLResponse("Invalid request", status_code=403)
            try:
                form = await get_form(request)
                for key in values:
                    values[key] = form.get(key, [values[key]])[0].strip()
                mode = "warehouse" if public else form.get("mode", ["warehouse"])[0]
                if mode not in ("warehouse", "handcarry"):
                    raise ValueError("Choose a calculator.")
                rate = store.exchange_rate()
                if rate is None:
                    raise ValueError("Set the exchange rate before calculating." if not public else "The exchange rate has not been set yet. Please try again later.")
                if mode == "warehouse":
                    items, fee, total = calculate(values["price"], values["quantity"], rate, values["shop_type"])
                    fee_label = "Order fee"
                else:
                    account_rate, currency = values["account_rate"], values["currency"]
                    if values["account"]:
                        account = next((entry for entry in store.handcarry_accounts() if entry[0] == values["account"]), None)
                        if not account:
                            raise ValueError("Select an available handcarry account.")
                        _, account_rate, currency = account
                    items, fee, total = calculate_handcarry(values["price"], values["quantity"], rate, values["weight"], account_rate, currency)
                    fee_label = "Handcarry charge"
                def rupiah(number):
                    return f"Rp{number:,}".replace(",", ".")
                note = "<p>Shipping is not included.</p>" if mode == "warehouse" else "<p>No per-item jastip fee is included.</p>"
                result = f"<section aria-live='polite'><h2>Estimated total: {rupiah(total)}</h2><p>Item cost: {rupiah(items)} · {fee_label}: {rupiah(fee)} · Rate: Rp{html.escape(rate)} per ¥1</p>{note}</section>"
            except ValueError as exc:
                error = f"<p role='alert'>{html.escape(str(exc))}</p>"
        if mode not in ("warehouse", "handcarry") or public:
            mode = "warehouse"
        def esc(value):
            return html.escape(str(value), quote=True)
        def selected(key, value):
            return " selected" if values[key] == value else ""
        tabs = "" if public else (f"<nav class='order-tabs' aria-label='Calculator type'><a href='/admin/calculator?mode=warehouse'{' aria-current=page' if mode == 'warehouse' else ''}>Warehouse</a><a href='/admin/calculator?mode=handcarry'{' aria-current=page' if mode == 'handcarry' else ''}>Handcarry</a></nav>")
        fields = (f"<input type='hidden' name='mode' value='{mode}'><label>Item price (JPY) <input name='price' type='number' min='0' step='1' value='{esc(values['price'])}' required></label>"
                  f"<label>Quantity <input name='quantity' type='number' min='1' max='10000' step='1' value='{esc(values['quantity'])}' required></label>")
        if mode == "warehouse":
            fields += f"<label>Shop type <select name='shop_type'><option value='mercari'{selected('shop_type', 'mercari')}>Mercari · Rp8,000 per item</option><option value='non_mercari'{selected('shop_type', 'non_mercari')}>Non-Mercari · Rp15,000 per item</option></select></label>"
        else:
            accounts = "".join(f"<option value='{esc(name)}'{selected('account', name)}>{esc(name)} · {esc(currency)} {esc(account_rate)} / kg</option>" for name, account_rate, currency in store.handcarry_accounts())
            fields += (f"<label>Total weight (grams) <input name='weight' type='number' min='0.0001' step='any' value='{esc(values['weight'])}' required></label>"
                       f"<label>Handcarry account <select name='account'><option value=''>Enter a one-off rate</option>{accounts}</select></label>"
                       f"<label>One-off rate per kg <input name='account_rate' type='number' min='0.0001' step='any' value='{esc(values['account_rate'])}'></label>"
                       f"<label>One-off rate currency <select name='currency'><option value='IDR'{selected('currency', 'IDR')}>IDR</option><option value='JPY'{selected('currency', 'JPY')}>JPY</option></select></label>"
                       "<p>When an account is selected, its saved rate is used. <a href='/admin/handcarry-accounts'>Manage accounts</a></p>")
        title = "Warehouse estimate" if public else "Jastip calculator"
        content = f"<h1>{title}</h1><p class='intro'>Estimate your order in rupiah using the saved exchange rate.</p>{tabs}{error}<form method='post'>{fields}<button>Calculate estimate</button></form>{result}"
        if public:
            content += "<p><a href='/'>Back to home</a></p>"
        return page(content, title=title, active="calculator", public=public)

    async def calculator(request: Request):
        return await estimate(request, False)

    async def public_calculator(request: Request):
        return await estimate(request, True)

    async def handcarry_accounts(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        error = ""
        if request.method == "POST":
            if not csrf(request):
                return HTMLResponse("Invalid request", status_code=403)
            try:
                form = await get_form(request)
                action = form.get("action", ["add"])[0]
                if action == "delete":
                    store.delete_handcarry_account(form.get("name", [""])[0])
                elif action in ("add", "edit"):
                    original = form.get("original_name", [""])[0] if action == "edit" else None
                    store.set_handcarry_account(form.get("name", [""])[0], form.get("rate", [""])[0], form.get("currency", [""])[0], original)
                else:
                    raise ValueError("Invalid action.")
                return RedirectResponse("/admin/handcarry-accounts?" + urlencode({"saved": action}), status_code=303)
            except ValueError as exc:
                error = f"<p role='alert' class='account-error'>{html.escape(str(exc))}</p>"
        def esc(value):
            return html.escape(str(value), quote=True)
        records = []
        for name, rate, currency in store.handcarry_accounts():
            idr_selected = " selected" if currency == "IDR" else ""
            jpy_selected = " selected" if currency == "JPY" else ""
            records.append(f"<article class='account-record'><div class='account-summary'><div><h3>{esc(name)}</h3><p>{esc(currency)} {esc(rate)} <span>per kg</span></p></div><details><summary>Edit <span class='sr-only'>{esc(name)}</span></summary><form method='post' class='account-edit'><input type='hidden' name='action' value='edit'><input type='hidden' name='original_name' value='{esc(name)}'><label>Account name <input name='name' maxlength='100' value='{esc(name)}' required></label><label>Rate per kg <input name='rate' type='number' min='0.0001' step='any' value='{esc(rate)}' required></label><label>Currency <select name='currency'><option value='IDR'{idr_selected}>IDR</option><option value='JPY'{jpy_selected}>JPY</option></select></label><button>Save changes</button></form></details></div><form method='post' class='account-delete' onsubmit='return confirm(&quot;Delete this handcarry account?&quot;)'><input type='hidden' name='action' value='delete'><input type='hidden' name='name' value='{esc(name)}'><button aria-label='Delete {esc(name)}'>Delete</button></form></article>")
        messages = {"add": "Account added.", "edit": "Changes saved.", "delete": "Account deleted."}
        message = messages.get(request.query_params.get("saved", ""))
        saved = f"<p class='save-notice' role='status'>{message}</p>" if message else ""
        listing = "".join(records) if records else "<p class='empty-state'>No accounts saved yet. Add one above to use it in the calculator.</p>"
        content = ("<span class='eyebrow'>Your handcarry rates</span><h1>Handcarry accounts</h1><p class='intro'>Keep your account rates in one place and choose one when calculating.</p>" + saved + error
                   + "<h2>Add an account</h2><form method='post' class='account-add'><input type='hidden' name='action' value='add'><label>Account name <input name='name' maxlength='100' required></label><label>Rate per kg <input name='rate' type='number' min='0.0001' step='any' required></label><label>Currency <select name='currency'><option value='IDR'>IDR</option><option value='JPY'>JPY</option></select></label><button>Add account</button></form>"
                   + f"<div class='account-heading'><h2>Saved accounts</h2><span>{len(records)} saved</span></div><div class='account-list'>{listing}</div>" + "<p><a href='/admin/calculator?mode=handcarry'>← Back to handcarry calculator</a></p>")
        return page(content, title="Handcarry accounts", active="calculator")

    async def exchange_rate(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        error = ""
        if request.method == "POST":
            if not csrf(request):
                return HTMLResponse("Invalid request", status_code=403)
            try:
                form = await get_form(request)
                store.set_exchange_rate(form.get("rate", [""])[0])
                return RedirectResponse("/admin/rate", status_code=303)
            except ValueError as exc:
                error = f"<p role='alert'>{html.escape(str(exc))}</p>"
        rate = store.exchange_rate()
        current = f"Current saved rate: Rp{html.escape(rate)} per ¥1." if rate is not None else "No rate has been saved yet."
        content = ("<span class='eyebrow'>Pricing settings</span><h1>Exchange rate</h1>"
                   f"<p class='intro'>{current} Update this whenever your rate changes.</p>" + error
                   + "<form method='post'><label>IDR per ¥1 <input name='rate' type='number' min='0.0001' step='0.0001' "
                   + f"value='{html.escape(rate or '', quote=True)}' required></label><button>Save rate</button></form>"
                   + "<p><a href='/admin/calculator'>Go to calculator</a></p>")
        return page(content, title="Exchange rate")

    async def import_csv(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        if request.method == "GET":
            return page("<span class='eyebrow'>From Google Sheets</span><h1>Import orders</h1><p class='intro'>Choose an exported CSV or paste its contents. You'll review the rows before saving. Imports stay on this server and do not use AI.</p><form method='post'><label>CSV file <input type='file' accept='.csv,text/csv' id='csv-file'></label><label>CSV contents <textarea name='csv' id='csv-content' required></textarea></label><label>Year for dates without a year (optional) <input type='number' name='assumed_year' min='1' max='9999' placeholder='e.g. 2026'></label><p>Enter a year only if it applies to the yearless dates in this file. Original date text stays unchanged.</p><button>Review CSV</button></form><script>document.getElementById('csv-file').addEventListener('change', async function () { if (this.files[0]) document.getElementById('csv-content').value = await this.files[0].text(); });</script>", title="Import CSV", active="import")
        if not csrf(request):
            return HTMLResponse("Invalid request", status_code=403)
        try:
            form = await get_form(request, max_bytes=4 * 1024 * 1024)
            source = form.get("csv", [""])[0]
            year_text = form.get("assumed_year", [""])[0].strip()
            if year_text and (not year_text.isascii() or not year_text.isdigit() or not 1 <= int(year_text) <= 9999):
                raise ValueError("Enter a valid year between 1 and 9999, or leave it blank.")
            assumed_year = int(year_text) if year_text else None
            records = parse_csv_orders(source)
            if form.get("confirm", [""])[0] == "yes":
                ids = store.import_orders(records, assumed_year=assumed_year)
                renumbered = sum(order_id != int(row["Order No."]) for order_id, row in zip(ids, records))
                return page(f"<h1>Import complete.</h1><p>{len(records)} orders saved; {renumbered} received a new item ID. Original order numbers remain in each record. Known shops are identified from product links; unknown shops need review.</p><a class='button' href='/admin/orders'>View orders</a>", title="Import complete", active="orders")
            def esc(value):
                return html.escape(str(value), quote=True)
            rows = "".join(f"<tr><td>{esc(r['Order No.'])}</td><td>{esc(r['DN Line'])}</td><td>{esc(r['Items'])}</td><td>{esc(r['Nominal']) if r['Nominal'].strip() else 'Needs review'}</td><td>{esc(r['Status'])}</td></tr>" for r in records)
            year_note = f"Year used for yearless dates: {assumed_year}." if assumed_year else "No year selected for yearless dates; they will be excluded from date filters."
            body = "<h1>Review CSV</h1><p>Each row becomes a separate order. Repeated or existing order numbers receive new item IDs; the original numbers stay available for reference. Dates are kept exactly as provided. Known shops are matched from links on import; unknown shops need review. Blank prices remain visible.</p><p>" + year_note + "</p><div class='shop-table-wrap'><table class='shop-table'><thead><tr><th>Original order number</th><th>LINE name</th><th>Item</th><th>Price (JPY)</th><th>Original status</th></tr></thead><tbody>" + rows + "</tbody></table></div><form method='post'><input type='hidden' name='confirm' value='yes'><input type='hidden' name='assumed_year' value='" + esc(year_text) + "'><input type='hidden' name='csv' value='" + esc(source) + "'><button>Confirm import</button></form><a href='/admin/import'>Cancel</a>"
            return page(body, title="Review CSV", active="import")
        except ValueError as exc:
            return page("<h1>Could not import CSV</h1><p>" + html.escape(str(exc)) + "</p><a href='/admin/import'>Try again</a>", title="Import problem", active="import", status_code=400)

    async def orders(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        form = {}
        save_error = ""
        error_id = None
        if request.method == "POST":
            if not csrf(request):
                return HTMLResponse("Invalid request", status_code=403)
            try:
                form = await get_form(request)
                if form.get("action", [""])[0] == "delete":
                    updated = store.delete_order(int(form["id"][0]), form.get("kind", [""])[0])
                elif form.get("kind", [""])[0] == "imported":
                    updated = store.update_imported(int(form["id"][0]), form["shop"][0], form["nominal"][0], new_rule=form.get("new_rule", [""])[0], remember_domain=form.get("remember_domain", [""])[0] == "yes", status=form.get("status", [""])[0])
                else:
                    updated = store.set_status(int(form["id"][0]), form["status"][0])
                if not updated:
                    raise ValueError("Unknown order")
            except (ValueError, KeyError) as exc:
                save_error = str(exc) if isinstance(exc, ValueError) else "A required field is missing."
                try:
                    error_id = int(form.get("id", [""])[0])
                except ValueError:
                    pass
            else:
                params = {"deleted": "1"} if form.get("action", [""])[0] == "delete" else {"saved": "1"}
                if form.get("view", [""])[0] == "review":
                    params["view"] = "review"
                if form.get("q", [""])[0].strip():
                    params["q"] = form["q"][0][:200]
                for field in ("filter_shop", "filter_status", "filter_price", "date_from", "date_to"):
                    if form.get(field, [""])[0].strip():
                        params[field] = form[field][0][:100]
                return RedirectResponse("/admin/orders?" + urlencode(params), status_code=303)
        def view_value(key):
            return form.get(key, [""])[0] if save_error else request.query_params.get(key, "")
        query = view_value("q")[:200]
        review_only = view_value("view") == "review"
        filters = {key: view_value(key)[:100].strip() for key in ("filter_shop", "filter_status", "filter_price", "date_from", "date_to")}
        filters["filter_status"] = standard_status(filters["filter_status"])
        filter_error = ""
        try:
            start = date.fromisoformat(filters["date_from"]) if filters["date_from"] else None
            end = date.fromisoformat(filters["date_to"]) if filters["date_to"] else None
            if start and end and start > end:
                raise ValueError
        except ValueError:
            start = end = None
            filter_error = "Please use a valid date range, with the start before the end."
        imported = store.imported()
        native = store.search()
        known_shops = {name.casefold() for name, _, _ in store.shops()}
        review_count = sum(shop.strip().casefold() not in known_shops for _, _, shop, _ in imported)
        result = []
        def esc(value):
            return html.escape(str(value), quote=True)
        view_fields = f"<input type='hidden' name='view' value='{'review' if review_only else 'all'}'><input type='hidden' name='q' value='{esc(query)}'>" + "".join(f"<input type='hidden' name='{key}' value='{esc(value)}'>" for key, value in filters.items())
        def delete_form(order_id, kind):
            return f"<form method='post' class='delete-order' onsubmit='return confirm(&quot;Delete this order?&quot;)'>{view_fields}<input type='hidden' name='action' value='delete'><input type='hidden' name='kind' value='{kind}'><input type='hidden' name='id' value='{order_id}'><button type='submit'>Delete order</button></form>"
        def matches(shop, status, missing_price, order_date):
            return (not filter_error
                    and (not filters["filter_shop"] or (filters["filter_shop"] == "__unknown__" and shop.strip().casefold() not in known_shops) or shop.casefold() == filters["filter_shop"].casefold())
                    and (not filters["filter_status"] or status == filters["filter_status"])
                    and (filters["filter_price"] != "missing" or missing_price)
                    and within_dates(order_date, start, end))
        if not review_only:
            for order_id, order_date, name, dn, shop, shipping, status in store.search(query):
                if not matches(shop, status, False, imported_date(order_date)):
                    continue
                products = store.products(order_id)
                lines = "".join(f"<li>{esc(title)} — ¥{price} × {quantity} {product_link(link)}</li>" for title, link, price, quantity in products)
                link_markup = "".join(f"<div>{product_link(link)}</div>" for _, link, _, _ in products) or "—"
                summary = products[0][0] + (f" + {len(products) - 1} more" if len(products) > 1 else "") if products else "No product"
                options = "".join(f"<option{' selected' if state == status else ''}>{esc(state)}</option>" for state in STATUSES)
                details = f"<button type='button' class='open-order' data-dialog='order-{order_id}'>Details &amp; update</button><dialog id='order-{order_id}' aria-labelledby='title-{order_id}'><div class='dialog-heading'><h2 id='title-{order_id}'>Item #{order_id}</h2><button type='button' class='close-order' aria-label='Close'>×</button></div><div class='order-details'><p>Shop: {esc(shop)} · Shipping: {esc(shipping if shipping is not None else 'not set')} JPY</p><ul>{lines}</ul><form method='post'>{view_fields}<input type='hidden' name='id' value='{order_id}'><label>Status <select name='status'>{options}</select></label><button>Update status</button></form>{delete_form(order_id, 'native')}</div></dialog>"
                result.append((order_id, f"<tr><td>#{order_id}</td><td>{esc(order_date)}</td><td>{esc(name)}</td><td>{esc(summary)}</td><td class='link-cell'>{link_markup}</td><td>{esc(status)}</td><td>{details}</td></tr>"))
        for order_id, row, shop, nominal in store.imported(query):
            needs_review = shop.strip().casefold() not in known_shops
            if review_only and not needs_review:
                continue
            current_status = row.get('_current_status')
            display_status = standard_status(current_status or row['Status'])
            if not matches(shop, display_status, not valid_jpy(nominal), imported_date(row['Date'], row.get('_assumed_year'))):
                continue
            failed = save_error and error_id == order_id and form.get("kind", [""])[0] == "imported"
            if failed:
                shop = form.get("shop", [""])[0]
                nominal = form.get("nominal", [""])[0]
                current_status = form.get("status", [""])[0] or None
            details = "".join(f"<div><dt>{esc(label)}</dt><dd>{product_links(row[key]) if key == 'Link' else esc(row[key]) or '—'}</dd></div>" for key, label in (("Order No.", "Original order number"), ("Date", "Date"), ("DN Line", "LINE name"), ("Items", "Item"), ("Link", "Product link"), ("Nominal", "Original price"), ("Arrived Date", "Arrived date"), ("Status", "Original status"), ("Box", "Box")))
            details += "".join(f"<div><dt>{esc(column['header'] or 'Extra column')}</dt><dd>{esc(column['value'])}</dd></div>" for column in row.get("Extra columns", []) if column["value"])
            price_note = "<p>Price missing or invalid.</p>" if not valid_jpy(nominal) else ""
            host = single_https_host(row['Link'])
            checked = " checked" if not failed or form.get("remember_domain", [""])[0] == "yes" else ""
            remember = f"<label class='remember-domain'><input type='checkbox' name='remember_domain' value='yes'{checked}> Remember {esc(host)} for this shop and match other unassigned orders</label>" if host else ""
            original_option = f"<option value='' selected>Keep original: {esc(standard_status(row['Status'])) or 'not set'}</option>" if not current_status else ""
            status_options = original_option + "".join(f"<option{' selected' if state == current_status else ''}>{esc(state)}</option>" for state in STATUSES)
            rule = form.get("new_rule", [""])[0] if failed else ""
            one_selected = " selected" if rule == "0" else ""
            multiple_selected = " selected" if rule == "1" else ""
            error_markup = f"<p role='alert'>{esc(save_error)}</p>" if failed else ""
            order_form = f"<button type='button' class='open-order' data-dialog='order-{order_id}'>Details &amp; review</button><dialog id='order-{order_id}' aria-labelledby='title-{order_id}'><div class='dialog-heading'><h2 id='title-{order_id}'>Item #{order_id}</h2><button type='button' class='close-order' aria-label='Close'>×</button></div><div class='order-details'>{error_markup}<details class='original-values'><summary>View original sheet details</summary><dl class='sheet-values'>{details}</dl></details>{price_note}<form method='post'>{view_fields}<input type='hidden' name='kind' value='imported'><input type='hidden' name='id' value='{order_id}'><label>Shop <input name='shop' value='{esc(shop)}' list='known-shops'></label><label>If this shop is new, links per order <select name='new_rule'><option value=''>Choose for a new shop</option><option value='0'{one_selected}>One link</option><option value='1'{multiple_selected}>Multiple links</option></select></label>{remember}<label>Price (JPY) <input name='nominal' value='{esc(nominal)}'></label><label>Status <select name='status'>{status_options}</select></label><button>Save review</button></form></div></dialog>"
            order_form = order_form.replace('</div></dialog>', delete_form(order_id, 'imported') + '</div></dialog>')
            review_badge = "<span class='review-label'>Needs review</span><br>" if needs_review else ""
            price_flag = "<br><small>Price missing or invalid</small>" if not valid_jpy(nominal) else ""
            result.append((order_id, f"<tr><td>#{order_id}</td><td>{esc(row['Date']) or '—'}</td><td>{esc(row['DN Line'])}</td><td>{esc(row['Items']) or '—'}</td><td class='link-cell'>{product_links(row['Link'])}</td><td>{review_badge}{esc(display_status)}{price_flag}</td><td>{order_form}</td></tr>"))
        result.sort(key=lambda record: record[0], reverse=True)
        empty = "<div class='empty-state'>No matching orders yet. Try another search or add an order.</div>" if not result else ""
        applied = {key: value for key, value in filters.items() if value}
        if query:
            applied["q"] = query
        search_args = "?" + urlencode(applied) if applied else ""
        review_args = "?" + urlencode({"view": "review", **applied})
        tabs = f"<nav class='order-tabs' aria-label='Order views'><a href='/admin/orders{esc(search_args)}'{' aria-current=page' if not review_only else ''}>All orders</a><a href='/admin/orders{esc(review_args)}'{' aria-current=page' if review_only else ''}>Needs review <span class='review-count'>{review_count}</span></a></nav>"
        shop_names = sorted({shop for _, _, _, _, shop, _, _ in native if shop} | {shop for _, _, shop, _ in imported if shop}, key=str.casefold)
        statuses = sorted({status for _, _, _, _, _, _, status in native if status} | {standard_status(row.get('_current_status') or row['Status']) for _, row, _, _ in imported if row.get('_current_status') or row['Status']}, key=str.casefold)
        def options(values, selected):
            return "".join(f"<option value='{esc(value)}'{' selected' if value == selected else ''}>{esc(value)}</option>" for value in values)
        search_form = (f"<form class='order-filters' method='get'>{'<input type=hidden name=view value=review>' if review_only else ''}"
                       f"<label>Search by item ID or LINE display name <input name='q' value='{esc(query)}'></label>"
                       f"<label>Shop <select name='filter_shop'><option value=''>All shops</option><option value='__unknown__'{' selected' if filters['filter_shop'] == '__unknown__' else ''}>Unknown shops</option>{options(shop_names, filters['filter_shop'])}</select></label>"
                       f"<label>Status <select name='filter_status'><option value=''>All statuses</option>{options(statuses, filters['filter_status'])}</select></label>"
                       f"<label>Price <select name='filter_price'><option value=''>All prices</option><option value='missing'{' selected' if filters['filter_price'] == 'missing' else ''}>Missing or invalid</option></select></label>"
                       f"<label>From <input type='date' name='date_from' value='{esc(filters['date_from'])}'></label>"
                       f"<label>To <input type='date' name='date_to' value='{esc(filters['date_to'])}'></label>"
                       f"<div class='filter-actions'><button>Apply filters</button><a href='/admin/orders{'?view=review' if review_only else ''}'>Clear</a></div></form>")
        table = "<div class='orders-table-wrap' role='region' aria-label='Order records' tabindex='0'><table class='orders-table'><thead><tr><th>Item ID</th><th>Date</th><th>LINE name</th><th>Item</th><th>Link</th><th>Status</th><th>Details</th></tr></thead><tbody>" + "".join(row for _, row in result) + "</tbody></table></div>" if result else ""
        shop_options = "".join(f"<option value='{esc(name)}'></option>" for name, _, _ in store.shops())
        saved_message = "<p class='save-notice' role='status'>Order deleted.</p>" if request.query_params.get("deleted") == "1" else ("<p class='save-notice' role='status'>Saved successfully. The review count has been updated.</p>" if request.query_params.get("saved") == "1" else "")
        dialog_script = "<script>document.addEventListener('click', function(event) { const open = event.target.closest('[data-dialog]'); if (open) document.getElementById(open.dataset.dialog).showModal(); const close = event.target.closest('.close-order'); if (close) close.closest('dialog').close(); });</script>"
        if save_error and error_id is not None and form.get("kind", [""])[0] == "imported":
            dialog_script += f"<script>const failedDialog = document.getElementById('order-{error_id}'); if (failedDialog) failedDialog.showModal();</script>"
        error_message = f"<p role='alert'>{esc(filter_error)}</p>" if filter_error else ""
        if save_error and (form.get("kind", [""])[0] != "imported" or not any(order_id == error_id for order_id, _ in result)):
            error_message += f"<p role='alert'>{esc(save_error)}</p>"
        return page("<span class='eyebrow'>Track your items</span><h1>Orders</h1><p class='intro'>Find an order and update its journey. Needs review shows shops not yet in your shop settings.</p>" + saved_message + tabs + error_message + search_form + "<p class='hint'>Date filters exclude records without a valid date and year.</p>" + table + empty + f"<datalist id='known-shops'>{shop_options}</datalist>" + dialog_script, title="Orders", active="orders", status_code=400 if save_error else 200)

    async def shops(request: Request):
        if not valid(request):
            return RedirectResponse("/login", status_code=303)
        if request.method == "POST":
            if not csrf(request):
                return HTMLResponse("Invalid request", status_code=403)
            if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
                return HTMLResponse("Invalid request", status_code=400)
            body = await request.body()
            if len(body) > 4096:
                return HTMLResponse("Invalid request", status_code=400)
            fields = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
            name = fields.get("name", [""])[0].strip()
            fee = fields.get("shipping_jpy", [""])[0].strip()
            rule = fields.get("allows_multiple", [""])[0]
            domains = fields.get("domains", [""])[0].split(",")
            if len(name) > 100 or rule not in ("0", "1") or (fee and (not fee.isascii() or not fee.isdigit() or len(fee) > 9)):
                return HTMLResponse("Invalid shop settings", status_code=400)
            try:
                store.set_shop(name, rule == "1", int(fee) if fee else None, domains=domains if "domains" in fields else None)
            except ValueError as exc:
                return page(f"<h1>Could not save shop</h1><p>{html.escape(str(exc))}</p><a href='/admin/shops'>Back to shop settings</a>", title="Shop settings", active="shops", status_code=400)
            return RedirectResponse("/admin/shops", status_code=303)
        rows = []
        all_domains = store.shop_domains()
        for index, (name, multiple, fee) in enumerate(store.shops()):
            safe_name = html.escape(name, quote=True)
            selected_single = " selected" if not multiple else ""
            selected_multi = " selected" if multiple else ""
            value = "" if fee is None else str(fee)
            domains = html.escape(", ".join(domain for domain, owner in all_domains if owner.casefold() == name.casefold()), quote=True)
            rows.append(f"<tr><td data-label='Shop'><strong>{safe_name}</strong><form id='shop-{index}' method='post'></form><input form='shop-{index}' type='hidden' name='name' value='{safe_name}'></td><td data-label='Links per order'><select form='shop-{index}' name='allows_multiple' aria-label='Links per order for {safe_name}'><option value='0'{selected_single}>One link</option><option value='1'{selected_multi}>Multiple links</option></select></td><td data-label='Suggested shipping (JPY)'><input form='shop-{index}' type='number' min='0' name='shipping_jpy' value='{value}' aria-label='Suggested shipping in JPY for {safe_name}' placeholder='Not set'></td><td data-label='Website domains'><input form='shop-{index}' name='domains' value='{domains}' aria-label='Website domains for {safe_name}' placeholder='example.com'></td><td><button form='shop-{index}' class='save-row'>Save<span class='sr-only'> {safe_name}</span></button></td></tr>")
        return page("<span class='eyebrow'>Your preferences</span><h1>Shop settings</h1><p class='intro'>Set link rules, shipping suggestions, and website domains. Separate multiple domains with commas, without https:// or paths. Adding a domain also matches existing unknown orders.</p><h2>Add a shop</h2><form method='post' class='add-shop-form'><label>Shop <input name='name' required></label> <label>Links <select name='allows_multiple'><option value='0'>One link</option><option value='1'>Multiple links</option></select></label> <label>Suggested shipping (JPY) <input type='number' min='0' name='shipping_jpy'></label> <label>Website domains <input name='domains' placeholder='example.com'></label> <button>Add shop</button></form><h2 class='add-shop-heading'>Saved shops</h2><div class='shop-table-wrap'><table class='shop-table'><thead><tr><th>Shop</th><th>Links per order</th><th>Suggested shipping (JPY)</th><th>Website domains</th><th><span class='sr-only'>Actions</span></th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>", title="Shop settings", active="shops")

    async def logout(request: Request):
        if not csrf(request):
            return HTMLResponse("Invalid request", status_code=403)
        token = request.cookies.get("admin_session", "")
        with sqlite3.connect(db_path) as db:
            db.execute("DELETE FROM sessions WHERE id = ?", (token_hash(token),))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie("admin_session", secure=secure, httponly=True, samesite="strict")
        return response

    return Starlette(routes=[Route("/", public), Route("/login", login, methods=["GET", "POST"]), Route("/calculator", public_calculator, methods=["GET", "POST"]), Route("/admin/handcarry-accounts", handcarry_accounts, methods=["GET", "POST"]), Route("/admin", admin), Route("/admin/shops", shops, methods=["GET", "POST"]), Route("/admin/calculator", calculator, methods=["GET", "POST"]), Route("/admin/rate", exchange_rate, methods=["GET", "POST"]), Route("/admin/intake", intake, methods=["GET", "POST"]), Route("/admin/import", import_csv, methods=["GET", "POST"]), Route("/admin/confirm", confirm, methods=["POST"]), Route("/admin/orders", orders, methods=["GET", "POST"]), Route("/logout", logout, methods=["POST"])])


def app_factory() -> Starlette:
    load_dashboard_env()
    return create_app(os.environ.get("DASHBOARD_DB", "dashboard.sqlite3"), os.environ.get("ADMIN_PASSWORD_HASH", ""), os.environ.get("DASHBOARD_SECRET", ""), secure=os.environ.get("DASHBOARD_INSECURE_LOCAL") != "1")
