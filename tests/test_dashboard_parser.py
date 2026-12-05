import json
import httpx
import pytest

from dashboard_parser import parse_dashboard_order, quantities_from_message
from order_parser import OrderParseError


def transport(data, status=200):
    def handler(request):
        assert request.url.host == "openrouter.ai"
        assert json.loads(request.content)["model"] == "openrouter/free"
        return httpx.Response(status, json={"choices": [{"message": {"content": json.dumps(data)}}]})
    return httpx.MockTransport(handler)


def test_shop_and_links_are_parsed_without_changing_url():
    client = transport({"shop": "New shop", "links": [{"index": 0, "dn_line": "DN-1"}]})
    shop, links = parse_dashboard_order("DN-1 https://example.com/item", "test", client)
    assert shop == "New shop"
    assert links[0].link == "https://example.com/item"


def test_unknown_shop_is_left_for_admin():
    client = transport({"shop": None, "links": [{"index": 0, "dn_line": "DN-1"}]})
    assert parse_dashboard_order("DN-1 https://example.com/item", "test", client)[0] is None


def test_rejects_unmapped_link():
    client = transport({"shop": "Shop", "links": [{"index": 2, "dn_line": "DN-1"}]})
    with pytest.raises(OrderParseError):
        parse_dashboard_order("DN-1 https://example.com/item", "test", client)


def test_rate_limit_has_actionable_error():
    with pytest.raises(OrderParseError, match="free request limit"):
        parse_dashboard_order("DN-1 https://example.com/item", "test", transport({}, 429))


def test_model_returns_item_array_and_numeric_price():
    client = transport({"shop": "Shop", "links": [{"index": 0, "items": ["Album", "Photocard"], "nominal": 4500}]})
    _, links = parse_dashboard_order("https://example.com/item", "test", client, display_name="Bela")
    assert links[0].items_override == "Album, Photocard"
    assert links[0].nominal_override == "4500"


def test_invalid_or_blank_optional_values_are_not_invented():
    client = transport({"shop": None, "links": [{"index": 0, "items": [{"name": "Album"}], "nominal": "  "}]})
    _, links = parse_dashboard_order("https://example.com/item", "test", client, display_name="Bela")
    assert links[0].items_override is None
    assert links[0].nominal_override is None


def test_unexpected_link_format_gives_specific_error():
    client = transport({"shop": "Shop", "links": ["https://example.com/item"]})
    with pytest.raises(OrderParseError, match="link details in an unexpected format"):
        parse_dashboard_order("https://example.com/item", "test", client, display_name="Bela")


def test_missing_link_list_gives_specific_error():
    client = transport({"shop": "Shop"})
    with pytest.raises(OrderParseError, match="did not return a link list"):
        parse_dashboard_order("https://example.com/item", "test", client, display_name="Bela")


def test_empty_response_retries_once():
    calls = []
    def handler(request):
        calls.append(request)
        content = "" if len(calls) == 1 else json.dumps({"shop": "CDJapan", "links": [{"index": 0}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    shop, links = parse_dashboard_order("https://example.com/item 2pcs", "test", httpx.MockTransport(handler), display_name="Bela")
    assert shop == "CDJapan" and len(links) == 1 and len(calls) == 2


def test_two_empty_responses_report_error():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
    with pytest.raises(OrderParseError, match="empty response"):
        parse_dashboard_order("https://example.com/item", "test", httpx.MockTransport(handler), display_name="Bela")
    assert len(calls) == 2


def test_quantities_are_matched_to_each_link_without_guessing():
    assert quantities_from_message('https://example.com/a 2pcs\nhttps://example.com/b 3 pieces') == [2, 3]
    assert quantities_from_message('https://example.com/a\nhttps://example.com/b') == [1, 1]
    assert quantities_from_message('https://example.com/a 2pcs or 3pcs') == [None]
