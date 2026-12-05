import sqlite3
import time

import pytest
from starlette.testclient import TestClient

from dashboard import create_app, password_hash


@pytest.fixture
def client(tmp_path):
    salt = "01" * 16
    credential = f"{salt}:{password_hash('correct horse', salt)}"
    path = str(tmp_path / "sessions.db")
    return TestClient(create_app(path, credential, "s" * 32, secure=False)), path, credential


def test_login_logout_and_public_access(client):
    browser, _, _ = client
    assert browser.get("/").status_code == 200
    assert browser.get("/admin", follow_redirects=False).status_code == 303
    assert browser.post("/login", data={"password": "wrong"}, headers={"origin": "http://testserver"}).status_code == 401
    assert browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"}, follow_redirects=False).status_code == 303
    assert browser.get("/admin").status_code == 200
    old_cookie = browser.cookies.get("admin_session")
    assert browser.post("/logout", headers={"origin": "http://testserver"}).status_code == 200
    browser.cookies.set("admin_session", old_cookie)
    assert browser.get("/admin", follow_redirects=False).status_code == 303


def test_expiry_and_password_change_revoke_access(client):
    browser, path, _ = client
    browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"})
    with sqlite3.connect(path) as db:
        db.execute("UPDATE sessions SET expires = ?", (time.time() - 1,))
    assert browser.get("/admin", follow_redirects=False).status_code == 303
    browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"})
    salt = "02" * 16
    changed = TestClient(create_app(path, f"{salt}:{password_hash('new password', salt)}", "s" * 32, secure=False))
    changed.cookies.set("admin_session", browser.cookies.get("admin_session"))
    assert changed.get("/admin", follow_redirects=False).status_code == 303


def test_rejects_cross_origin_and_missing_configuration(client, tmp_path):
    browser, _, _ = client
    assert browser.post("/login", data={"password": "correct horse"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert browser.post("/logout").status_code == 403
    with pytest.raises(ValueError):
        create_app(str(tmp_path / "x"), "", "")


def test_shop_settings_require_admin_and_persist(client):
    browser, _, _ = client
    assert browser.get("/admin/shops", follow_redirects=False).status_code == 303
    browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"})
    assert "Mercari" in browser.get("/admin/shops").text
    assert browser.post("/admin/shops", data={"name": "UMS", "allows_multiple": "1", "shipping_jpy": "450"}, headers={"origin": "http://testserver"}, follow_redirects=False).status_code == 303
    assert "value='450'" in browser.get("/admin/shops").text
    assert browser.post("/admin/shops", data={"name": "UMS", "allows_multiple": "1", "shipping_jpy": "50"}, headers={"origin": "https://evil.example"}).status_code == 403


def test_confirm_search_and_status(client):
    browser, _, _ = client
    payload = {"token": "test-token", "shop": "UMS", "line_name": "Bela", "order_date": "2026-11-26", "shipping": "", "dn": ["DN1", "DN1"], "link": ["https://example.com/a", "https://example.com/b"], "name": ["A", "B"], "price": ["100", "200"], "quantity": ["1", "2"]}
    assert browser.post("/admin/confirm", data=payload, headers={"origin": "http://testserver"}, follow_redirects=False).status_code == 303
    browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"})
    saved = browser.post("/admin/confirm", data=payload, headers={"origin": "http://testserver"})
    assert "Item IDs: 1" in saved.text
    assert "Item IDs: 1" in browser.post("/admin/confirm", data=payload, headers={"origin": "http://testserver"}).text
    assert "Bela" in browser.get("/admin/orders?q=Bela").text
    browser.post("/admin/orders", data={"id": "1", "status": "Completed"}, headers={"origin": "http://testserver"})
    assert "selected>Completed" in browser.get("/admin/orders").text


def test_intake_parses_preview_and_requires_price(client, monkeypatch):
    from models import ExtractedProduct, SubmittedLink
    import dashboard

    browser, _, _ = client
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(dashboard, "parse_dashboard_order", lambda *args, **kwargs: ("UMS", (SubmittedLink(dn_line="DN1", link="https://example.com/a"),)))

    async def extract(_self, _link):
        return ExtractedProduct(items="Album", nominal=None)

    monkeypatch.setattr(dashboard.PublicProductExtractor, "extract", extract)
    browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"})
    assert "name='shop'" not in browser.get("/admin/intake").text
    preview = browser.post("/admin/intake", data={"line_name": "Bela", "message": "DN1 https://example.com/a"}, headers={"origin": "http://testserver"})
    assert preview.status_code == 200
    assert "Album" in preview.text
    assert "value='UMS'" in preview.text
    assert "name='price' type='number' min='0' value='' required" in preview.text
    bad = {"token": "bad", "shop": "UMS", "line_name": "Bela", "order_date": "2026-11-26", "shipping": "", "dn": "DN1", "link": "https://example.com/a", "name": "Album", "price": "", "quantity": "1"}
    assert browser.post("/admin/confirm", data=bad, headers={"origin": "http://testserver"}).status_code == 400


def test_intake_preview_uses_detected_quantity_and_yen_price(client, monkeypatch):
    from models import ExtractedProduct, SubmittedLink
    import dashboard
    browser, _, _ = client
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    link = 'https://www.cdjapan.co.jp/product/ESCL-6302'
    monkeypatch.setattr(dashboard, 'parse_dashboard_order', lambda *args, **kwargs: ('CDJapan', (SubmittedLink(dn_line='Bela', link=link),)))
    async def extract(_self, _link):
        return ExtractedProduct(items='Album', nominal='JPY 3900')
    monkeypatch.setattr(dashboard.PublicProductExtractor, 'extract', extract)
    headers = {'origin': 'http://testserver'}
    browser.post('/login', data={'password': 'correct horse'}, headers=headers)
    preview = browser.post('/admin/intake', data={'line_name': 'Bela', 'message': link + ' 2pcs'}, headers=headers)
    assert "name='price' type='number' min='0' value='3900'" in preview.text
    assert "name='quantity' type='number' min='1' value='2'" in preview.text
    assert 'tax-excluded' in preview.text


def test_quantity_text_is_not_used_as_product_name(client, monkeypatch):
    from models import ExtractedProduct, SubmittedLink
    import dashboard
    browser, _, _ = client
    monkeypatch.setenv('OPENROUTER_API_KEY', 'test-key')
    link = 'https://www.cdjapan.co.jp/product/ESCL-6302'
    monkeypatch.setattr(dashboard, 'parse_dashboard_order', lambda *args, **kwargs: ('CDJapan', (SubmittedLink(dn_line='Bela', link=link, items_override='3pcs'),)))
    async def extract(_self, _link):
        return ExtractedProduct(items='SUIATSU Album', nominal='JPY 3545')
    monkeypatch.setattr(dashboard.PublicProductExtractor, 'extract', extract)
    headers = {'origin': 'http://testserver'}
    browser.post('/login', data={'password': 'correct horse'}, headers=headers)
    preview = browser.post('/admin/intake', data={'line_name': 'Bela', 'message': link + ' 3pcs'}, headers=headers)
    assert "name='name' value='SUIATSU Album'" in preview.text
    assert "name='quantity' type='number' min='1' value='3'" in preview.text


def test_mercari_preview_defaults_to_one_even_if_text_mentions_quantity(client, monkeypatch):
    from models import ExtractedProduct, SubmittedLink
    import dashboard
    browser, _, _ = client
    monkeypatch.setenv('OPENROUTER_API_KEY', 'test-key')
    link = 'https://jp.mercari.com/item/a'
    monkeypatch.setattr(dashboard, 'parse_dashboard_order', lambda *args, **kwargs: ('Mercari', (SubmittedLink(dn_line='Bela', link=link),)))
    async def extract(_self, _link):
        return ExtractedProduct(items='Album', nominal='JPY 500')
    monkeypatch.setattr(dashboard.PublicProductExtractor, 'extract', extract)
    headers = {'origin': 'http://testserver'}
    browser.post('/login', data={'password': 'correct horse'}, headers=headers)
    preview = browser.post('/admin/intake', data={'line_name': 'Bela', 'message': link + ' 2pcs'}, headers=headers)
    assert "name='quantity' type='number' min='1' value='1'" in preview.text


def test_admin_can_delete_native_and_imported_orders_without_reusing_ids(client):
    browser, path, _ = client
    headers = {'origin': 'http://testserver'}
    browser.post('/login', data={'password': 'correct horse'}, headers=headers)
    csv_text = 'Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n26/2,77,Bela,Imported,https://example.com/a,600,,Ordered,\n'
    browser.post('/admin/import', data={'csv': csv_text, 'confirm': 'yes'}, headers=headers)
    payload = {'token': 'to-delete', 'shop': 'Mercari', 'line_name': 'Bela', 'order_date': '2026-11-26', 'shipping': '', 'link': 'https://example.com/b', 'name': 'Native', 'price': '500', 'quantity': '1'}
    browser.post('/admin/confirm', data=payload, headers=headers)
    assert 'Delete order' in browser.get('/admin/orders').text
    assert browser.post('/admin/orders', data={'action': 'delete', 'kind': 'imported', 'id': '77'}, headers={'origin': 'https://evil.example'}).status_code == 403
    for kind, item_id in [('imported', 77), ('native', 78)]:
        result = browser.post('/admin/orders', data={'action': 'delete', 'kind': kind, 'id': str(item_id)}, headers=headers)
        assert 'Order deleted' in result.text
    page = browser.get('/admin/orders').text
    assert 'Imported' not in page and 'Native' not in page
    with sqlite3.connect(path) as db:
        assert db.execute('select count(*) from imported_orders where id = 77').fetchone()[0] == 1
        assert db.execute('select count(*) from dashboard_orders where id = 78').fetchone()[0] == 1
    payload['token'] = 'next'
    assert 'Item IDs: 79' in browser.post('/admin/confirm', data=payload, headers=headers).text


def test_new_shop_is_saved_with_confirmed_order(client):
    browser, _, _ = client
    browser.post("/login", data={"password": "correct horse"}, headers={"origin": "http://testserver"})
    payload = {"token": "new-shop", "shop": "New Shop", "allows_multiple": "1", "line_name": "Bela", "order_date": "2026-11-26", "shipping": "", "dn": ["DN1", "DN1"], "link": ["https://example.com/a", "https://example.com/b"], "name": ["A", "B"], "price": ["100", "200"], "quantity": ["1", "2"]}
    assert "Item IDs: 1" in browser.post("/admin/confirm", data=payload, headers={"origin": "http://testserver"}).text
    shops = browser.get("/admin/shops").text
    assert "New Shop" in shops
    assert "<table class='shop-table'>" in shops


def test_changed_shop_requires_shipping_fee_review(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    payload = {"token": "shipping", "shop": "Rakuten", "suggested_shop": "Mercari", "suggested_fee": "210", "shipping": "210", "line_name": "Bela", "order_date": "2026-11-26", "link": "https://example.com/a", "name": "A", "price": "100", "quantity": "1"}
    result = browser.post("/admin/confirm", data=payload, headers=headers)
    assert result.status_code == 400
    assert "Check the shipping fee" in result.text
    payload["shipping_verified"] = "yes"
    assert "Item IDs: 1" in browser.post("/admin/confirm", data=payload, headers=headers).text


def test_csv_preview_import_and_duplicate_protection(client):
    browser, _, _ = client
    csv_text = "Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n2026-10-16,57,Bela,Album,https://example.com/a,,,Ordered,Box 1\n"
    headers = {"origin": "http://testserver"}
    assert browser.get("/admin/import", follow_redirects=False).status_code == 303
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    preview = browser.post("/admin/import", data={"csv": csv_text}, headers=headers)
    assert preview.status_code == 200
    assert "Needs review" in preview.text
    assert "Bela" not in browser.get("/admin/orders").text
    saved = browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    assert "1 orders saved" in saved.text
    assert "Box 1" in browser.get("/admin/orders?q=Bela").text
    assert browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers).status_code == 400


def test_order_records_review_tab_and_count(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,57,Bela,Album,https://example.com/a,600,,Ordered,\n"
                "27/2,58,Ani,Photocard,https://example.com/b,,,Ordered,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes", "assumed_year": "2026"}, headers=headers)
    all_orders = browser.get("/admin/orders").text
    assert "<table class='orders-table'>" in all_orders
    assert "<th>Link</th>" in all_orders
    assert "href='https://example.com/a'" in all_orders
    assert "View original sheet details" in all_orders
    assert "Needs review <span class='review-count'>2</span>" in all_orders
    review = browser.get("/admin/orders?view=review").text
    assert "Album" in review and "Photocard" in review
    update = {"kind": "imported", "id": "57", "shop": "Mercari", "nominal": "600", "view": "review"}
    response = browser.post("/admin/orders", data=update, headers=headers, follow_redirects=False)
    assert response.headers["location"] == "/admin/orders?saved=1&view=review"
    review = browser.get(response.headers["location"]).text
    assert "Needs review <span class='review-count'>1</span>" in review
    assert "Saved successfully" in review
    assert "Album" not in review and "Photocard" in review
    assert "Album" in browser.get("/admin/orders").text


def test_known_shop_without_price_is_not_in_shop_review(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,77,Bela,Album,https://jp.mercari.com/item/a,,,Ordered,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    orders = browser.get("/admin/orders").text
    assert "Needs review <span class='review-count'>0</span>" in orders
    assert "Price missing or invalid" in orders
    assert "value='Mercari'" in orders
    assert "Shop known" not in orders


def test_order_filters_combine_and_preserve_original_dates(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,77,Bela,Album,https://jp.mercari.com/item/a,,,Ordered,\n"
                "27/2,78,Ani,Card,https://jp.mercari.com/item/b,600,,Arrived WH JP,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes", "assumed_year": "2026"}, headers=headers)
    orders = browser.get("/admin/orders", params={"filter_shop": "Mercari", "filter_price": "missing", "filter_status": "Ordered"}).text
    assert "Album" in orders and "Card" not in orders
    assert "26/2" in orders
    assert "Album" not in browser.get("/admin/orders", params={"filter_status": "Arrived WH JP"}).text
    feb_26 = browser.get("/admin/orders", params={"date_from": "2026-02-26", "date_to": "2026-02-26"}).text
    assert "Album" in feb_26 and "Card" not in feb_26
    assert "Album" not in browser.get("/admin/orders", params={"date_from": "2027-01-01"}).text
    assert "valid date range" in browser.get("/admin/orders", params={"date_from": "not-a-date"}).text


def test_imported_order_status_can_change_without_losing_original(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,77,Bela,Album,https://jp.mercari.com/item/a,600,,Arrived WH JP,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    payload = {"kind": "imported", "id": "77", "shop": "Mercari", "nominal": "600", "status": "Shipping to Indonesia"}
    assert browser.post("/admin/orders", data=payload, headers=headers).status_code == 200
    orders = browser.get("/admin/orders").text
    assert "selected>Shipping to Indonesia" in orders
    assert "Arrived WH JP" in orders
    payload["status"] = "Purchased"
    browser.post("/admin/orders", data=payload, headers=headers)
    assert "selected>Purchased" in browser.get("/admin/orders").text


def test_legacy_warehouse_statuses_are_standardized_in_list_and_filters(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,77,Bela,Album,https://jp.mercari.com/a,600,,Arrived WH JP,\n"
                "27/2,78,Ani,Card,https://jp.mercari.com/b,600,,Arrived WH INA,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    japan = browser.get("/admin/orders", params={"filter_status": "Arrived in Japan"}).text
    assert "Album" in japan and "Card" not in japan
    assert "Keep original: Arrived in Japan" in japan
    assert "<dt>Original status</dt><dd>Arrived WH JP</dd>" in japan
    indonesia = browser.get("/admin/orders", params={"filter_status": "Arrived in Indonesia"}).text
    assert "Card" in indonesia and "Album" not in indonesia
    assert "<dt>Original status</dt><dd>Arrived WH INA</dd>" in indonesia


def test_review_can_create_shop_and_match_other_orders(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,57,Bela,Album,https://paypayfleamarket.yahoo.co.jp/a,600,,Ordered,\n"
                "27/2,58,Ani,Card,https://paypayfleamarket.yahoo.co.jp/b,700,,Ordered,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    payload = {"kind": "imported", "id": "57", "shop": "PayPay", "nominal": "600", "view": "review", "remember_domain": "yes"}
    rejected = browser.post("/admin/orders", data=payload, headers=headers)
    assert rejected.status_code == 400
    assert "Choose whether it allows" in rejected.text
    assert "PayPay" not in browser.get("/admin/shops").text
    payload["new_rule"] = "0"
    saved = browser.post("/admin/orders", data=payload, headers=headers)
    assert "Saved successfully" in saved.text
    assert "Needs review <span class='review-count'>0</span>" in saved.text
    settings = browser.get("/admin/shops").text
    assert "PayPay" in settings
    assert "paypayfleamarket.yahoo.co.jp" in settings
    orders = browser.get("/admin/orders").text
    assert "<dialog id='order-57'" in orders
    assert "value='PayPay'" in orders


def test_review_error_preserves_form_and_filters(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,57,Bela,Album,https://example.com/a,600,,Ordered,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    payload = {"kind": "imported", "id": "57", "shop": "New shop", "nominal": "700", "status": "Completed", "view": "review", "q": "Bela", "filter_status": "Ordered", "remember_domain": "yes"}
    result = browser.post("/admin/orders", data=payload, headers=headers)
    assert result.status_code == 400
    assert "Choose whether it allows" in result.text
    assert "value='New shop'" in result.text
    assert "value='700'" in result.text
    assert "selected>Completed" in result.text
    assert "value='Bela'" in result.text
    assert "value='Ordered' selected" in result.text
    assert "showModal()" in result.text


def test_unsafe_imported_link_is_not_clickable(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ("Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n"
                "26/2,91,Example,Item,javascript:alert(1),600,,Ordered,\n")
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    orders = browser.get("/admin/orders").text
    assert "javascript:alert(1)" in orders
    assert "href='javascript:alert(1)'" not in orders


def test_imported_multiple_links_are_separately_clickable(client):
    browser, _, _ = client
    headers = {"origin": "http://testserver"}
    csv_text = ('Date,Order No.,DN Line,Items,Link,Nominal,Arrived Date,Status,Box\n'
                '26/2,91,Example,Items,"https://example.com/a\nhttps://example.com/b",600,,Ordered,\n')
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    browser.post("/admin/import", data={"csv": csv_text, "confirm": "yes"}, headers=headers)
    orders = browser.get("/admin/orders").text
    assert "href='https://example.com/a'" in orders
    assert "href='https://example.com/b'" in orders


def test_admin_calculator_rate_persists_and_requires_login(client):
    browser, path, credential = client
    headers = {"origin": "http://testserver"}
    assert browser.get("/admin/calculator", follow_redirects=False).status_code == 303
    browser.post("/login", data={"password": "correct horse"}, headers=headers)
    missing = browser.post("/admin/calculator", data={"action": "calculate", "price": "1000", "quantity": "2"}, headers=headers)
    assert "Set the exchange rate" in missing.text
    assert "Not set" in browser.get("/admin/orders").text
    assert browser.post("/admin/rate", data={"rate": "110"}, headers=headers, follow_redirects=False).status_code == 303
    result = browser.post("/admin/calculator", data={"action": "calculate", "price": "1000", "quantity": "2"}, headers=headers)
    assert "Rp250.000" in result.text
    assert "Shipping is not included" in result.text
    reopened = TestClient(create_app(path, credential, "s" * 32, secure=False))
    reopened.post("/login", data={"password": "correct horse"}, headers=headers)
    assert "Rp110 / ¥1" in reopened.get("/admin/calculator").text
    assert "Rp110 / ¥1" in reopened.get("/admin/orders").text
    assert "value='110'" in reopened.get("/admin/rate").text
    assert browser.post("/admin/rate", data={"rate": "-1"}, headers=headers).status_code == 200
    assert "Rp110 / ¥1" in browser.get("/admin").text


def test_public_warehouse_and_saved_handcarry_account(client):
    browser, path, credential = client
    headers = {"origin": "http://testserver"}
    assert browser.get('/calculator').status_code == 200
    assert browser.get('/admin/handcarry-accounts', follow_redirects=False).status_code == 303
    browser.post('/login', data={'password': 'correct horse'}, headers=headers)
    browser.post('/admin/rate', data={'rate': '110'}, headers=headers)
    public = browser.post('/calculator', data={'price': '1000', 'quantity': '2', 'shop_type': 'mercari'}, headers=headers)
    assert 'Rp236.000' in public.text
    browser.post('/admin/handcarry-accounts', data={'name': 'Carrier', 'rate': '2000', 'currency': 'JPY'}, headers=headers)
    result = browser.post('/admin/calculator', data={'action': 'calculate', 'mode': 'handcarry', 'price': '1000', 'quantity': '1', 'weight': '500', 'account': 'Carrier'}, headers=headers)
    assert 'Rp220.000' in result.text
    reopened = TestClient(create_app(path, credential, 's' * 32, secure=False))
    anonymous = reopened.post('/calculator', data={'mode': 'handcarry', 'price': '1000', 'quantity': '2', 'shop_type': 'mercari'}, headers=headers)
    assert 'Rp236.000' in anonymous.text
    assert 'Handcarry charge' not in anonymous.text
    reopened.post('/login', data={'password': 'correct horse'}, headers=headers)
    assert 'Carrier' in reopened.get('/admin/handcarry-accounts').text


def test_handcarry_account_edit_delete_and_duplicate_protection(client):
    browser, _, _ = client
    headers = {'origin': 'http://testserver'}
    browser.post('/login', data={'password': 'correct horse'}, headers=headers)
    browser.post('/admin/rate', data={'rate': '110'}, headers=headers)
    browser.post('/admin/handcarry-accounts', data={'name': 'Carrier', 'rate': '2000', 'currency': 'JPY'}, headers=headers)
    browser.post('/admin/handcarry-accounts', data={'name': 'Other', 'rate': '1000', 'currency': 'JPY'}, headers=headers)
    duplicate = browser.post('/admin/handcarry-accounts', data={'action': 'edit', 'original_name': 'Carrier', 'name': 'Other', 'rate': '3000', 'currency': 'JPY'}, headers=headers)
    assert 'already exists' in duplicate.text
    assert 'Carrier' in browser.get('/admin/handcarry-accounts').text
    browser.post('/admin/handcarry-accounts', data={'action': 'edit', 'original_name': 'Carrier', 'name': 'New Carrier', 'rate': '200000', 'currency': 'IDR'}, headers=headers)
    result = browser.post('/admin/calculator', data={'mode': 'handcarry', 'price': '1000', 'quantity': '1', 'weight': '500', 'account': 'New Carrier'}, headers=headers)
    assert 'Rp210.000' in result.text
    browser.post('/admin/handcarry-accounts', data={'action': 'delete', 'name': 'New Carrier'}, headers=headers)
    assert 'New Carrier' not in browser.get('/admin/calculator?mode=handcarry').text
    assert browser.post('/admin/handcarry-accounts', data={'action': 'delete', 'name': 'Other'}, headers={'origin': 'https://evil.example'}).status_code == 403
